"""Upload per-minute signed flow to the dashboard's server (POST /api/tape/ingest).

Raw prints never leave this machine; each minute is summed into one row per
strike -- contracts by side, calls and puts -- and sent (docs/tape-notes.md 6.9).
Since 2026-10-27 each minute also carries the same rows in premium dollars
(price x size x the contract's multiplier), so the charts can show either.

Three rules make it safe to run repeatedly and after outages:

 - **Idempotent.** The server stores each (combo, minute) with INSERT OR
   REPLACE, so sending a minute twice just overwrites it with the same thing.
 - **Re-sends the last few minutes every time** (RESEND_MINUTES), so a print
   that arrived after its minute was first summed is corrected on the next
   push rather than lost.
 - **Only advances its watermark on success**, so anything unsent -- an
   internet drop, the dashboard closed -- goes up on the next successful push.

A minute with no prints is still sent, as an empty row, when the recorder was
connected for all of it. So on the server an *absent* minute means "not
recorded" and an *empty* one means "recorded, nothing traded" -- the chart
must never draw a recorder outage as a quiet market. A minute with prints
that no connection covered from start to end -- a dropped stream, a restart,
the first minute of the day -- is sent with `partial: true`, so a minute
half lost to an outage isn't drawn as a slow one.

Runs inside record.py once a minute. Also a CLI for backfilling by hand:

    python pusher.py            # upload anything not yet on the server
    python pusher.py --resend   # re-send every day in the window (e.g. to backfill flags)
"""

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pathlib import Path

if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import saleconds  # noqa: E402 -- needs the repo on the path

from store import LEGACY_ROOT, migrate, multiplier  # noqa: E402

# Column order within each strike row, after the strike. Mirrors FLOW_SIDES in
# server/tape.py -- the two must move together.
SIDES = ("ask", "near_ask", "mid", "near_bid", "bid", "none")
# A stock's off-exchange prints: "D" from Tradier and tastytrade, "FINRA" from
# IBKR. Keep in step with server/prints.py LATE_EXCH.
OFF_EXCHANGE = ("D", "FINRA")
LATE_SLACK = 0.010001   # one cent, plus float noise
# A stock's print on any venue this far outside its quote is a late report
# too: the larger of 25 cents and 0.04% of the price. Not a future's, nor one
# in the auction seconds. Keep in step with server/prints.py LATE_FAR and
# AUCTION_WINDOWS, which say why.
LATE_FAR = 0.25
LATE_FAR_SHARE = 0.0004
AUCTION_WINDOWS = ((9 * 3600 + 30 * 60, 9 * 3600 + 30 * 60 + 10), (16 * 3600, 16 * 3600 + 5))
ET = ZoneInfo("America/New_York")
# Raised when a stock minute's levels are built differently, so the backfill
# window is re-sent once in the new way (2: LATE_FAR, 2026-12-19; 3: sale
# conditions, 2026-12-21).
STOCK_UPLOAD_FORMAT = 3
MINUTE_MS = 60_000
# How long after a minute ends before it is treated as complete. Prints arrive
# within ~50 ms of their timestamp (measured), so this is generous.
GRACE_MS = 5_000
RESEND_MINUTES = 3
# Minutes per request; the dashboard accepts up to 240 (MAX_INGEST_MINUTES).
# 60, since premium rows roughly doubled a minute's size: a busy 0DTE's 120
# minutes would come near the server's 4 MB body cap.
CHUNK_MINUTES = 60
# A stock's minute is one row per traded cent (~40 bytes each), and a fast
# move can trade over a thousand cents in a minute (NVDA 2026-11-23 08:55 ET:
# 1,271). Its requests are cut at this many rows too, ~1.6 MB, well under the
# 4 MB body cap.
CHUNK_STOCK_LEVELS = 40_000
# What each minute carries. Raised when a minute gains something the
# server's older minutes lack; push_once() then re-sends the backfill window
# once (2: premium rows, 2026-10-27).
UPLOAD_FORMAT = 2
# A push spends at most this long catching up expirations that are behind (a
# re-send after UPLOAD_FORMAT rose, or a long outage); the rest carry on next
# minute. Expirations that are up to date always go, so the live chart never
# waits on a backfill.
CATCH_UP_BUDGET_S = 20
# An expiration is behind when its upload watermark is missing or older than this.
BEHIND_MS = 10 * MINUTE_MS
UA = "gex-tape-recorder/0.1"
# Smallest order uploaded as a flag, in premium dollars. Measured on the full
# 2026-09-24 session: 677 SPXW + 261 SPY orders at $100k, 164 + 83 at $250k
# (the dashboard's default filter). Uploading at the lower floor lets a viewer
# loosen the filter without a recorder change.
FLAG_MIN_PREMIUM = 100_000
# Multi-leg packages (docs/tape-notes.md 6.15 item 1): orders on different contracts
# of one root, in the same millisecond, with the same contract count, are one
# spread. Measured 2026-09-28 on production's stored flags: same-ms pairs of
# $100k+ orders share their size 472 times against 57 that don't (SPXW; SPY
# 82 vs 18) -- chance would put nearly all of them in "don't" -- and not one
# grouped leg of ~500 printed on more than one exchange, which is what a
# complex order filled on one exchange's book looks like. Hence the two
# guards: a leg under PACKAGE_MIN_LEG contracts is too common a size to trust
# a same-ms match on (the 1-lots colliding in 6.15's all-sizes counts), and a
# leg that swept several exchanges is a separate order, not a leg.
PACKAGE_MIN_LEG = 10
# Orders split across milliseconds (docs/tape-notes.md 6.15 item 2): one order
# routed in pieces lands a few ms apart at one price -- e.g. 7750P at 15:48,
# 250 + 650 + 550 lots at $44.70 within 200 ms -- and would show as three.
# Measured 2026-09-29 on production's stored flags ($100k+ orders, 09-24 to
# 09-28): for SPXW on 09-24, a same-contract, same-price flag within
# 50/100/250/500/1000 ms before another was found for 51/67/70/70/70 of its
# 677 (09-25: 41/53/54/54/54 of 692; every root and day has the same shape),
# so the count stops growing by 250 ms. That only sees pieces big enough to
# be flags themselves; smaller pieces need the raw tape to measure.
SPLIT_WINDOW_MS = 250
# Smallest piece merged, in contracts. Same reasoning as PACKAGE_MIN_LEG: at
# one or two lots, another trader printing at the same price moments later
# is too likely to be taken for the same order.
SPLIT_MIN_PIECE = 10
# How far past a push's end orders are read, so a split that starts in its
# last minute keeps the pieces that land in the next one. Chains longer than
# this are cut short -- never counted twice -- and the measured splits span
# under 250 ms. Well inside GRACE_MS, so those prints have arrived.
SPLIT_LOOKAHEAD_MS = 2_000
# Mirrors MAX_FLAGS_PER_MINUTE in server/tape.py; the server refuses more.
MAX_FLAGS_PER_MINUTE = 500
# An order's spot is the underlying's latest recorded second at or before it,
# no older than this. SPX ticks about once a second; a minute without one
# means the feed dropped, and a stale price is worse than none.
FLAG_SPOT_MAX_AGE_MS = 60_000
# Parity fallback (parity_spot): quotes older than this before the instant
# are not used, and the estimate is the median over this many strikes
# nearest the money.
PARITY_WINDOW_MS = 120_000
PARITY_STRIKES = 3


