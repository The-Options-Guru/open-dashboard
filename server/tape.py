"""The recorder's tape: the uploads it pushes (POST /api/tape/*) and the reads
the aggressor-flow chart and the large-orders rail poll.

Rules that keep the chart honest:
  - Every upload names its `source`, the connection id it was recorded from,
    and every read is of one source. Two recorders on different connections
    store side by side; nothing ever mixes them (server/store.py).
  - (source, combo, minute) is the key and writes replace: the recorder
    re-sends recent minutes and replays outages.
  - An empty minute means "connected, nothing traded"; an absent minute means
    "not recorded". No read may fill one in as the other.
  - A minute WITH `flags` replaces its stored set (empty clears it); a minute
    without the key leaves the stored set alone.
  - `pkgStrikes` absent means "not separated", never "no spreads".
  - `partial: true` means the recorder was connected for only part of the
    minute, so its counts are short; absent means the whole minute.
  - A session is one ET trading day of one expiration's tape. An expiration
    can hold several: a stock with no 0DTE is recorded on its nearest listed
    expiration every day until it expires, and the 1DTE is recorded the day
    before. Every read is of one `day` (00:00 UTC to 00:00 UTC: 20:00 ET
    the evening before in summer, 19:00 in winter), so no two days ever run
    together, and a recording that starts the evening before (overnight
    hours, core/recording.py) is the next day's. Any new reader must apply
    the same filter.
    A future's day ("/ES") is its session instead, 22:00 UTC to 22:00 UTC:
    18:00 ET the evening before in summer, 17:00 in winter, inside the
    daily 17:00-18:00 ET halt either way, so Sunday evening is Monday's
    (core/sessions.py) and a session is never split at midnight.
  - The sessions list has one per day: that day's front expiration (the 0DTE
    when there was one), so later expirations recorded alongside it ("all
    expirations") aren't listed.
  - Expiration ALL reads every expiration recorded that day, still to expire,
    as one: minutes summed strike by strike, flags together, each naming its
    expiration.

Uploads are validated strictly and refused whole with a reason, so a bad
minute is never half-stored and the recorder sees the error.
"""

import hmac
import json
import re
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.sessions import is_future, now_et, session_date_of, tape_day
from core.snapshot import ALL_EXPIRATIONS

from . import chain_oi

# Column order inside a strike row after the strike. Mirrors SIDES in
# recorder/pusher.py; the two move together.
FLOW_SIDES = ("ask", "near_ask", "mid", "near_bid", "bid", "none")
FLOW_ROW_LEN = 1 + 2 * len(FLOW_SIDES)
FLOW_COLUMNS = ["strike"] + [
    right + "".join(w.capitalize() for w in side.split("_"))
    for right in ("call", "put") for side in FLOW_SIDES
]
STOCK_ROW_LEN = 1 + len(FLOW_SIDES)
STOCK_COLUMNS = ["price"] + [
    side.split("_")[0] + "".join(w.capitalize() for w in side.split("_")[1:]) for side in FLOW_SIDES
]

RETENTION_DAYS = 30
# Open interest is one row per contract per day, and its history is the
# point (read_oi_change): kept far longer than the tape.
OI_RETENTION_DAYS = 400
DAY_MS = 86_400_000
MAX_INGEST_MINUTES = 240
MAX_STRIKES_PER_MINUTE = 1000
# A stock's minute is one row per traded cent, not per strike: NVDA ran
# $136 -> $150.88 inside 08:55 ET on 2026-11-23 (1,271 cents), and the
# strike cap refused it and every minute after. 10,000 cents is a $100 move
# in one minute; the pusher keeps each request under MAX_BODY_BYTES.
MAX_STOCK_LEVELS_PER_MINUTE = 10_000
# One strike's premium on one side in one minute, in dollars: far above any
# real minute (a busy SPX 0DTE strike trades a few million).
MAX_PREMIUM = 1e11
# A spread leg's premium is rounded on its own, so it may exceed its
# strike's rounded total by a dollar per print at most; a few dollars covers it.
PREMIUM_SLACK = 5
MAX_FLAGS_PER_MINUTE = 500        # mirrors pusher.py
MAX_PACKAGE_LEGS = 20
MAX_FLAG_READ_ROWS = 5000         # package days run to ~2,100 rows at $100k
MAX_READ_ROWS = 1440
MAX_OI_ROWS = 5000
MAX_BODY_BYTES = 4 * 1024 * 1024

# A future's symbol starts with a slash ("/ES"); its roots never do.
_TICKER = re.compile(r"^/?[A-Z0-9.]{1,10}$")
# A connection id (settings.toml [[connections]] id).
_SOURCE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OCC = re.compile(r"^[A-Z0-9.]{1,6}\d{6}[CP]\d{8}$")
# A minute's trading day, as YYYY-MM-DD: its UTC date, the day starting at
# 00:00 UTC (expiration_day_start_ms).
MINUTE_DAY_SQL = "date(minute_ms / 1000, 'unixepoch')"
# A future's session day: its 22:00 UTC start the evening before moved on to
# midnight. Must agree with expiration_day_start_ms(..., futures=True).
FUTURES_MINUTE_DAY_SQL = "date(minute_ms / 1000 + 7200, 'unixepoch')"


def expiration_day_start_ms(expiration: str, futures: bool = False) -> int:
    """00:00 UTC on the date: 20:00 EDT / 19:00 EST the evening before, the
    end of a stock's after hours, so the overnight session is the next
    day's. Until 2026-10-30 it was 04:00 UTC; nothing recorded in the day's
    hours moved. Must agree with MINUTE_DAY_SQL and core/sessions.py
    tape_day. For a future, 22:00 UTC the evening before, in its daily halt
    (module docstring); must agree with FUTURES_MINUTE_DAY_SQL."""
    d = datetime.fromisoformat(expiration).replace(tzinfo=timezone.utc)
    if futures:
        d -= timedelta(hours=2)
    return int(d.timestamp() * 1000)


