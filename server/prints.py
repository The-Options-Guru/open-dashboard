"""A symbol's own prints, one by one, from the recorder's tape on this
computer: range bars and large orders for the Flow tab's order-flow cards.

The per-minute totals the recorder uploads (server/tape.py stock_flow) can't
give either. A range bar ends where price, not the clock, says, and a large
order is a run of prints in one millisecond. So these are read from the tape
file itself (recorder/data/tape-<connection>[-futures].sqlite, recorder/
store.py `stock_prints`), read-only, while the recorder goes on writing it
(WAL). A tape copied in from another computer has the totals but not this
file, and the answer says so (`available` false).

Rules that are easy to undo:

  - **An order is every print on one side in one millisecond.** Measured on
    /ES 2026-11-16: 25 single prints all day were 100+ contracts, but 270
    same-millisecond, same-side groups were, a median 12 prints each, 193 of
    them across several prices (a sweep). The exchange stamps one aggressive
    order's fills with one match time, so the millisecond is where its
    pieces meet. Wider windows join separate orders (250 ms gave 420).
  - **Side is the quote at the print**, as everywhere on the tab (recorder/
    classify.py): at or near the ask bought, at or near the bid sold.
  - **A late report moves nothing.** A stock's off-exchange prints (exchange
    D, or FINRA from IBKR: the FINRA reporting facilities) can be reported late, at a price
    from before; let one into a range bar and it ends the bar on a price
    nobody was trading at then. One away from its own quote by more than a
    tick still counts as volume (`off`), with no side, and an order made of
    them is a block with no direction. So does a stock's print on any venue
    far outside its quote (LATE_FAR): feeds don't always name the venue.
    Not a near one: a sweep on an exchange prints beyond the quote stamped
    before it, and is the order most worth seeing (on /ES and /NQ the first
    version of this rule dropped 128 and 411 of a day's large orders that way).
  - **Sale conditions come first**, when the feed sends them (core/
    saleconds.py). A package (contingent), average-price, derivatively priced or
    out-of-sequence print has no side and no level wherever it printed; an
    intermarket sweep (F) is a trade now wherever it printed (SPY
    2026-12-21 09:40:33: every exchange sold 50c under a quote stamped
    before the drop). The distance rules are for the rest, and for Tradier,
    which sends none. Such an order is tagged with its kind (`tag`); a
    package is matched to an options trade it may have hedged (`leg`,
    find_leg), when one fits: that's what shows it as a hedge.
  - **A block is one print of BLOCK_SHARES or more** with a side: one
    trade negotiated whole, not an order eating the book (SPY 2026-12-21
    11:24:35: 475,889 shares 11c under the bid, off-exchange). Tagged
    `block`; a stock's only.
  - **A bar never spans time not recorded.** When the recorder was off, the
    bar in progress ends and the next starts fresh, marked `gapBefore`;
    an order's outcome across such a hole is unknown, never a guess.
  - **Outcomes are read once their minute is over**, from the seconds after
    the order's own: `moved` (price went OUTCOME_TICKS past the order's far
    end its way), else `trapped` (it didn't, and the minute's last price
    was past the order's average against it: those buyers are losing),
    else `held`. Until then `pending`. Judged when first shown, from a
    per-second high, low and last kept for the day.
  - **A stock's opening and closing auctions are one print each**, often
    the day's largest (SPY's close 2026-11-16: 2.26M shares at 16:00:00.237;
    NVDA's open 5.1M at 09:30:04.4). One print in AUCTION_WINDOWS is
    labelled `auction`, with no side and no outcome: it is the cross, not
    someone hitting the offer.
  - **Repeats are fills.** size * seen, as every total in the tape.

Everything is incremental. A day's state is kept per (file, symbol, day) and
each read takes only prints since the last, held back HOLD_MS so a print
still being written isn't missed. A finished day is kept as it is.
"""

import bisect
import heapq
import math
from array import array
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from core import blackscholes, saleconds
from core.sessions import ET, is_future