def _now_ms():
    return int(time.time() * 1000)


def _floor_minute(ms):
    return ms - ms % MINUTE_MS


def covered_minutes(db, root, expiration, start_ms, end_ms):
    """Minute starts in [start_ms, end_ms) during which a connection subscribed
    to `root` was up for the whole minute. Uses sessions.ended_ms, which the
    recorder refreshes every second, so a crashed connection still has an
    honest end. A session with no `roots` predates multi-root recording and
    covered LEGACY_ROOT only (store.py)."""
    covered = set()
    rows = db.execute(
        """SELECT started_ms, ended_ms FROM sessions
            WHERE expiration = ? AND ended_ms IS NOT NULL
              AND (',' || COALESCE(roots, ?) || ',') LIKE '%,' || ? || ',%'""",
        (expiration, LEGACY_ROOT, root)).fetchall()
    for started, ended in rows:
        m = max(start_ms, _floor_minute(started) + (0 if started % MINUTE_MS == 0 else MINUTE_MS))
        while m + MINUTE_MS <= min(ended, end_ms):
            covered.add(m)
            m += MINUTE_MS
    return covered


def aggregate(db, root, expiration, start_ms, end_ms):
    """{minute_ms: [[strike, callAsk, …, callNone, putAsk, …, putNone], …]}
    for minutes in [start_ms, end_ms). Contracts are SUM(size * seen): repeats
    are real fills (store.py)."""
    rows = db.execute(
        """SELECT (ts_ms / 60000) * 60000 AS m, strike, right, side, SUM(size * seen)
             FROM prints
            WHERE expiration = ? AND ts_ms >= ? AND ts_ms < ?
              AND symbol GLOB ? || '[0-9]*'
            GROUP BY m, strike, right, side""",
        (expiration, start_ms, end_ms, root)).fetchall()
    width = len(SIDES)
    by_minute = {}
    for m, strike, right, side, contracts in rows:
        strikes = by_minute.setdefault(m, {})
        row = strikes.setdefault(strike, [strike] + [0] * (2 * width))
        offset = 1 + (0 if right == "C" else width) + SIDES.index(side)
        row[offset] += int(contracts)
    return {m: [strikes[k] for k in sorted(strikes)] for m, strikes in by_minute.items()}


def aggregate_premium(db, root, expiration, start_ms, end_ms, mult=100):
    """aggregate()'s rows in premium dollars: SUM(price * size * seen) times
    the contract's multiplier, rounded to whole dollars."""
    rows = db.execute(
        """SELECT (ts_ms / 60000) * 60000 AS m, strike, right, side, SUM(price * size * seen)
             FROM prints
            WHERE expiration = ? AND ts_ms >= ? AND ts_ms < ?
              AND symbol GLOB ? || '[0-9]*'
            GROUP BY m, strike, right, side""",
        (expiration, start_ms, end_ms, root)).fetchall()
    width = len(SIDES)
    by_minute = {}
    for m, strike, right, side, dollars in rows:
        strikes = by_minute.setdefault(m, {})
        row = strikes.setdefault(strike, [strike] + [0] * (2 * width))
        offset = 1 + (0 if right == "C" else width) + SIDES.index(side)
        row[offset] += dollars * mult
    return {m: [[r[0]] + [round(v) for v in r[1:]] for r in (strikes[k] for k in sorted(strikes))]
            for m, strikes in by_minute.items()}


def spot_by_minute(db, symbol, start_ms, end_ms):
    """{minute_ms: price} -- the underlying's last recorded second in each
    minute of [start_ms, end_ms). Relies on SQLite's documented rule that a
    bare column beside MAX() comes from the row holding the max."""
    rows = db.execute(
        """SELECT (sec_ms / 60000) * 60000 AS m, price, MAX(sec_ms)
             FROM spot WHERE symbol = ? AND sec_ms >= ? AND sec_ms < ?
            GROUP BY m""",
        (symbol, start_ms, end_ms)).fetchall()
    return {m: price for m, price, _ in rows}


def spot_at(db, symbol, ts_ms):
    """The underlying's price at ts_ms: its latest recorded second starting at
    or before it, within FLAG_SPOT_MAX_AGE_MS. None if there isn't one. The
    second is a median of its ticks, so this can include up to a second of
    prints after ts_ms -- well under a point on SPX."""
    row = db.execute(
        """SELECT price FROM spot WHERE symbol = ? AND sec_ms <= ? AND sec_ms > ?
            ORDER BY sec_ms DESC LIMIT 1""",
        (symbol, ts_ms, ts_ms - FLAG_SPOT_MAX_AGE_MS)).fetchone()
    return row[0] if row else None