class Invalid(Exception):
    pass


def _is_int(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool)


def _count(n) -> bool:
    return _is_int(n) and 0 <= n < 1e9


def _positive(n, upper: float) -> bool:
    return isinstance(n, (int, float)) and not isinstance(n, bool) and 0 < n <= upper and n == n


def _check_rows(rows, name: str, width: int = FLOW_ROW_LEN, most: float = 1e9,
                limit: int = MAX_STRIKES_PER_MINUTE):
    if not isinstance(rows, list) or len(rows) > limit:
        raise Invalid(f"{name} must be an array of at most {limit}")
    for row in rows:
        if not isinstance(row, list) or len(row) != width:
            raise Invalid(f"each {name} row must have {width} numbers")
        if not _positive(row[0], 1e6):
            raise Invalid(f"bad {name} key {row[0]!r}")
        if not all(_is_int(c) and 0 <= c < most for c in row[1:]):
            raise Invalid(f"bad count at {row[0]}")


def _check_subset(pkg, strikes, name: str = "pkgStrikes", of: str = "strikes", slack: int = 0):
    """Package legs are some of the minute's prints: every pkgStrikes count is
    at most the same strike's count in strikes (the chart subtracts them).
    `slack`: premium is rounded to the dollar on each side, so a leg's may
    come out a dollar or two over its strike's."""
    by_strike = {r[0]: r for r in strikes}
    for r in pkg:
        total = by_strike.get(r[0])
        if total is None:
            raise Invalid(f"{name} strike {r[0]} is not in {of}")
        if any(r[i] > total[i] + slack for i in range(1, FLOW_ROW_LEN)):
            raise Invalid(f"{name} exceeds {of} at strike {r[0]}")


def _parse_flag(g, minute_ms: int) -> dict:
    if not isinstance(g, dict):
        raise Invalid("each flag must be an object")
    if not _is_int(g.get("tsMs")) or not (minute_ms <= g["tsMs"] < minute_ms + 60_000):
        raise Invalid("flag tsMs must fall inside its minute")
    if g.get("right") not in ("C", "P"):
        raise Invalid("flag right must be C or P")
    if not _positive(g.get("strike"), 1e6):
        raise Invalid("bad flag strike")
    for k in ("contracts", "bought", "sold", "unclassified", "exchanges", "fills"):
        if not _count(g.get(k)):
            raise Invalid(f"bad flag {k}")
    if g["contracts"] <= 0:
        raise Invalid("flag contracts must be positive")
    if g["bought"] + g["sold"] + g["unclassified"] != g["contracts"]:
        raise Invalid("flag sides must sum to contracts")
    if not _positive(g.get("premium"), 1e12) or not _positive(g.get("vwap"), 1e6):
        raise Invalid("bad flag premium or vwap")
    if "spot" in g and not _positive(g["spot"], 1e6):
        raise Invalid("bad flag spot")
    if ("pkgLegs" in g) != ("pkgPremium" in g):
        raise Invalid("flag pkgLegs and pkgPremium go together")
    if "pkgLegs" in g:
        if not _is_int(g["pkgLegs"]) or not 2 <= g["pkgLegs"] <= MAX_PACKAGE_LEGS:
            raise Invalid("bad flag pkgLegs")
        if not _positive(g["pkgPremium"], 1e12) or g["pkgPremium"] < g["premium"]:
            raise Invalid("bad flag pkgPremium")
    return g


def parse_source(body) -> str:
    source = body.get("source") if isinstance(body, dict) else None
    if not isinstance(source, str) or not _SOURCE.match(source):
        raise Invalid("source must be the id of the connection the tape was recorded from "
                      "(a recorder older than the server sends none: update it)")
    return source


def parse_ingest(body, now_ms: int) -> tuple[dict, list[dict]]:
    if not isinstance(body, dict):
        raise Invalid("body must be a JSON object")
    parse_source(body)
    combo = {k: body.get(k) for k in ("symbol", "root", "expiration")}
    if not isinstance(combo["symbol"], str) or not _TICKER.match(combo["symbol"]):
        raise Invalid("bad symbol")
    if not isinstance(combo["root"], str) or not _TICKER.match(combo["root"]):
        raise Invalid("bad root")
    if not isinstance(combo["expiration"], str) or not _DATE.match(combo["expiration"]):
        raise Invalid("bad expiration")
    minutes = body.get("minutes")
    if not isinstance(minutes, list):
        raise Invalid("minutes must be an array")
    if len(minutes) > MAX_INGEST_MINUTES:
        raise Invalid(f"at most {MAX_INGEST_MINUTES} minutes per request")

    for m in minutes:
        if not isinstance(m, dict):
            raise Invalid("each minute must be an object")
        ms = m.get("minuteMs")
        if not _is_int(ms) or ms % 60_000:
            raise Invalid("minuteMs must be a whole minute in epoch ms")
        if ms > now_ms + 120_000 or ms < now_ms - RETENTION_DAYS * DAY_MS:
            raise Invalid(f"minuteMs {ms} out of range")
        _check_rows(m.get("strikes"), "strikes")
        if "pkgStrikes" in m:
            _check_rows(m["pkgStrikes"], "pkgStrikes")
            _check_subset(m["pkgStrikes"], m["strikes"])
        # Premium (2026-10-27): the same rows in dollars, on the same strikes.
        if "premStrikes" in m:
            _check_rows(m["premStrikes"], "premStrikes", most=MAX_PREMIUM)
            if {r[0] for r in m["premStrikes"]} - {r[0] for r in m["strikes"]}:
                raise Invalid("premStrikes has a strike that isn't in strikes")
        if "pkgPremStrikes" in m:
            if "premStrikes" not in m or "pkgStrikes" not in m:
                raise Invalid("pkgPremStrikes needs premStrikes and pkgStrikes")
            _check_rows(m["pkgPremStrikes"], "pkgPremStrikes", most=MAX_PREMIUM)
            _check_subset(m["pkgPremStrikes"], m["premStrikes"], "pkgPremStrikes", "premStrikes",
                          slack=PREMIUM_SLACK)
        if "spot" in m and not _positive(m["spot"], 1e6):
            raise Invalid("bad spot")
        if "partial" in m and not isinstance(m["partial"], bool):
            raise Invalid("partial must be true or false")
        if "flags" in m:
            if not isinstance(m["flags"], list) or len(m["flags"]) > MAX_FLAGS_PER_MINUTE:
                raise Invalid(f"flags must be an array of at most {MAX_FLAGS_PER_MINUTE}")
            for f in m["flags"]:
                _parse_flag(f, ms)
    return combo, minutes