DAY_MS = 86_400_000
HOLD_MS = 5_000              # the recorder flushes every second (record.py)
OUTCOME_MS = 60_000
OUTCOME_TICKS = 2
AUTO_RANK = 200              # the auto size: the 200th largest order of a day
KEEP_ORDERS = 20_000         # orders kept per day; the smallest go first
MAX_STATES = 12              # (file, symbol, day) kept in memory
MAX_RANGES = 4               # range sizes kept per day
MAX_BARS = 6_000             # a range too small for the day is refused
# A stock's auctions, (from, to) in ET seconds after midnight.
AUCTION_WINDOWS = ((9 * 3600 + 30 * 60, 9 * 3600 + 30 * 60 + 10), (16 * 3600, 16 * 3600 + 5))
BUY = ("ask", "near_ask")
SELL = ("bid", "near_bid")


def tape_path(folder: Path, source: str, symbol: str) -> Path:
    """The tape file holding `symbol`'s prints from `source`
    (recorder/config.py names it): a future's run has its own."""
    return Path(folder) / f"tape-{source}{'-futures' if is_future(symbol) else ''}.sqlite"


def day_start_ms(day: str, futures: bool) -> int:
    """server/tape.py expiration_day_start_ms: 00:00 UTC, or 22:00 UTC the
    evening before for a future's session."""
    d = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000) - (7_200_000 if futures else 0)


# Off-exchange (the FINRA reporting facilities): Tradier and tastytrade say
# "D", IBKR "FINRA". IBKR sends the reference-price prints Tradier drops (SPY
# 2026-11-25: 2.6M shares at $718.53 with SPY at $703, docs/feed-measurements.md).
# Keep in step with recorder/pusher.py OFF_EXCHANGE.
LATE_EXCH = ("D", "FINRA")
# A stock's print this far outside its own quote is a late report whatever
# venue it names: the larger of 25 cents and 0.04% of the price (SPY ~29c).
# tastytrade names every SPY print "Q", its FINRA reports too (2026-12-18:
# 127k-share prints at $716.43 all afternoon with SPY at $726), and IBKR sent
# a 460k block on "CHX" 41c under the bid (09:59:37). An exchange sweep
# prints beyond the quote stamped before it by a few cents, not this far.
# Not for futures (a fast /ES sweep can run that far) nor in AUCTION_WINDOWS
# (NVDA's opening cross 2026-12-18: 11.2M shares 46c over the pre-open
# quote, a real price). Keep in step with recorder/pusher.py LATE_FAR_*.
LATE_FAR = 0.25
LATE_FAR_SHARE = 0.0004
BLOCK_SHARES = 10_000        # the exchanges' own definition of a block
# A package's options trade: within this of the stock print, either way (the
# 2026-12-21 matches were 50 ms to 1.1 s apart), and the shares between these
# per share of the contracts (a delta: SPY's 86,000 for 2,000 calls, 0.43),
# and within LEG_DELTA of the option's own delta at its price (NVDA's 27,000
# at 10:40:12 came beside 3,000 puts of delta ~0.45: 0.09, not its hedge).
LEG_MS = 3_000
LEG_RATIO = (0.02, 1.05)
LEG_DELTA = 0.12
LEG_RATE = 0.05             # the dashboard's default risk_free_rate


def side_of(side: str, price: float, bid, ask, tick: float, exch: str = "", far: bool = True,
            kind: str | None = None) -> int:
    """1 bought, -1 sold, 0 neither; None for a print that isn't a trade at
    that moment and price (no side, no price move): one whose sale
    conditions say so (`kind`, saleconds.NOT_NOW), else an off-exchange
    print away from its own quote by more than a tick, or a stock's print
    on any venue more than LATE_FAR away. Never a sweep's."""
    if kind in saleconds.NOT_NOW:
        return None
    if kind == "auction":       # a real price, nobody's side
        return 0
    if kind != "sweep" and bid is not None and ask is not None and ask >= bid > 0:
        out = max(price - ask, bid - price)
        if exch in LATE_EXCH and out > max(tick, 1e-9) + 1e-9:
            return None
        if far and out > max(LATE_FAR, price * LATE_FAR_SHARE) + 1e-9:
            return None
    return 1 if side in BUY else -1 if side in SELL else 0


def nice_floor(n: float) -> int:
    """The largest of 1, 2, 2.5, 5 x 10^k at or below n (at least 1)."""
    if not n or n < 1:
        return 1
    mag = 10 ** int(math.floor(math.log10(n)))
    for m in (5, 2.5, 2, 1):
        if m * mag <= n:
            return int(m * mag) if m * mag >= 1 else 1
    return 1