def parity_spot(db, root, expiration, end_ms):
    """Spot implied by the options themselves, for an underlying the stream
    doesn't carry -- NDX, measured 2026-09-26: no event at all, not even the
    replay SPX and QQQ send, and the REST quote is "Derived" with no
    timestamp. Also the backstop if SPX doesn't tick live.

    Put-call parity at a strike: S = K + C - P, with C and P the mid of the
    bid/ask stamped on each contract's latest print before end_ms, within
    PARITY_WINDOW_MS. Carry is ignored: on a 0DTE it is under ~1.2 points on
    NDX at the open and falls to zero by the close. The strikes nearest the
    money are the ones where |C - P| is smallest; the median of the
    PARITY_STRIKES nearest keeps one stale or wide quote from moving it.
    None when no strike has both sides quoted in the window -- never guessed.
    Same method as the dashboard's parity-implied spot (estimateEffectiveSpot)."""
    rows = db.execute(
        """SELECT strike, right, bid, ask FROM prints
            WHERE expiration = ? AND ts_ms >= ? AND ts_ms < ?
              AND symbol GLOB ? || '[0-9]*'
              AND bid IS NOT NULL AND ask IS NOT NULL AND ask > 0 AND bid >= 0 AND bid <= ask
            ORDER BY ts_ms""",
        (expiration, end_ms - PARITY_WINDOW_MS, end_ms, root)).fetchall()
    mid = {}
    for strike, right, bid, ask in rows:
        mid[(strike, right)] = (bid + ask) / 2  # later prints overwrite: latest wins
    pairs = sorted((abs(mid[(k, "C")] - mid[(k, "P")]), k + mid[(k, "C")] - mid[(k, "P")])
                   for k in {k for k, _ in mid} if (k, "C") in mid and (k, "P") in mid)
    if not pairs:
        return None
    est = sorted(e for _, e in pairs[:PARITY_STRIKES])
    n = len(est)
    return round(est[n // 2] if n % 2 else (est[n // 2 - 1] + est[n // 2]) / 2, 2)


# Per-side contract sums in SIDES order, for one GROUP BY.
_SIDE_SUMS = ", ".join(f"SUM(CASE WHEN side = '{s}' THEN size * seen ELSE 0 END)" for s in SIDES)
_PREM_SIDE_SUMS = ", ".join(f"SUM(CASE WHEN side = '{s}' THEN price * size * seen ELSE 0 END)" for s in SIDES)
_BOUGHT = (SIDES.index("ask"), SIDES.index("near_ask"))
_SOLD = (SIDES.index("bid"), SIDES.index("near_bid"))


def _orders(db, root, expiration, start_ms, end_ms, floor, mult=100):
    """Every order in [start_ms, end_ms) that could matter to a flag, a
    package or a split: premium >= floor, or at least PACKAGE_MIN_LEG
    contracts (every package leg and split piece clears that). An order here
    is every fill of one contract in one millisecond: a sweep reports each
    fill separately (docs/tape-notes.md 6.10), so this adds them back up. Contracts
    and premium weight by `seen`, as aggregate() does.

    `premium` is left unrounded and `sides` is contracts per SIDES entry;
    _flag() turns one of these into what is uploaded. `mult` is the units of
    the underlying per contract: 100, or 50 for an E-mini option (store.terms)."""
    width = len(SIDES)
    rows = db.execute(
        f"""SELECT symbol, ts_ms, right, strike,
                   SUM(size * seen) AS contracts,
                   SUM(price * size * seen) * ? AS premium,
                   {_SIDE_SUMS},
                   {_PREM_SIDE_SUMS},
                   GROUP_CONCAT(DISTINCT exch),
                   SUM(seen)
              FROM prints
             WHERE expiration = ? AND ts_ms >= ? AND ts_ms < ?
               AND symbol GLOB ? || '[0-9]*'
             GROUP BY symbol, ts_ms
            HAVING contracts > 0 AND (premium >= ? OR contracts >= ?)""",
        (mult, expiration, start_ms, end_ms, root, floor, PACKAGE_MIN_LEG)).fetchall()
    out = []
    for r in rows:
        exch, fills = r[6 + 2 * width], r[7 + 2 * width]
        out.append({
            "symbol": r[0], "tsMs": r[1], "right": r[2], "strike": r[3],
            "contracts": int(r[4]), "premium": r[5],
            "sides": [int(x) for x in r[6:6 + width]],
            "premSides": [x * mult for x in r[6 + width:6 + 2 * width]],
            # GROUP_CONCAT skips NULL, as COUNT(DISTINCT) did: a row from
            # before exch was stored as '' counts no exchange.
            "exch": set(exch.split(",")) if exch is not None else set(),
            "fills": int(fills),
            "mult": mult,
        })
    return out


def _orders_around(db, root, expiration, start_ms, end_ms, floor=FLAG_MIN_PREMIUM, mult=100):
    """_orders() over the span flag_orders() needs for [start_ms, end_ms)."""
    return _orders(db, root, expiration, start_ms - SPLIT_WINDOW_MS, end_ms + SPLIT_LOOKAHEAD_MS, floor, mult)


def find_packages(orders):
    """Mark the legs of multi-leg packages (see PACKAGE_MIN_LEG) in place:
    each leg gets `pkgLegs` and `pkgPremium`, the package's total premium.
    Orders are one per contract per millisecond, so two members of a
    (ms, size) group are always different contracts. Idempotent."""
    groups = {}
    for o in orders:
        if o["contracts"] >= PACKAGE_MIN_LEG and len(o["exch"]) == 1:
            groups.setdefault((o["tsMs"], o["contracts"]), []).append(o)
    for legs in groups.values():
        if len(legs) < 2:
            continue
        total = round(sum(o["premium"] for o in legs))
        for o in legs:
            o["pkgLegs"] = len(legs)
            o["pkgPremium"] = total


def _vwap(o):
    return round(o["premium"] / (o["contracts"] * o.get("mult", 100)), 4)


def merge_splits(orders):
    """Orders split across milliseconds (see SPLIT_WINDOW_MS) put back
    together. Returns a new list; the input is not changed, so the same
    orders can also feed package_rows().

    Pieces chain: each must be on the same contract, at the same price
    (vwap to 4 places), at least SPLIT_MIN_PIECE contracts, and within
    SPLIT_WINDOW_MS of the piece before it. The merged order keeps its
    first piece's millisecond and adds up contracts, premium, sides,
    exchanges and fills. Package legs are never merged: a leg belongs to the
    millisecond its package printed in."""
    out = []
    last = {}  # symbol -> (previous piece, index in `out` of the order it joined)
    for o in sorted(orders, key=lambda o: (o["tsMs"], o["symbol"])):
        if "pkgLegs" in o or o["contracts"] < SPLIT_MIN_PIECE:
            out.append(o)
            continue
        prev = last.get(o["symbol"])
        if prev and o["tsMs"] - prev[0]["tsMs"] <= SPLIT_WINDOW_MS and _vwap(o) == _vwap(prev[0]):
            head = out[prev[1]]
            if "pieces" not in head:
                # First merge into this order: copy it so the input stays as it was.
                head = dict(head, sides=list(head["sides"]), exch=set(head["exch"]), pieces=1)
                out[prev[1]] = head
            head["contracts"] += o["contracts"]
            head["premium"] += o["premium"]
            head["sides"] = [a + b for a, b in zip(head["sides"], o["sides"])]
            head["exch"] |= o["exch"]
            head["fills"] += o["fills"]
            head["pieces"] += 1
            last[o["symbol"]] = (o, prev[1])
            continue
        out.append(o)
        last[o["symbol"]] = (o, len(out) - 1)
    return out


def _flag(o):
    """One order as uploaded (read by _parse_flag in server/tape.py)."""
    bought = sum(o["sides"][i] for i in _BOUGHT)
    sold = sum(o["sides"][i] for i in _SOLD)
    f = {
        "tsMs": o["tsMs"], "right": o["right"], "strike": o["strike"],
        "contracts": o["contracts"], "premium": round(o["premium"]), "vwap": _vwap(o),
        "bought": bought, "sold": sold, "unclassified": o["contracts"] - bought - sold,
        "exchanges": len(o["exch"]), "fills": o["fills"],
    }
    if "pkgLegs" in o:
        f["pkgLegs"], f["pkgPremium"] = o["pkgLegs"], o["pkgPremium"]
    return f


def flag_orders(db, root, expiration, start_ms, end_ms, min_premium=None, symbol=None, orders=None,
                mult=100):
    """{minute_ms: [flag, …]} -- single large orders in [start_ms, end_ms).

    Sides use the same classifier as the heatmap: at/near the ask is bought,
    at/near the bid sold, mid and no-quote unclassified -- never split.
    Busiest-first within a minute, capped at MAX_FLAGS_PER_MINUTE.

    An order split across milliseconds is merged first (merge_splits) and
    judged on its total, and belongs to the minute of its first piece. So
    orders are read from SPLIT_WINDOW_MS before start_ms -- enough to see
    that a piece continues a split begun earlier, which is then left to its
    own minute; pieces chain piece to piece, so one window back is exact --
    and SPLIT_LOOKAHEAD_MS past end_ms, so a split begun here keeps its
    later pieces.

    `exchanges` is exact for prints recorded since the exchange joined the
    store's key (store.py); rows from before that may undercount it.

    With `symbol` (the underlying), each flag carries `spot` at its own
    millisecond: the streamed price when one was recorded, else the parity
    estimate from quotes up to and including that millisecond, else no
    `spot` key at all.

    A leg of a multi-leg package (see PACKAGE_MIN_LEG) is judged on the
    package's total premium, not its own, so a spread worth $400k whose legs
    are $150k and $250k is flagged whole even under a $250k view -- and one
    whose legs are each under the floor is flagged at all. Every leg carries
    `pkgLegs` and `pkgPremium`; a single order carries neither. Legs share
    `tsMs` and `contracts`, which is how the page puts them back together.

    `orders` lets build_minutes() share one _orders_around() read with
    package_rows()."""
    floor = FLAG_MIN_PREMIUM if min_premium is None else min_premium
    if orders is None:
        orders = _orders_around(db, root, expiration, start_ms, end_ms, floor, mult)
    find_packages(orders)
    by_minute = {}
    for o in merge_splits(orders):
        if not (start_ms <= o["tsMs"] < end_ms):
            continue
        f = _flag(o)
        if f.get("pkgPremium", f["premium"]) < floor:
            continue
        by_minute.setdefault(_floor_minute(f["tsMs"]), []).append(f)
        if symbol:
            spot = spot_at(db, symbol, f["tsMs"])
            if spot is None:
                spot = parity_spot(db, root, expiration, f["tsMs"] + 1)
            if spot is not None:
                f["spot"] = spot
    for m, flags in by_minute.items():
        # A package's legs sort together (same weight, then same ms), so the
        # cap can't keep half a spread unless 500 flags share one minute.
        flags.sort(key=lambda f: (-f.get("pkgPremium", f["premium"]), f["tsMs"], f["contracts"], -f["premium"]))
        del flags[MAX_FLAGS_PER_MINUTE:]
    return by_minute


def package_rows(orders, start_ms, end_ms):
    """{minute_ms: [[strike, callAsk, …, putNone], …]} -- the contracts in
    each minute that were legs of a multi-leg package, in aggregate()'s row
    shape, so the chart can take them out of the flow or show them alone
    (docs/tape-notes.md 6.15, spreads on the heatmap). A subset of aggregate()'s
    counts by construction: the same prints, filtered to package legs.

    Packages come from find_packages(), the same rule as the flags, so legs
    under PACKAGE_MIN_LEG contracts are never counted here -- the price of
    not guessing at 1-lot collisions."""
    find_packages(orders)
    width = len(SIDES)
    by_minute = {}
    for o in orders:
        if "pkgLegs" not in o or not (start_ms <= o["tsMs"] < end_ms):
            continue
        strikes = by_minute.setdefault(_floor_minute(o["tsMs"]), {})
        row = strikes.setdefault(o["strike"], [o["strike"]] + [0] * (2 * width))
        offset = 1 + (0 if o["right"] == "C" else width)
        for i, n in enumerate(o["sides"]):
            row[offset + i] += n
    return {m: [strikes[k] for k in sorted(strikes)] for m, strikes in by_minute.items()}


def package_premium_rows(orders, start_ms, end_ms):
    """package_rows() in premium dollars, from the same legs. Call it after
    package_rows(), which marks them (find_packages)."""
    width = len(SIDES)
    by_minute = {}
    for o in orders:
        if "pkgLegs" not in o or not (start_ms <= o["tsMs"] < end_ms):
            continue
        strikes = by_minute.setdefault(_floor_minute(o["tsMs"]), {})
        row = strikes.setdefault(o["strike"], [o["strike"]] + [0] * (2 * width))
        offset = 1 + (0 if o["right"] == "C" else width)
        for i, d in enumerate(o["premSides"]):
            row[offset + i] += d
    return {m: [[r[0]] + [round(v) for v in r[1:]] for r in (strikes[k] for k in sorted(strikes))]
            for m, strikes in by_minute.items()}


def build_minutes(db, root, expiration, start_ms, end_ms, symbol=None, mult=100):
    """Every minute to send in [start_ms, end_ms): those with prints, plus
    covered minutes with none (sent empty). Oldest first.

    Every minute carries `flags`, empty or not: the server replaces a
    minute's stored flags with whatever set arrives, so an empty list is
    how a re-sent minute says "none" (server/tape.py). Every minute also
    carries `pkgStrikes` (package_rows): an empty list means "no spread
    legs", while its absence -- what an older recorder sends -- means "not
    separated". `premStrikes` and `pkgPremStrikes` are the same two in
    premium dollars; absent (an older recorder) means "premium unknown".

    With `symbol` (the underlying), a minute also carries `spot` -- its last
    streamed price, else the parity estimate at the minute's end -- when
    there is one. Absent means unknown, and the chart falls back to the GEX
    readings; it is never sent as 0 or null.

    A minute with prints that no connection covered start to end carries
    `partial: true`: part of it went unrecorded. Absent means whole."""
    data = aggregate(db, root, expiration, start_ms, end_ms)
    prem = aggregate_premium(db, root, expiration, start_ms, end_ms, mult)
    orders = _orders_around(db, root, expiration, start_ms, end_ms, mult=mult)
    flags = flag_orders(db, root, expiration, start_ms, end_ms, symbol=symbol, orders=orders, mult=mult)
    pkg = package_rows(orders, start_ms, end_ms)
    pkg_prem = package_premium_rows(orders, start_ms, end_ms)
    spots = spot_by_minute(db, symbol, start_ms, end_ms) if symbol else {}
    covered = covered_minutes(db, root, expiration, start_ms, end_ms)
    out = []
    for m in sorted(set(data) | covered):
        row = {"minuteMs": m, "strikes": data.get(m, []), "flags": flags.get(m, []),
               "pkgStrikes": pkg.get(m, []), "premStrikes": prem.get(m, []),
               "pkgPremStrikes": pkg_prem.get(m, [])}
        if m not in covered:
            row["partial"] = True
        spot = spots.get(m)
        if spot is None and symbol:
            spot = parity_spot(db, root, expiration, m + MINUTE_MS)
        if spot is not None:
            row["spot"] = spot
        out.append(row)
    return out


def oi_url(cfg):
    """The open-interest upload sits beside the flow ingest:
    .../api/tape/ingest -> .../api/tape/open-interest."""
    return cfg.ingest_url.rsplit("/", 1)[0] + "/open-interest"


def stock_url(cfg):
    """The stocks' share flow upload, also beside the ingest: .../api/tape/stock."""
    return cfg.ingest_url.rsplit("/", 1)[0] + "/stock"


# ---- The stocks' own share flow (docs/tape-notes.md 6.18) ----------------------

def stock_covered_minutes(db, symbol, start_ms, end_ms):
    """As covered_minutes, for a stock: minutes in [start_ms, end_ms) during
    which a connection recording `symbol`'s share prints was up throughout.
    Only sessions whose `stocks` names it count -- those before 2026-10-03
    carried the stock for spot but kept none of its prints (store.py)."""
    covered = set()
    rows = db.execute(
        """SELECT started_ms, ended_ms FROM sessions
            WHERE ended_ms IS NOT NULL AND stocks IS NOT NULL
              AND (',' || stocks || ',') LIKE '%,' || ? || ',%'""", (symbol,)).fetchall()
    for started, ended in rows:
        m = max(start_ms, _floor_minute(started) + (0 if started % MINUTE_MS == 0 else MINUTE_MS))
        while m + MINUTE_MS <= min(ended, end_ms):
            covered.add(m)
            m += MINUTE_MS
    return covered


def stock_levels(db, symbol, start_ms, end_ms):
    """{minute_ms: ([[price, ask, near_ask, mid, near_bid, bid, none], ...], prints)}
    for [start_ms, end_ms): shares by side at each one-cent level, ascending,
    and the print count. Shares are SUM(size * seen) and prints SUM(seen):
    repeats are real fills (store.py). A sub-penny print (off-exchange price
    improvement) is filed under its nearest cent.

    A late report (an off-exchange print more than a cent outside its own
    quote, as server/prints.py side_of) is in the print count but at no
    level: it traded at that price some other time, so it gives no side and
    mustn't stretch the footprint to a price nobody traded at then (SPY
    2026-11-25: 2.6M shares at $718.53 with SPY at $703). So is a stock's
    print on any venue more than LATE_FAR outside its quote (SPY 2026-12-18:
    a 460k block on CHX 41c under the bid, and tastytrade naming its FINRA
    reports "Q").

    Sale conditions come first, as there (core/saleconds.py): a package,
    average-price, derivatively priced or out-of-sequence print is at no
    level however near its quote, and a sweep (F) is always at its own."""
    db.create_function("sale_kind", 1, saleconds.kind, deterministic=True)
    not_now = ",".join(f"'{k}'" for k in saleconds.NOT_NOW)
    if symbol.startswith("/"):
        far = "0"
    else:
        spans = auction_spans(start_ms, end_ms)
        far = "1" + "".join(f" AND NOT (ts_ms >= {a} AND ts_ms < {b})" for a, b in spans)
    rows = db.execute(
        f"""SELECT (ts_ms / 60000) * 60000 AS m, CAST(ROUND(price * 100) AS INTEGER) AS cents, side,
                  SUM(size * seen), SUM(seen),
                  (COALESCE(sale_kind(cond), '') IN ({not_now})
                   OR (COALESCE(sale_kind(cond), '') != 'sweep'
                   AND bid IS NOT NULL AND ask IS NOT NULL AND bid > 0 AND ask >= bid
                   AND ((exch IN ({",".join("?" * len(OFF_EXCHANGE))})
                         AND (price > ask + {LATE_SLACK} OR price < bid - {LATE_SLACK}))
                        OR ({far} AND (price > ask + MAX({LATE_FAR}, price * {LATE_FAR_SHARE}) + 1e-9
                                       OR price < bid - MAX({LATE_FAR}, price * {LATE_FAR_SHARE}) - 1e-9))))) AS late
             FROM stock_prints
            WHERE symbol = ? AND ts_ms >= ? AND ts_ms < ?
            GROUP BY m, cents, side, late""", (*OFF_EXCHANGE, symbol, start_ms, end_ms)).fetchall()
    width = len(SIDES)
    by_minute = {}
    for m, cents, side, shares, seen, late in rows:
        levels, prints = by_minute.setdefault(m, ({}, [0]))
        if late:
            prints[0] += int(seen)
            continue
        row = levels.setdefault(cents, [round(cents / 100, 2)] + [0] * width)
        row[1 + SIDES.index(side)] += int(shares)
        prints[0] += int(seen)
    return {m: ([levels[c] for c in sorted(levels)], prints[0]) for m, (levels, prints) in by_minute.items()}


def auction_spans(start_ms, end_ms):
    """A stock's auction seconds (AUCTION_WINDOWS), as [from, to) epoch ms,
    on every ET day that [start_ms, end_ms) touches."""
    day = datetime.fromtimestamp(start_ms / 1000, ET).date()
    last = datetime.fromtimestamp(end_ms / 1000, ET).date()
    out = []
    while day <= last:
        midnight = int(datetime(day.year, day.month, day.day, tzinfo=ET).timestamp() * 1000)
        out += [(midnight + a * 1000, midnight + b * 1000) for a, b in AUCTION_WINDOWS]
        day += timedelta(days=1)
    return out


def build_stock_minutes(db, symbol, start_ms, end_ms):
    """Every minute to send in [start_ms, end_ms): those with prints, plus
    covered minutes with none (sent empty -- "nothing traded", never an
    outage). `last` is the minute's last recorded spot second when there is
    one; absent otherwise, never 0. Oldest first."""
    data = stock_levels(db, symbol, start_ms, end_ms)
    spots = spot_by_minute(db, symbol, start_ms, end_ms)
    out = []
    for m in sorted(set(data) | stock_covered_minutes(db, symbol, start_ms, end_ms)):
        levels, prints = data.get(m, ([], 0))
        row = {"minuteMs": m, "levels": levels, "prints": prints}
        if spots.get(m) is not None:
            row["last"] = spots[m]
        out.append(row)
    return out


def stock_chunks(minutes):
    """Split minutes into requests of at most CHUNK_MINUTES minutes and
    CHUNK_STOCK_LEVELS level rows (a lone minute over that still goes alone)."""
    chunk, rows = [], 0
    for m in minutes:
        n = len(m["levels"])
        if chunk and (len(chunk) >= CHUNK_MINUTES or rows + n > CHUNK_STOCK_LEVELS):
            yield chunk
            chunk, rows = [], 0
        chunk.append(m)
        rows += n
    if chunk:
        yield chunk


def push_stock(db, cfg, symbol, now_ms, final=False):
    """push_expiration for one stock's share flow: send every complete,
    unconfirmed minute, re-sending the last few, and advance the watermark
    only on success. Returns minutes sent; raises on a failed upload."""
    covering = ("stocks IS NOT NULL AND (',' || stocks || ',') LIKE '%,' || ? || ',%'")
    last = db.execute(
        f"""SELECT MAX(m) FROM (
              SELECT MAX(ts_ms) AS m FROM stock_prints WHERE symbol = ?
              UNION ALL SELECT MAX(ended_ms) FROM sessions WHERE {covering})""", (symbol, symbol)).fetchone()[0]
    if last is None:
        return 0
    data_end = _floor_minute(last) + MINUTE_MS
    until = data_end if final else min(_floor_minute(now_ms - GRACE_MS), data_end)
    row = db.execute("SELECT through_ms FROM stock_uploads WHERE target = ? AND symbol = ?",
                     (cfg.ingest_url, symbol)).fetchone()
    if row and row[0] >= until:
        return 0
    if row:
        start = row[0] - RESEND_MINUTES * MINUTE_MS
    else:
        first = db.execute(
            f"""SELECT MIN(m) FROM (
                  SELECT MIN(ts_ms) AS m FROM stock_prints WHERE symbol = ?
                  UNION ALL SELECT MIN(started_ms) FROM sessions WHERE {covering})""", (symbol, symbol)).fetchone()[0]
        start = _floor_minute(first)
    start = max(start, _floor_minute(now_ms - MAX_BACKFILL_DAYS * 86_400_000))
    if start >= until:
        return 0
    minutes = build_stock_minutes(db, symbol, start, until)
    for chunk in stock_chunks(minutes):
        _post(cfg, {"symbol": symbol, "minutes": chunk}, url=stock_url(cfg))
    with db:
        db.execute(
            """INSERT INTO stock_uploads (target, symbol, through_ms) VALUES (?, ?, ?)
               ON CONFLICT (target, symbol) DO UPDATE SET through_ms = excluded.through_ms""",
            (cfg.ingest_url, symbol, until))
    return len(minutes)


def _post(cfg, body, url=None):
    # Every upload names the connection it was recorded from, so the dashboard
    # keeps it apart from any other source's (server/store.py). Added here, the
    # one place every upload passes, so none can go without it.
    body = {**body, "source": cfg.source}
    req = urllib.request.Request(
        url or cfg.ingest_url,
        data=json.dumps(body, separators=(",", ":")).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": UA,
                 # No token: the local dashboard accepts uploads from its own machine.
                 **({"Authorization": f"Bearer {cfg.ingest_token}"} if cfg.ingest_token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"ingest -> {err.code} {err.read()[:200].decode('utf-8', 'replace')}") from None


# The dashboard refuses minutes older than its 30-day retention; don't try.
MAX_BACKFILL_DAYS = 29
# Contracts per open-interest request. A day is ~2,550 (2026-10-01); the
# dashboard takes at most 5,000 (MAX_OI_ROWS in server/tape.py).
OI_CHUNK = 2_000


def push_open_interest(db, cfg, now_ms):
    """Send every recent day's open-interest snapshot not yet on this server,
    whole, and record how many rows went and the latest taken_ms among them.
    A day that has grown since (new strikes listed mid-session) or whose
    figures changed (the overnight settlement arriving after the first
    fetch) is sent again; the server replaces by (day, contract), so that is
    safe. Returns contracts sent; raises on a failed upload, leaving that
    day's record where it was."""
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000 - MAX_BACKFILL_DAYS * 86_400))
    days = db.execute(
        """SELECT o.trade_date, COUNT(*), MAX(o.taken_ms), COALESCE(MAX(u.rows), 0), MAX(u.taken_through)
             FROM open_interest o
             LEFT JOIN oi_uploads u ON u.target = ? AND u.trade_date = o.trade_date
            WHERE o.trade_date >= ?
            GROUP BY o.trade_date ORDER BY o.trade_date""", (cfg.ingest_url, cutoff)).fetchall()
    sent = 0
    for day, n, latest, done, through in days:
        # A day sent before taken_through existed counts as sent through its
        # latest: only a change from here on sends it again.
        if n <= done and latest <= (through if through is not None else latest):
            continue
        rows = db.execute("SELECT symbol, oi, taken_ms FROM open_interest WHERE trade_date = ? ORDER BY symbol",
                          (day,)).fetchall()
        for i in range(0, len(rows), OI_CHUNK):
            _post(cfg, {"tradeDate": day, "contracts": [
                {"symbol": s, "oi": oi, "takenMs": t} for s, oi, t in rows[i:i + OI_CHUNK]]}, url=oi_url(cfg))
        with db:
            db.execute(
                """INSERT INTO oi_uploads (target, trade_date, rows, taken_through) VALUES (?, ?, ?, ?)
                   ON CONFLICT (target, trade_date) DO UPDATE
                   SET rows = excluded.rows, taken_through = excluded.taken_through""",
                (cfg.ingest_url, day, len(rows), max(t for _, _, t in rows)))
        sent += len(rows)
    return sent




def push_expiration(db, cfg, combo, expiration, now_ms, final=False):
    """Send one combo's complete, unconfirmed minutes for one expiration. Returns minutes
    sent; raises on a failed upload, leaving its watermark where it was.

    `final` is the push after recording has stopped: nothing more can arrive,
    so the last partial minute is complete and the grace period is moot.
    Without it the day's final minute waits for the next run to go up."""
    last = db.execute(
        """SELECT MAX(m) FROM (
             SELECT MAX(ts_ms) AS m FROM prints WHERE expiration = ?
             UNION ALL SELECT MAX(ended_ms) FROM sessions WHERE expiration = ?)""",
        (expiration, expiration)).fetchone()[0]
    if last is None:
        return 0
    # Up to the last complete minute, but no further than the data goes: a
    # finished day's final minute is complete once recording stopped.
    data_end = _floor_minute(last) + MINUTE_MS
    until = data_end if final else min(_floor_minute(now_ms - GRACE_MS), data_end)
    row = db.execute("SELECT through_ms FROM uploads WHERE target = ? AND root = ? AND expiration = ?",
                     (cfg.ingest_url, combo.root, expiration)).fetchone()
    if row and row[0] >= until:
        return 0  # fully uploaded
    if row:
        start = row[0] - RESEND_MINUTES * MINUTE_MS
    else:
        first = db.execute(
            """SELECT MIN(m) FROM (
                 SELECT MIN(ts_ms) AS m FROM prints WHERE expiration = ?
                 UNION ALL SELECT MIN(started_ms) FROM sessions WHERE expiration = ?)""",
            (expiration, expiration)).fetchone()[0]
        start = _floor_minute(first)
    # A 1DTE leg's day (docs/tape-notes.md 8.4) uploads like any other: the server
    # stores it under its expiration and every read there starts at the
    # expiration's own day, so it never shows as that day's session.
    start = max(start, _floor_minute(now_ms - MAX_BACKFILL_DAYS * 86_400_000))
    if start >= until:
        return 0

    minutes = build_minutes(db, combo.root, expiration, start, until, symbol=combo.symbol,
                            mult=multiplier(db, combo.symbol))
    for i in range(0, len(minutes), CHUNK_MINUTES):
        _post(cfg, {"symbol": combo.symbol, "root": combo.root, "expiration": expiration,
                    "minutes": minutes[i:i + CHUNK_MINUTES]})
    with db:
        db.execute(
            """INSERT INTO uploads (target, root, expiration, through_ms) VALUES (?, ?, ?, ?)
               ON CONFLICT (target, root, expiration) DO UPDATE SET through_ms = excluded.through_ms""",
            (cfg.ingest_url, combo.root, expiration, until))
    return len(minutes)


def push_once(cfg, now_ms=None, final=False):
    """Upload every recent expiration that isn't fully on the server -- today's
    as it records, plus any earlier day whose last push failed (a day's final
    minutes would otherwise be stranded, since tomorrow's run records a new
    expiration). Returns minutes sent. Opens its own connection: this runs in
    a worker thread, and sqlite3 connections don't cross threads."""
    now_ms = now_ms or _now_ms()
    db = sqlite3.connect(cfg.db_path, timeout=5)
    try:
        # Idempotent. Needed when this runs as a CLI against a tape written
        # before the `uploads` table or `sessions.roots` existed.
        migrate(db)
        _catch_up_format(db, cfg)
        cutoff = time.strftime("%Y-%m-%d", time.gmtime((now_ms / 1000) - MAX_BACKFILL_DAYS * 86_400))
        expirations = [r[0] for r in db.execute(
            "SELECT DISTINCT expiration FROM sessions WHERE expiration >= ? ORDER BY expiration",
            (cutoff,))]
        # Those still to expire first, nearest first (today's front leads), then
        # the expired ones, newest first.
        today = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000 - 4 * 3600))
        ordered = [e for e in expirations if e >= today] + sorted((e for e in expirations if e < today),
                                                                    reverse=True)
        deadline = time.monotonic() + CATCH_UP_BUDGET_S
        minutes = 0
        for exp in ordered:
            for combo in cfg.combos:
                if not final and time.monotonic() > deadline and _behind(db, cfg, combo, exp, now_ms):
                    continue   # next minute's push carries on
                minutes += push_expiration(db, cfg, combo, exp, now_ms, final)
        # After the flow, so a failure here never holds a minute back.
        push_open_interest(db, cfg, now_ms)
        # Last, for the same reason: a server without /api/tape/stock yet
        # fails only this. Only stocks that have printed are sent, so an
        # index (SPX, which never sends a timesale) never uploads empty days.
        # One indexed probe per configured symbol, not a DISTINCT over the
        # whole table (~300k rows a day).
        # Each stock on its own: one refused upload (NVDA 2026-11-23, a minute
        # over the server's row cap) held every stock after it back all day.
        # The first failure is raised once the others have gone.
        cutoff_ms = now_ms - MAX_BACKFILL_DAYS * 86_400_000
        failed = None
        for sym in sorted({c.symbol for c in cfg.combos}):
            if db.execute("SELECT 1 FROM stock_prints WHERE symbol = ? AND ts_ms >= ? LIMIT 1",
                          (sym, cutoff_ms)).fetchone():
                try:
                    push_stock(db, cfg, sym, now_ms, final)
                except Exception as e:  # noqa: BLE001 -- re-raised below
                    failed = failed or e
        if failed:
            raise failed
        return minutes
    finally:
        db.close()