def make_router(store, ingest_token: str | None, allowed=None) -> APIRouter:
    """`allowed`: False while the Recorder tab is premium and this copy
    isn't, so uploads are refused then (402), whoever runs the recorder."""
    router = APIRouter()

    async def authed_body(request: Request):
        """Allowed, token (or loopback when none is configured), then size,
        then JSON. Nothing is read or parsed for a caller that fails a check."""
        if allowed is not None and not allowed():
            raise _Refuse(402, "the Recorder is part of Premium")
        if ingest_token:
            header = request.headers.get("authorization", "")
            if not hmac.compare_digest(header.encode(), f"Bearer {ingest_token}".encode()):
                raise _Refuse(401, "unauthorized")
        elif not request.client or request.client.host not in ("127.0.0.1", "::1"):
            # No token configured: only this machine may write.
            raise _Refuse(401, "set [recorder] ingest_token to accept uploads from other machines")
        if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
            raise _Refuse(413, "body too large")
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise _Refuse(413, "body too large")
        try:
            return json.loads(raw)
        except ValueError:
            raise _Refuse(400, "body is not JSON")

    @router.post("/api/tape/ingest")
    async def ingest(request: Request):
        try:
            body = await authed_body(request)
            now_ms = int(time.time() * 1000)
            combo, minutes = parse_ingest(body, now_ms)
        except _Refuse as r:
            return JSONResponse({"error": r.message}, r.status)
        except Invalid as e:
            return JSONResponse({"error": str(e)}, 400)
        _store_minutes(store, body["source"], combo, minutes, now_ms)
        return {"ok": True, "stored": len(minutes)}

    @router.post("/api/tape/open-interest")
    async def open_interest(request: Request):
        try:
            body = await authed_body(request)
            parse_source(body)
            if not _DATE.match(str(body.get("tradeDate", ""))):
                raise Invalid("bad tradeDate")
            rows = body.get("contracts")
            if not isinstance(rows, list) or len(rows) > MAX_OI_ROWS:
                raise Invalid(f"contracts must be an array of at most {MAX_OI_ROWS}")
            for r in rows:
                if not (isinstance(r, dict) and isinstance(r.get("symbol"), str)
                        and _OCC.match(r["symbol"]) and _count(r.get("oi")) and _is_int(r.get("takenMs"))):
                    raise Invalid("each contract needs an OCC symbol, oi and takenMs")
        except _Refuse as r:
            return JSONResponse({"error": r.message}, r.status)
        except Invalid as e:
            return JSONResponse({"error": str(e)}, 400)
        now_ms = int(time.time() * 1000)
        with store.transaction() as db:
            db.executemany("INSERT OR REPLACE INTO open_interest VALUES (?, ?, ?, ?, ?, ?)",
                           [(body["source"], body["tradeDate"], r["symbol"], r["oi"], r["takenMs"], now_ms)
                            for r in rows])
            cutoff = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000 - OI_RETENTION_DAYS * 86_400))
            db.execute("DELETE FROM open_interest WHERE trade_date < ?", (cutoff,))
        return {"ok": True, "stored": len(rows)}

    @router.post("/api/tape/stock")
    async def stock(request: Request):
        try:
            body = await authed_body(request)
            now_ms = int(time.time() * 1000)
            parse_source(body)
            if not _TICKER.match(str(body.get("symbol", ""))):
                raise Invalid("bad symbol")
            minutes = body.get("minutes")
            if not isinstance(minutes, list) or len(minutes) > MAX_INGEST_MINUTES:
                raise Invalid(f"minutes must be an array of at most {MAX_INGEST_MINUTES}")
            for m in minutes:
                ms = m.get("minuteMs") if isinstance(m, dict) else None
                if not _is_int(ms) or ms % 60_000 or not (
                        now_ms - RETENTION_DAYS * DAY_MS <= ms <= now_ms + 120_000):
                    raise Invalid("bad minuteMs")
                _check_rows(m.get("levels"), "levels", STOCK_ROW_LEN, limit=MAX_STOCK_LEVELS_PER_MINUTE)
                if not _count(m.get("prints")):
                    raise Invalid("bad prints")
                if "last" in m and not _positive(m["last"], 1e6):
                    raise Invalid("bad last")
        except _Refuse as r:
            return JSONResponse({"error": r.message}, r.status)
        except Invalid as e:
            return JSONResponse({"error": str(e)}, 400)
        with store.transaction() as db:
            db.executemany("INSERT OR REPLACE INTO stock_flow VALUES (?, ?, ?, ?, ?, ?, ?)",
                           [(body["source"], body["symbol"], m["minuteMs"], json.dumps(m["levels"]),
                             m["prints"], m.get("last"), now_ms) for m in minutes])
            db.execute("DELETE FROM stock_flow WHERE minute_ms < ?", (now_ms - RETENTION_DAYS * DAY_MS,))
        return {"ok": True, "stored": len(minutes)}

    return router