class Coverage:
    """When the recorder was recording `symbol`: its sessions, merged. Only
    sessions whose `stocks` names the symbol count (recorder/store.py: those
    before 2026-10-03 carried a stock for spot but kept none of its prints)."""

    def __init__(self, spans):
        merged = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1] + 1_000:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.spans = merged

    @classmethod
    def read(cls, db, symbol: str):
        rows = db.execute(
            """SELECT started_ms, COALESCE(ended_ms, started_ms) FROM sessions
                WHERE stocks IS NOT NULL AND (',' || stocks || ',') LIKE '%,' || ? || ',%'""",
            (symbol,)).fetchall()
        return cls(rows)

    def whole(self, a: int, b: int) -> bool:
        """Whether [a, b] lies inside one recorded span."""
        return any(s <= a and b <= e for s, e in self.spans)


class RangeBars:
    """Range bars of `size` (a price): a bar takes prints until one would
    stretch its high - low past `size`; that print starts the next."""

    def __init__(self, size: float):
        self.size = size
        self.bars = []
        self.bar = None
        self._gap = False

    def gap(self):
        """Time not recorded: the bar in progress ends here."""
        if self.bar:
            self.bars.append(self.bar)
            self.bar = None
        self._gap = True

    def add(self, ts: int, price: float, size: int, side, eps: float):
        b = self.bar
        if side is None:     # away from the quote: volume, no price, no side
            if b:
                b["off"] += size
                b["t1"] = ts
            return
        if b and max(b["high"], price) - min(b["low"], price) > self.size + eps:
            self.bars.append(b)
            b = None
        if b is None:
            b = self.bar = {"t0": ts, "t1": ts, "open": price, "high": price, "low": price, "close": price,
                            "buy": 0, "sell": 0, "unk": 0, "off": 0, "levels": {}, "dHigh": 0, "dLow": 0,
                            "gapBefore": self._gap and bool(self.bars)}
            self._gap = False
        b["t1"] = ts
        b["close"] = price
        b["high"] = max(b["high"], price)
        b["low"] = min(b["low"], price)
        cell = b["levels"].setdefault(price, [0, 0, 0])
        k = 0 if side > 0 else 1 if side < 0 else 2
        cell[k] += size
        b["buy" if k == 0 else "sell" if k == 1 else "unk"] += size
        d = b["buy"] - b["sell"]     # delta's high and low within the bar, print by print
        if d > b["dHigh"]:
            b["dHigh"] = d
        elif d < b["dLow"]:
            b["dLow"] = d

    def count(self) -> int:
        return len(self.bars) + (1 if self.bar else 0)

    def out(self, since: int) -> list[dict]:
        """Bars still going at or after `since`, oldest first; the last one
        `closed` false while it's still taking prints."""
        def view(b, closed):
            return {"t0": b["t0"], "t1": b["t1"], "open": b["open"], "high": b["high"], "low": b["low"],
                    "close": b["close"], "buy": b["buy"], "sell": b["sell"], "unk": b["unk"], "off": b["off"],
                    "dHigh": b["dHigh"], "dLow": b["dLow"], "gapBefore": b["gapBefore"], "closed": closed,
                    "levels": [[p, *c] for p, c in sorted(b["levels"].items())]}
        out = [view(b, True) for b in self.bars if b["t1"] >= since]
        if self.bar and self.bar["t1"] >= since:
            out.append(view(self.bar, False))
        return out