def _behind(db, cfg, combo, expiration, now_ms):
    """Whether this combo's expiration has a backlog: never uploaded to this
    target, or not for BEHIND_MS."""
    row = db.execute("SELECT through_ms FROM uploads WHERE target = ? AND root = ? AND expiration = ?",
                     (cfg.ingest_url, combo.root, expiration)).fetchone()
    return row is None or row[0] < now_ms - BEHIND_MS


def _catch_up_format(db, cfg):
    """When this target last got an older UPLOAD_FORMAT, forget its upload
    progress so this push re-sends the backfill window in the new one. Once
    per target: the version is written straight away, so a failed re-send
    carries on from its watermarks like any other."""
    for key, version, table in ((cfg.ingest_url, UPLOAD_FORMAT, "uploads"),
                                (cfg.ingest_url + "#stock", STOCK_UPLOAD_FORMAT, "stock_uploads")):
        row = db.execute("SELECT version FROM upload_format WHERE target = ?", (key,)).fetchone()
        if row and row[0] >= version:
            continue
        with db:
            db.execute(f"DELETE FROM {table} WHERE target = ?", (cfg.ingest_url,))
            db.execute("""INSERT INTO upload_format (target, version) VALUES (?, ?)
                          ON CONFLICT (target) DO UPDATE SET version = excluded.version""",
                       (key, version))