class _Refuse(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def _store_minutes(store, source: str, combo: dict, minutes: list[dict], now_ms: int) -> None:
    key = (source, combo["symbol"], combo["root"], combo["expiration"])
    cutoff = now_ms - RETENTION_DAYS * DAY_MS
    with store.transaction() as db:
        db.executemany(
            "INSERT OR REPLACE INTO flow_series VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*key, m["minuteMs"], json.dumps(m["strikes"]), now_ms, m.get("spot"),
              json.dumps(m["pkgStrikes"]) if "pkgStrikes" in m else None,
              1 if m.get("partial") else None,
              json.dumps(m["premStrikes"]) if "premStrikes" in m else None,
              json.dumps(m["pkgPremStrikes"]) if "pkgPremStrikes" in m else None) for m in minutes])
        db.execute("DELETE FROM flow_series WHERE minute_ms < ?", (cutoff,))

        flagged = [m for m in minutes if "flags" in m]
        for m in flagged:
            db.execute("DELETE FROM flow_flags WHERE source = ? AND symbol = ? AND root = ? "
                       "AND expiration = ? AND minute_ms = ?", (*key, m["minuteMs"]))
        db.executemany(
            "INSERT OR REPLACE INTO flow_flags VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(*key, f["tsMs"], m["minuteMs"], f["right"], f["strike"], f["contracts"],
              round(f["premium"]), f["vwap"], f["bought"], f["sold"], f["unclassified"],
              f["exchanges"], f["fills"], f.get("spot"), f.get("pkgLegs"),
              round(f["pkgPremium"]) if "pkgPremium" in f else None, now_ms)
             for m in flagged for f in m["flags"]])
        if flagged:
            db.execute("DELETE FROM flow_flags WHERE minute_ms < ?", (cutoff,))


# -- reads ----------------------------------------------------------------------
# Each read is of one source. `p` carries it as p["source"] (choose_source).

def sources(store, symbol: str, root: str) -> list[str]:
    """The sources holding tape for this symbol and root, newest data first."""
    rows = store.query(
        """SELECT source, MAX(minute_ms) FROM flow_series WHERE symbol = ? AND root = ?
            GROUP BY source ORDER BY MAX(minute_ms) DESC, source""", (symbol, root))
    return [r[0] for r in rows]


def stored(store) -> list[tuple[str, str, bool]]:
    """(symbol, root, several expirations) for every combo with tape from any
    source: what can be read back whether or not it is still recorded here
    (stopped, or copied in from another machine). `several` is true when a day
    holds more than one expiration, so "All expirations" has something to sum."""
    rows = store.query(
        f"""SELECT symbol, root, MAX(n) FROM (
                SELECT symbol, root, COUNT(DISTINCT expiration) AS n FROM flow_series
                 GROUP BY symbol, root, source, {MINUTE_DAY_SQL})
             GROUP BY symbol, root ORDER BY symbol, root""")
    return [(s, r, n > 1) for s, r, n in rows]


def choose_source(store, symbol: str, root: str, asked: str | None, preferred: str | None) -> tuple[str, list[str]]:
    """(source to read, all sources with tape for symbol/root). `asked` (the
    page's pick) wins when it's a valid id; then `preferred` (the connection
    serving trade_stream) if it has tape; then the one with the newest tape.
    Per symbol and root, not per expiration, so the session list and every
    session in it come from the same source."""
    have = sources(store, symbol, root)
    if asked and _SOURCE.match(asked):
        return asked, have
    if preferred and preferred in have:
        return preferred, have
    return (have[0] if have else preferred or ""), have


def stock_sources(store, symbol: str) -> list[str]:
    """The sources holding a symbol's OWN prints (stock_flow), newest data
    first. Not `sources`: that asks about its options' tape, and the two can
    differ. One connection can carry SPY's options while only another carries
    its whole share tape, and a future's root is never its own symbol."""
    rows = store.query(
        """SELECT source, MAX(minute_ms) FROM stock_flow WHERE symbol = ?
            GROUP BY source ORDER BY MAX(minute_ms) DESC, source""", (symbol,))
    return [r[0] for r in rows]


def choose_stock_source(store, symbol: str, asked: str | None, preferred: str | None) -> tuple[str, list[str]]:
    """choose_source for a symbol's own prints: `asked` when valid, then
    `preferred` if it has them, then whichever has the newest."""
    have = stock_sources(store, symbol)
    if asked and _SOURCE.match(asked):
        return asked, have
    if preferred and preferred in have:
        return preferred, have
    return (have[0] if have else preferred or ""), have


def _rows(text: str | None, width: int = FLOW_ROW_LEN) -> list:
    try:
        rows = json.loads(text)
    except (TypeError, ValueError):
        return []
    return [r for r in rows if isinstance(r, list) and len(r) == width] if isinstance(rows, list) else []


def day_of(p: dict) -> str:
    """The trading day a read is of: `day` when given, else the expiration's
    own day, or today for one still to come (its tape so far is today's).
    A future's today is its session's, tomorrow's from 18:00 ET."""
    if p.get("day") and _DATE.match(p["day"]):
        return p["day"]
    today = tape_day(now_et(), is_future(p.get("symbol", "")))
    return p["expiration"] if p["expiration"] <= today else today