class DayState:
    """One symbol's prints on one day in one tape file, read so far."""

    def __init__(self, path: Path, symbol: str, day: str):
        self.path, self.symbol, self.day = path, symbol, day
        self.start = day_start_ms(day, is_future(symbol))
        self.end = self.start + DAY_MS
        self.through = self.start - 1       # every print at or before this is in
        self.done = False
        self.lock = threading.Lock()
        self.used = time.time()
        # A stock's step is a cent (off-exchange prints come in fractions of
        # one, which say nothing about the market's). A future's is the
        # smallest step between two prices traded so far, which can only
        # shrink as more trade: early in a session it may still be too big.
        self.futures = is_future(symbol)
        self.tick = None if self.futures else 0.01
        self._prices = []                   # a future's distinct prices, sorted
        self.last_price = None
        self.last_ts = None
        self.volume = 0
        self.prints = 0
        self.off = 0
        self.ranges: dict[float, RangeBars] = {}
        self.orders = []                    # oldest first
        self.top = []                       # min-heap of the AUTO_RANK largest sizes
        # Per second of the day: high, low and last price traded (NaN: none).
        n = DAY_MS // 1000
        self.sec_hi = array("d", [math.nan]) * n
        self.sec_lo = array("d", [math.nan]) * n
        self.sec_last = array("d", [math.nan]) * n
        self.keep_floor = 1
        self.group = {}                     # side -> the order being gathered, this ms
        self.group_ts = None
        self.coverage = Coverage([])
        self.has_cond = None
        self.auctions = []
        if not is_future(symbol):
            midnight = int(datetime.fromisoformat(day).replace(tzinfo=ET).timestamp() * 1000)
            self.auctions = [(midnight + a * 1000, midnight + b * 1000) for a, b in AUCTION_WINDOWS]

    def far(self, ts: int) -> bool:
        """Whether side_of's LATE_FAR rule applies to a print at `ts`: a
        stock's, outside its auctions."""
        return not self.futures and not any(a <= ts < b for a, b in self.auctions)

    # -- reading ---------------------------------------------------------

    def _rows(self, db, after: int, upto: int):
        # A tape the recorder hasn't opened since 0.9.81 has no conditions.
        if self.has_cond is None:
            self.has_cond = any(r[1] == "cond" for r in db.execute("PRAGMA table_info(stock_prints)"))
        return db.execute(
            f"""SELECT ts_ms, price, size * seen, side, bid, ask, exch, {"cond" if self.has_cond else "NULL"}, size
                  FROM stock_prints
                 WHERE symbol = ? AND ts_ms > ? AND ts_ms <= ? ORDER BY ts_ms, rowid""",
            (self.symbol, after, upto))

    def update(self, db, now_ms: int):
        if self.done:
            return
        upto = min(self.end - 1, now_ms - HOLD_MS)
        if upto <= self.through:
            return
        self.coverage = Coverage.read(db, self.symbol)
        for ts, price, size, side, bid, ask, exch, cond, one in self._rows(db, self.through, upto):
            self._feed(ts, price, size, side, bid, ask, exch, saleconds.kind(cond), one, self.ranges.values())
        self.through = upto
        self._close_group()
        if upto >= self.end - 1:
            self.done = True

    def _step(self, price: float):
        """A future's tick: the smallest step between distinct prices so far."""
        i = bisect.bisect_left(self._prices, price)
        if i < len(self._prices) and self._prices[i] == price:
            return
        for j in (i - 1, i):
            if 0 <= j < len(self._prices):
                d = round(abs(self._prices[j] - price), 6)
                if d > 0 and (self.tick is None or d < self.tick):
                    self.tick = d
        self._prices.insert(i, price)

    def add_range(self, db, size: float) -> RangeBars | None:
        """Range bars of `size`, built over everything read so far. None when
        the day already holds more than MAX_BARS of them."""
        rb = self.ranges.get(size)
        if rb:
            return rb
        rb = RangeBars(size)
        eps = (self.tick or 0.01) / 1000
        tick = self.tick or 0.01
        prev = None
        for ts, price, sz, side, bid, ask, exch, cond, _ in self._rows(db, self.start - 1, self.through):
            if prev is not None and not self.coverage.whole(prev, ts):
                rb.gap()
            rb.add(ts, price, sz, side_of(side, price, bid, ask, tick, exch, self.far(ts), saleconds.kind(cond)), eps)
            prev = ts
            if rb.count() > MAX_BARS:
                return None
        if len(self.ranges) >= MAX_RANGES:
            self.ranges.pop(next(iter(self.ranges)))
        self.ranges[size] = rb
        return rb

    # -- one print -------------------------------------------------------

    def _feed(self, ts, price, size, side, bid, ask, exch, kind, one, ranges):
        """One print: `size` its shares with repeats, `one` a single fill's."""
        if self.futures:
            self._step(price)
        tick = self.tick or 0.01
        s = side_of(side, price, bid, ask, tick, exch, self.far(ts), kind)
        if self.last_ts is not None and ranges and not self.coverage.whole(self.last_ts, ts):
            for rb in ranges:
                rb.gap()
        eps = tick / 1000
        for rb in ranges:
            rb.add(ts, price, size, s, eps)
        self.volume += size
        self.prints += 1
        if s is None:
            self.off += size
        else:
            i = (ts - self.start) // 1000
            if 0 <= i < len(self.sec_hi):
                hi, lo = self.sec_hi[i], self.sec_lo[i]
                self.sec_hi[i] = price if math.isnan(hi) else max(hi, price)
                self.sec_lo[i] = price if math.isnan(lo) else min(lo, price)
                self.sec_last[i] = price
            self.last_price = price
        self.last_ts = ts
        if ts != self.group_ts:
            self._close_group()
            self.group_ts = ts
        # Prints that aren't trades now go together by what their conditions
        # say they are, so a package and an average-price booking in the same
        # millisecond stay two.
        tag = (kind if kind in saleconds.NOT_NOW else None) if s is None else None
        key = ("off", tag) if s is None else s
        g = self.group.get(key)
        if g is None:
            g = self.group[key] = {"tsMs": ts, "side": 0 if s is None else s, "off": s is None, "size": 0,
                                   "pv": 0.0, "lo": price, "hi": price, "prints": 0, "prices": set(),
                                   "tag": tag}
        if kind == "auction" and not self.futures:
            g["cross"] = True
        if s is not None and not self.futures and (one or 0) >= BLOCK_SHARES:
            g["tag"] = "block"
        g["size"] += size
        g["pv"] += price * size
        g["lo"] = min(g["lo"], price)
        g["hi"] = max(g["hi"], price)
        g["prints"] += 1
        g["prices"].add(price)

    def _close_group(self):
        for g in self.group.values():
            size = g["size"]
            if len(self.top) < AUTO_RANK:
                heapq.heappush(self.top, size)
            elif size > self.top[0]:
                heapq.heapreplace(self.top, size)
            if size < self.keep_floor:
                continue
            g["prices"] = len(g["prices"])
            if g.get("cross") or (g["prints"] == 1 and any(a <= g["tsMs"] < b for a, b in self.auctions)):
                g["auction"] = True
                g["side"] = 0
            g["outcome"] = None if g["off"] or g["side"] == 0 else "pending"
            self.orders.append(g)
        self.group = {}
        if len(self.orders) > KEEP_ORDERS:
            sizes = sorted(o["size"] for o in self.orders)
            self.keep_floor = sizes[len(sizes) // 2] + 1
            self.orders = [o for o in self.orders if o["size"] >= self.keep_floor]

    def judge(self, o: dict):
        """Settle a shown order's outcome once its minute is over."""
        if o["outcome"] != "pending" or o["tsMs"] + OUTCOME_MS > self.through:
            return
        if not self.coverage.whole(o["tsMs"], o["tsMs"] + OUTCOME_MS):
            o["outcome"] = "unknown"
            return
        i0 = (o["tsMs"] - self.start) // 1000 + 1
        i1 = min(len(self.sec_hi), i0 + OUTCOME_MS // 1000)
        hi = [x for x in self.sec_hi[i0:i1] if not math.isnan(x)]
        lo = [x for x in self.sec_lo[i0:i1] if not math.isnan(x)]
        last = [x for x in self.sec_last[i0:i1] if not math.isnan(x)]
        vwap = o["pv"] / o["size"]
        o["best"] = (max(hi) if hi else vwap) if o["side"] > 0 else (min(lo) if lo else vwap)
        o["after"] = last[-1] if last else vwap
        o["outcome"] = judge(o["side"], vwap, o["lo"], o["hi"], o["best"], o["after"], self.tick or 0.01)

    # -- answers ---------------------------------------------------------

    def auto_min(self, partial: bool = False) -> int | None:
        """The AUTO_RANK-th largest order's size, rounded down to a round
        number; None before there are that many, unless `partial` (then the
        smallest of those there are). Prints.read uses it on a finished
        day; one still going borrows the day before's."""
        if len(self.top) >= AUTO_RANK or (partial and self.top):
            return nice_floor(self.top[0])
        return None


def judge(side: int, vwap: float, lo: float, hi: float, best: float, after: float, tick: float) -> str:
    """moved, trapped or held (module docstring). `best` is the furthest
    price went the order's way in its minute, `after` the minute's last."""
    eps = tick / 1000
    reach = OUTCOME_TICKS * tick - eps
    if side > 0:
        if best >= hi + reach:
            return "moved"
        return "trapped" if after < vwap - eps else "held"
    if best <= lo - reach:
        return "moved"
    return "trapped" if after > vwap + eps else "held"


class Prints:
    """The day states, shared by every request."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.states: dict[tuple, DayState] = {}

    def _state(self, path: Path, symbol: str, day: str) -> DayState:
        key = (str(path), symbol, day)
        with self.lock:
            st = self.states.get(key)
            if st is None:
                if len(self.states) >= MAX_STATES:
                    oldest = min(self.states, key=lambda k: self.states[k].used)
                    del self.states[oldest]
                st = self.states[key] = DayState(path, symbol, day)
            st.used = time.time()
            return st

    @staticmethod
    def _open(path: Path):
        db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
        db.execute("PRAGMA busy_timeout = 5000")
        return db

    def find_leg(self, symbol: str, o: dict) -> dict | None:
        """The options trade a package order hedged: the largest print of
        `symbol`'s options within LEG_MS of it, on any options tape in this
        folder, whose contracts' shares the order's are LEG_RATIO of. None
        when there's none (an expiration not recorded, another kind of
        package). Read once per order, after LEG_MS."""
        if is_future(symbol):
            return None
        best = None
        for path in sorted(self.folder.glob("tape-*.sqlite")):
            if path.name.endswith("-futures.sqlite"):
                continue
            try:
                db = self._open(path)
            except sqlite3.Error:
                continue
            try:
                for exp in _expirations(db, o["tsMs"]):
                    rows = db.execute(
                        """SELECT ts_ms, symbol, right, strike, price, SUM(size * seen), side FROM prints
                            WHERE expiration = ? AND ts_ms BETWEEN ? AND ? AND symbol > ? AND symbol < ?
                            GROUP BY ts_ms, symbol, side""",
                        (exp, o["tsMs"] - LEG_MS, o["tsMs"] + LEG_MS, symbol + "0", symbol + ":")).fetchall()
                    for ts, contract, right, strike, price, size, side in rows:
                        ratio = o["size"] / (size * 100) if size else 0
                        if not LEG_RATIO[0] <= ratio <= LEG_RATIO[1]:
                            continue
                        delta = option_delta(o["pv"] / o["size"], strike, exp, right, price, ts)
                        if delta is not None and abs(ratio - delta) > LEG_DELTA:
                            continue
                        key = (size, -abs(ts - o["tsMs"]))
                        if best is None or key > best[0]:
                            best = (key, {"tsMs": ts, "contract": contract, "expiration": exp, "right": right,
                                          "strike": strike, "price": price, "size": size,
                                          "side": 1 if side in BUY else -1 if side in SELL else 0,
                                          "ratio": round(ratio, 3)})
            except sqlite3.Error:
                continue
            finally:
                db.close()
        return best[1] if best else None

    def prior_day(self, db, symbol: str, day: str) -> str | None:
        """The newest earlier day with prints of `symbol` in this file."""
        futures = is_future(symbol)
        row = db.execute("SELECT MAX(ts_ms) FROM stock_prints WHERE symbol = ? AND ts_ms < ?",
                         (symbol, day_start_ms(day, futures))).fetchone()
        if not row or row[0] is None:
            return None
        return datetime.fromtimestamp(row[0] / 1000 + (7200 if futures else 0), timezone.utc).date().isoformat()

    def read(self, source: str, symbol: str, day: str, *, range_size: float | None = None,
             min_size: int | None = None, since: int = 0, now_ms: int | None = None) -> dict:
        """What the cards draw: the day's orders of at least `min_size` (the
        auto size when not given) going at or after `since`, and with
        `range_size` its range bars from `since` on."""
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        path = tape_path(self.folder, source, symbol)
        out = {"symbol": symbol, "date": day, "source": source}
        if not source or not path.exists():
            return {**out, "available": False,
                    "reason": "This computer's recorder has no tape for it. Prints are read from the recorder's "
                              "own file, which a copy from another computer doesn't bring."}
        try:
            db = self._open(path)
        except sqlite3.Error as e:
            return {**out, "available": False, "reason": f"couldn't open the tape: {e}"}
        try:
            st = self._state(path, symbol, day)
            with st.lock:
                size = round(range_size, 6) if range_size and range_size > 0 else None
                fresh = size is not None and st.through < st.start and size not in st.ranges
                if fresh:   # read the day once, for both
                    st.ranges[size] = RangeBars(size)
                st.update(db, now_ms)
                if fresh and st.ranges[size].count() > MAX_BARS:
                    del st.ranges[size]
                # A finished day sizes itself. A day still going is sized on
                # the last finished one, so the size holds still through it:
                # measured live on /ES 2026-11-17 at 21:55 ET, the thin
                # overnight hours alone made it 10 lots (632 orders), not 100.
                auto = st.auto_min() if st.done else None
                if auto is None:
                    prior = self.prior_day(db, symbol, day)
                    if prior:
                        ps = self._state(path, symbol, prior)
                        with ps.lock:
                            ps.update(db, now_ms)
                            auto = ps.auto_min()
                if auto is None:
                    auto = st.auto_min(partial=True)
                tick = st.tick or 0.01
                floor = min_size if min_size and min_size > 0 else (auto or 1)
                orders = []
                for o in st.orders:
                    if o["size"] >= floor and o["tsMs"] + OUTCOME_MS + HOLD_MS >= since:
                        st.judge(o)
                        if o.get("tag") == "package" and "leg" not in o and o["tsMs"] + LEG_MS <= st.through:
                            o["leg"] = self.find_leg(symbol, o) or {}
                        orders.append(_order_view(o))
                out.update(available=True, tick=tick, through=st.through, autoMin=auto, min=floor,
                           keptFrom=st.keep_floor, volume=st.volume, off=st.off, orders=orders,
                           outcomeMs=OUTCOME_MS, outcomeTicks=OUTCOME_TICKS)
                if size is not None:
                    rb = st.add_range(db, size)
                    if rb is None:
                        out.update(range=range_size, bars=None,
                                   rangeError=f"over {MAX_BARS:,} bars that day: pick a larger range")
                    else:
                        out.update(range=range_size, bars=rb.out(since))
                return out
        except sqlite3.Error as e:
            return {**out, "available": False, "reason": f"couldn't read the tape: {e}"}
        finally:
            db.close()


def option_delta(spot: float, strike: float, expiration: str, right: str, price: float, ts_ms: int):
    """An option's delta, as a size (0 to 1), at the price it traded for;
    1 when that's at or under what it's worth exercised (deep in the
    money); None when its price can't be explained."""
    try:
        close = datetime.fromisoformat(expiration).replace(hour=16, tzinfo=ET)
    except ValueError:
        return None
    t = (close.timestamp() * 1000 - ts_ms) / (365.0 * DAY_MS)
    kind = "call" if right == "C" else "put"
    if t <= 0:
        return None
    if price <= blackscholes.intrinsic(spot, strike, kind) + 1e-6:
        return 1.0
    sigma = blackscholes.implied_volatility(price, spot, strike, t, LEG_RATE, kind)
    if sigma is None:
        return None
    return abs(blackscholes.bs_delta(spot, strike, t, LEG_RATE, sigma, kind))