def enabled(cfg):
    return bool(cfg.ingest_url)


def forget_uploads(cfg):
    """Drop this target's upload progress so the next push re-sends every day
    still inside the backfill window. Safe because the server replaces
    minutes rather than adding to them; used once to backfill flags onto
    days uploaded before flags existed."""
    db = sqlite3.connect(cfg.db_path, timeout=5)
    try:
        migrate(db)
        with db:
            db.execute("DELETE FROM oi_uploads WHERE target = ?", (cfg.ingest_url,))
            db.execute("DELETE FROM stock_uploads WHERE target = ?", (cfg.ingest_url,))
            return db.execute("DELETE FROM uploads WHERE target = ?", (cfg.ingest_url,)).rowcount
    finally:
        db.close()


if __name__ == "__main__":
    import sys
    from config import load_config
    resend = "--resend" in sys.argv
    cfg = load_config([a for a in sys.argv[1:] if a != "--resend"])
    if not enabled(cfg):
        raise SystemExit("no upload target: set [recorder] ingest_url in config/settings.toml or TAPE_INGEST_URL")
    if resend:
        print(f"forgot {forget_uploads(cfg)} upload watermarks for {cfg.ingest_url}; re-sending")
    print(f"sent {push_once(cfg)} minutes -> {cfg.ingest_url}")