def _day(day: str, symbol: str = "") -> tuple[int, int]:
    """[start, end) in epoch ms of one ET trading day (a future's session)."""
    start = expiration_day_start_ms(day, is_future(symbol))
    return start, start + DAY_MS


def read_minutes(store, p: dict, since_ms: int) -> list[dict]:
    if p["expiration"] == ALL_EXPIRATIONS:
        return _read_all_minutes(store, p, since_ms)
    rows = store.query(
        """SELECT minute_ms, strikes, spot, pkg_strikes, partial, prem_strikes, pkg_prem_strikes
             FROM flow_series
            WHERE source = ? AND symbol = ? AND root = ? AND expiration = ?
              AND minute_ms > ? AND minute_ms >= ? AND minute_ms < ?
            ORDER BY minute_ms LIMIT ?""",
        (p["source"], p["symbol"], p["root"], p["expiration"], since_ms, *_day(day_of(p), p["symbol"]),
         MAX_READ_ROWS))
    out = []
    for ms, strikes, spot, pkg, partial, prem, pkg_prem in rows:
        m = {"minuteMs": ms, "strikes": _rows(strikes)}
        if spot is not None:
            m["spot"] = spot
        if pkg is not None:
            m["pkgStrikes"] = _rows(pkg)
        if partial:
            m["partial"] = True
        if prem is not None:
            m["premStrikes"] = _rows(prem)
        if pkg_prem is not None:
            m["pkgPremStrikes"] = _rows(pkg_prem)
        out.append(m)
    return out


def _merge_rows(into: dict, rows: list) -> None:
    """Add strike rows into {strike: row}, column by column."""
    for r in rows:
        have = into.get(r[0])
        into[r[0]] = list(r) if have is None else [r[0], *(a + b for a, b in zip(have[1:], r[1:]))]


def _read_all_minutes(store, p: dict, since_ms: int) -> list[dict]:
    """Every expiration recorded on the day, still to expire, as one tape:
    each minute's strike rows summed across expirations. A minute keeps
    pkgStrikes only when every expiration in it separated its spreads
    (absent means "not separated"), and is partial when any part was."""
    day = day_of(p)
    rows = store.query(
        """SELECT minute_ms, strikes, spot, pkg_strikes, partial, prem_strikes, pkg_prem_strikes
             FROM flow_series
            WHERE source = ? AND symbol = ? AND root = ? AND expiration >= ?
              AND minute_ms > ? AND minute_ms >= ? AND minute_ms < ?
            ORDER BY minute_ms""",
        (p["source"], p["symbol"], p["root"], day, since_ms, *_day(day, p["symbol"])))
    by_minute: dict[int, dict] = {}
    for ms, strikes, spot, pkg, partial, prem, pkg_prem in rows:
        m = by_minute.setdefault(ms, {"strikes": {}, "pkg": {}, "separated": True,
                                      "spot": None, "partial": False,
                                      "prem": {}, "pkgPrem": {}, "priced": True, "premSeparated": True})
        _merge_rows(m["strikes"], _rows(strikes))
        if pkg is None:
            m["separated"] = False
        else:
            _merge_rows(m["pkg"], _rows(pkg))
        # Premium only when every expiration in the minute sent it.
        if prem is None:
            m["priced"] = False
        else:
            _merge_rows(m["prem"], _rows(prem))
        if pkg_prem is None:
            m["premSeparated"] = False
        else:
            _merge_rows(m["pkgPrem"], _rows(pkg_prem))
        if m["spot"] is None and spot is not None:
            m["spot"] = spot
        m["partial"] = m["partial"] or bool(partial)
    out = []
    for ms in sorted(by_minute)[:MAX_READ_ROWS]:
        m = by_minute[ms]
        o = {"minuteMs": ms, "strikes": [m["strikes"][k] for k in sorted(m["strikes"])]}
        if m["spot"] is not None:
            o["spot"] = m["spot"]
        if m["separated"]:
            o["pkgStrikes"] = [m["pkg"][k] for k in sorted(m["pkg"])]
        if m["partial"]:
            o["partial"] = True
        if m["priced"]:
            o["premStrikes"] = [m["prem"][k] for k in sorted(m["prem"])]
            if m["premSeparated"]:
                o["pkgPremStrikes"] = [m["pkgPrem"][k] for k in sorted(m["pkgPrem"])]
        out.append(o)
    return out