def _expirations(db, ts_ms: int) -> list[str]:
    """The expirations in a tape's options prints that hadn't expired by
    `ts_ms`'s day, one index probe each (prints_exp_ts)."""
    day = datetime.fromtimestamp(ts_ms / 1000, ET).date().isoformat()
    rows = db.execute(
        """WITH RECURSIVE e(x) AS (
               SELECT MIN(expiration) FROM prints WHERE expiration >= ?
               UNION ALL
               SELECT (SELECT MIN(expiration) FROM prints WHERE expiration > x) FROM e WHERE x IS NOT NULL)
           SELECT x FROM e WHERE x IS NOT NULL""", (day,)).fetchall()
    return [r[0] for r in rows]


def _order_view(o: dict) -> dict:
    v = {"tsMs": o["tsMs"], "side": o["side"], "size": o["size"], "vwap": round(o["pv"] / o["size"], 6),
         "lo": o["lo"], "hi": o["hi"], "prints": o["prints"], "prices": o["prices"]}
    if o["off"]:
        v["off"] = True
    if o.get("auction"):
        v["auction"] = True
    elif o.get("tag"):
        v["tag"] = o["tag"]
    if o.get("leg") is not None:
        v["leg"] = o["leg"] or None
    if o["outcome"]:
        v["outcome"] = o["outcome"]
    if "best" in o:
        v["best"], v["after"] = o["best"], o["after"]
    return v