def read_by_expiration(store, p: dict, from_ms: int, to_ms: int) -> dict:
    """Every expiration recorded on the day, still to expire, each one's
    strike rows summed over the minutes in [from_ms, to_ms) (0: no bound):
    the Flow tab's "Tape by expiration" map. Spread legs are kept apart the
    way the page needs them: `strikes` sums the minutes that separated their
    spread legs and `pkgStrikes` those legs, `unsepStrikes` the minutes that
    didn't (recorded before the separation existed). The same three in premium
    dollars (`premStrikes`, `pkgPremStrikes`, `unsepPremStrikes`) over the
    minutes that carried premium; `unpriced` counts those that didn't (sent
    by a recorder from before 2026-10-27). Also each one's minutes and
    partial minutes in the window, the window's recorded span, and the last
    spot in it."""
    day = day_of(p)
    start, end = _day(day, p["symbol"])
    lo, hi = max(start, from_ms or 0), min(end, to_ms or end)
    rows = store.query(
        """SELECT minute_ms, expiration, strikes, pkg_strikes, partial, spot, prem_strikes, pkg_prem_strikes
             FROM flow_series
            WHERE source = ? AND symbol = ? AND root = ? AND expiration >= ?
              AND minute_ms >= ? AND minute_ms < ?
            ORDER BY minute_ms""",
        (p["source"], p["symbol"], p["root"], day, lo, hi))
    by_exp: dict[str, dict] = {}
    first = last = None
    spot = None
    for ms, exp, strikes, pkg, partial, sp, prem, pkg_prem in rows:
        e = by_exp.setdefault(exp, {"strikes": {}, "pkg": {}, "unsep": {}, "minutes": 0,
                                    "partial": 0, "unseparated": 0,
                                    "prem": {}, "pkgPrem": {}, "unsepPrem": {}, "unpriced": 0})
        e["minutes"] += 1
        e["partial"] += 1 if partial else 0
        if pkg is None:
            e["unseparated"] += 1
            _merge_rows(e["unsep"], _rows(strikes))
        else:
            _merge_rows(e["strikes"], _rows(strikes))
            _merge_rows(e["pkg"], _rows(pkg))
        if prem is None:
            e["unpriced"] += 1
        elif pkg_prem is None:
            _merge_rows(e["unsepPrem"], _rows(prem))
        else:
            _merge_rows(e["prem"], _rows(prem))
            _merge_rows(e["pkgPrem"], _rows(pkg_prem))
        first = ms if first is None else first
        last = ms
        if sp is not None:
            spot = sp
    ordered = lambda d: [d[k] for k in sorted(d)]  # noqa: E731
    return {
        "firstMs": first, "lastMs": last, "spot": spot,
        "expirations": [{"expiration": exp, "minutes": e["minutes"], "partial": e["partial"],
                         "unseparated": e["unseparated"], "strikes": ordered(e["strikes"]),
                         "pkgStrikes": ordered(e["pkg"]), "unsepStrikes": ordered(e["unsep"]),
                         "unpriced": e["unpriced"], "premStrikes": ordered(e["prem"]),
                         "pkgPremStrikes": ordered(e["pkgPrem"]), "unsepPremStrikes": ordered(e["unsepPrem"])}
                        for exp, e in sorted(by_exp.items())],
    }


def read_flags(store, p: dict, since_ms: int, min_premium: int) -> list[dict]:
    """Large orders, newest first. With expiration ALL, every expiration
    recorded that day, each flag naming its own."""
    every = p["expiration"] == ALL_EXPIRATIONS
    day = day_of(p)
    rows = store.query(
        f"""SELECT ts_ms, option_right, strike, contracts, premium, vwap, bought, sold, unclassified,
                  exchanges, fills, spot, pkg_legs, pkg_premium, expiration
             FROM flow_flags
            WHERE source = ? AND symbol = ? AND root = ? AND expiration {'>=' if every else '='} ?
              AND ts_ms > ? AND ts_ms >= ? AND ts_ms < ? AND COALESCE(pkg_premium, premium) >= ?
            ORDER BY ts_ms DESC, premium DESC LIMIT ?""",
        (p["source"], p["symbol"], p["root"], day if every else p["expiration"], since_ms,
         *_day(day, p["symbol"]), min_premium, MAX_FLAG_READ_ROWS))
    keys = ("tsMs", "right", "strike", "contracts", "premium", "vwap", "bought", "sold",
            "unclassified", "exchanges", "fills")
    out = []
    for r in rows:
        f = dict(zip(keys, r[:11]))
        if r[11] is not None:
            f["spot"] = r[11]
        if r[12] is not None and r[13] is not None:
            f["pkgLegs"], f["pkgPremium"] = r[12], r[13]
        if every:
            f["expiration"] = r[14]
        out.append(f)
    return out


def read_stock_minutes(store, source: str, symbol: str, date: str, since_ms: int) -> list[dict]:
    """One stock's share flow on one day, oldest first. The day runs from
    00:00 UTC, the same boundary as expiration_day_start_ms; a future's
    (its own tape) is its session, from 22:00 UTC the evening before."""
    start = expiration_day_start_ms(date, is_future(symbol))
    rows = store.query(
        """SELECT minute_ms, levels, prints, last FROM stock_flow
            WHERE source = ? AND symbol = ? AND minute_ms >= ? AND minute_ms < ? AND minute_ms > ?
            ORDER BY minute_ms LIMIT ?""",
        (source, symbol, start, start + DAY_MS, since_ms, MAX_READ_ROWS))
    out = []
    for ms, levels, prints, last in rows:
        m = {"minuteMs": ms, "levels": _rows(levels, STOCK_ROW_LEN), "prints": prints}
        if last is not None:
            m["last"] = last
        out.append(m)
    return out


def _prior_stock_day(store, source: str, symbol: str, date: str) -> str | None:
    """The newest day before `date` with prints of `symbol` from `source`."""
    futures = is_future(symbol)
    start = expiration_day_start_ms(date, futures)
    row = store.query(
        "SELECT MAX(minute_ms) FROM stock_flow WHERE source = ? AND symbol = ? AND minute_ms < ? AND prints > 0",
        (source, symbol, start))
    if not row or row[0][0] is None:
        return None
    # The day that minute is filed under, as MINUTE_DAY_SQL / FUTURES_MINUTE_DAY_SQL.
    return datetime.fromtimestamp(row[0][0] / 1000 + (7200 if futures else 0), timezone.utc).date().isoformat()


MAX_EARLIER_DAYS = 9


def read_stock_earlier(store, source: str, symbol: str, date: str, days: int) -> dict:
    """The `days` days before `date` that have prints of `symbol` (days not
    recorded or not traded skipped), oldest first, as {"days", "minutes"}:
    the footprint's bars over several sessions."""
    found, day = [], date
    for _ in range(max(0, min(days, MAX_EARLIER_DAYS))):
        day = _prior_stock_day(store, source, symbol, day)
        if day is None:
            break
        found.append(day)
    found.reverse()
    minutes = [m for d in found for m in read_stock_minutes(store, source, symbol, d, 0)]
    return {"days": found, "minutes": minutes}


def read_stock_prior(store, source: str, symbol: str, date: str) -> dict | None:
    """The newest earlier day with prints of `symbol` from `source`, as
    {"date", "volume"}: every share or contract that traded on it, whatever
    its side. The order-flow card sizes its bias shift against it, so the
    size doesn't grow through a live session. None when there is none."""
    futures = is_future(symbol)
    day = _prior_stock_day(store, source, symbol, date)
    if day is None:
        return None
    day_start = expiration_day_start_ms(day, futures)
    rows = store.query(
        "SELECT levels FROM stock_flow WHERE source = ? AND symbol = ? AND minute_ms >= ? AND minute_ms < ?",
        (source, symbol, day_start, day_start + DAY_MS))
    volume = sum(sum(r[1:]) for (levels,) in rows for r in _rows(levels, STOCK_ROW_LEN))
    return {"date": day, "volume": volume}


def read_sessions(store, source: str, symbol: str, root: str) -> list[dict]:
    """One per trading day with tape, newest first: the day's front
    expiration, the nearest with tape that day and not already expired. That
    is the 0DTE on a day that had one; for a stock without, the expiration it
    was recorded on in its place. A 1DTE recorded alongside isn't listed as
    the day's own, but is in its `expirations`: every expiration with tape
    that day, nearest first, each with its minutes and span, so one
    recorded with "every expiration" can be read on its own."""
    rows = store.query(
        f"""SELECT {FUTURES_MINUTE_DAY_SQL if is_future(symbol) else MINUTE_DAY_SQL} AS day,
                   expiration, COUNT(*), MIN(minute_ms), MAX(minute_ms)
              FROM flow_series
             WHERE source = ? AND symbol = ? AND root = ?
             GROUP BY day, expiration HAVING expiration >= day
             ORDER BY day DESC, expiration""",
        (source, symbol, root))
    out = []
    for day, e, n, a, b in rows:
        one = {"expiration": e, "minutes": n, "firstMs": a, "lastMs": b}
        if out and out[-1]["day"] == day:
            out[-1]["expirations"].append(one)
            continue
        if len(out) == 60:
            break
        out.append({"day": day, **one, "expirations": [dict(one)]})
    return out


# The OCC symbol's tail after the root: YYMMDD, C or P, strike x 1000 in 8 digits.
_OCC_TAIL = 15
# Snapshot days looked back over to find the latest two.
OI_DAYS_LOOKED = 10


def _oi_rows(store, source: str, root: str, trade_date: str) -> dict[str, tuple[int, int]]:
    """{contract: (open interest, taken_ms)} for one root on one snapshot
    day: the day's latest figure, and when the recorder first had it."""
    return {contract: (oi, taken) for contract, oi, taken in store.query(
        f"""SELECT contract, oi, taken_ms FROM open_interest
             WHERE source = ? AND trade_date = ? AND contract >= ? AND contract < ?
               AND length(contract) = {len(root) + _OCC_TAIL}""",
        (source, trade_date, root, root + "~"))}


def read_oi_change(store, source: str, symbol: str, root: str, today: str) -> dict | None:
    """How each contract's open interest changed between the latest two
    settlements the recorder's snapshots hold (recorder/store.py
    open_interest: each day's latest figure, with when it was first had), up
    to `today`, beside the tape recorded in between: the open vs close read
    (docs/tape-notes.md 8.1). The later settlement's figure less the
    earlier's is contracts opened minus closed over the session(s) between.

    Snapshot days are read oldest first, and each contract's figure that
    differs from the one before it is a change at the time it was had (one
    snapshot's changes share a time). A snapshot's changes start a new
    settlement when chain_oi.new_settlement() says so against the current
    settlement's start and contracts. Otherwise they're the same settlement still arriving, or
    revised: a future's evening figures are corrected the next morning, a
    handful of contracts (1, 1 and 8 of /ES's 18,000 on 2026-11-02/03,
    against 4,131 for a settlement), and the recorder may first have them
    long after they came. A day that only repeats the figures before
    it (a Sunday, or a day whose chain hadn't yet changed) adds nothing. A
    stock's or an index's settlement is labelled with the day it was first
    had on, the morning after the session it counts; a future's with the
    session it was first had in (its evening figures come after the
    session's 17:00 ET close, in the next). A snapshot day keeps only its
    latest figure, so a revision replaced the same day by the next
    settlement is lost to it. Only contracts in both settlements are
    paired; a contract that expired in between has no later figure. The
    tape is each expiration's strike rows summed over the window, kept
    apart as read_by_expiration keeps them (`strikes` from minutes that
    separated spread legs, `pkgStrikes` those legs, `unsepStrikes` minutes
    that didn't). None when there aren't two settlements."""
    futures = is_future(symbol)
    days = [d for (d,) in store.query(
        f"""SELECT DISTINCT trade_date FROM open_interest
             WHERE source = ? AND trade_date <= ? AND contract >= ? AND contract < ?
               AND length(contract) = {len(root) + _OCC_TAIL}
             ORDER BY trade_date DESC LIMIT ?""",
        (source, today, root, root + "~", OI_DAYS_LOOKED))]

    def label(day: str, ms: int) -> str:
        return session_date_of(datetime.fromtimestamp(ms / 1000, timezone.utc), True) if futures else day

    # [label, {contract: oi}, start ms, {contracts its days list}], oldest first.
    settled: list[list] = []
    for d in sorted(days):
        rows = _oi_rows(store, source, root, d)
        if not rows:
            continue
        if not settled:
            start = min(t for _, t in rows.values())
            settled.append([label(d, start), {c: oi for c, (oi, _) in rows.items()}, start, set(rows)])
            continue
        # By snapshot (taken time): changed figures, and contracts listed
        # since, which have no earlier figure and join whichever settlement
        # is current when they came.
        snaps: dict[int, list] = {}
        for c, (oi, t) in rows.items():
            if settled[-1][1].get(c) != oi:
                snaps.setdefault(t, []).append((c, oi))
        for t in sorted(snaps):
            last = settled[-1]
            changed = sum(1 for c, _ in snaps[t] if c in last[1])
            if chain_oi.new_settlement(symbol, last[2], t, changed, len(last[1])):
                settled.append([label(d, t), dict(last[1]), t, set()])
            settled[-1][1].update(snaps[t])
        settled[-1][3] |= rows.keys()
    if len(settled) < 2:
        return None
    (d0, before, taken0, listed0), (d1, after, taken1, listed1) = settled[-2:]
    before = {c: before[c] for c in listed0}
    after = {c: after[c] for c in listed1}

    by_exp: dict[str, dict] = {}

    def exp_of(contract: str) -> dict:
        tail = contract[len(root):]
        exp = f"20{tail[0:2]}-{tail[2:4]}-{tail[4:6]}"
        return by_exp.setdefault(exp, {"oi": [], "strikes": {}, "pkg": {}, "unsep": {}, "minutes": 0})

    for contract, oi1 in after.items():
        if contract in before:
            tail = contract[len(root):]
            exp_of(contract)["oi"].append([int(tail[7:]) / 1000, tail[6], before[contract], oi1])

    lo, hi = expiration_day_start_ms(d0, futures), expiration_day_start_ms(d1, futures)
    flow_days = set()
    for ms, exp, strikes, pkg in store.query(
            """SELECT minute_ms, expiration, strikes, pkg_strikes FROM flow_series
                WHERE source = ? AND symbol = ? AND root = ? AND expiration >= ?
                  AND minute_ms >= ? AND minute_ms < ?""",
            (source, symbol, root, d1, lo, hi)):
        e = by_exp.get(exp)
        if e is None:
            continue    # no open interest paired for it: nothing to set the tape beside
        e["minutes"] += 1
        flow_days.add((ms - lo) // DAY_MS)
        if pkg is None:
            _merge_rows(e["unsep"], _rows(strikes))
        else:
            _merge_rows(e["strikes"], _rows(strikes))
            _merge_rows(e["pkg"], _rows(pkg))
    ordered = lambda d: [d[k] for k in sorted(d)]  # noqa: E731
    return {
        "from": d0, "to": d1, "fromTakenMs": taken0, "toTakenMs": taken1,
        "paired": sum(len(e["oi"]) for e in by_exp.values()),
        "onlyLater": sum(1 for c in after if c not in before),
        "flowDays": len(flow_days),
        "expirations": [{"expiration": exp, "minutes": e["minutes"], "oi": sorted(e["oi"]),
                         "strikes": ordered(e["strikes"]), "pkgStrikes": ordered(e["pkg"]),
                         "unsepStrikes": ordered(e["unsep"])}
                        for exp, e in sorted(by_exp.items())],
    }


# -- what the recorder has uploaded, by source ---------------------------------
# The dashboard's own copy (flow, large orders, share flow, open interest) is
# apart from the recorder's tape files (server/tape_files.py): deleting tape
# leaves it, so the Recorder tab shows and deletes it on its own.

def uploaded(store) -> list[dict]:
    """Each source's uploaded days: the first and last of its flow (option
    and share minutes, large orders) and of its open interest."""
    out: dict[str, dict] = {}

    def day(ms):
        return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")

    for table, col in (("flow_series", "minute_ms"), ("stock_flow", "minute_ms"), ("flow_flags", "ts_ms")):
        for source, lo, hi in store.query(f"SELECT source, MIN({col}), MAX({col}) FROM {table} GROUP BY source"):
            s = out.setdefault(source, {"source": source, "flowFirst": None, "flowLast": None,
                                        "oiFirst": None, "oiLast": None})
            s["flowFirst"] = min(filter(None, (s["flowFirst"], day(lo))))
            s["flowLast"] = max(filter(None, (s["flowLast"], day(hi))))
    for source, lo, hi in store.query("SELECT source, MIN(trade_date), MAX(trade_date) FROM open_interest "
                                      "GROUP BY source"):
        s = out.setdefault(source, {"source": source, "flowFirst": None, "flowLast": None})
        s["oiFirst"], s["oiLast"] = lo, hi
    return [out[k] for k in sorted(out)]


def delete_uploaded(store, source: str, before: str | None) -> int:
    """Delete `source`'s uploaded days before `before` (YYYY-MM-DD), or all
    of them when None. A day is cut where the reads cut it: 00:00 UTC, or
    a future's session start. Returns the rows deleted. Raises ValueError."""
    if not _SOURCE.match(source or ""):
        raise ValueError("not a connection id")
    if before is not None and not _DATE.match(before):
        raise ValueError("before must be a date, YYYY-MM-DD")
    with store.transaction() as db:
        n = 0
        for table, col in (("flow_series", "minute_ms"), ("flow_flags", "ts_ms"), ("stock_flow", "minute_ms")):
            if before is None:
                n += db.execute(f"DELETE FROM {table} WHERE source = ?", (source,)).rowcount
                continue
            for futures in (False, True):
                n += db.execute(
                    f"DELETE FROM {table} WHERE source = ? AND {col} < ? AND "
                    f"(substr(symbol, 1, 1) = '/') = ?",
                    (source, expiration_day_start_ms(before, futures), futures)).rowcount
        n += db.execute("DELETE FROM open_interest WHERE source = ?" + (" AND trade_date < ?" if before else ""),
                        (source, before) if before else (source,)).rowcount
    return n
