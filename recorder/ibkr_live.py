"""IBKR live recorder: futures order books (depth of book) and stocks'
every trade (tick-by-tick), from IB Gateway, for the Flow tab's order-book
heatmap and a complete share tape. Built 2026-11-23 for a test on Mint,
before the account's data was on, so everything about IBKR's side below is
from its documentation and ib_async's source, not measured.

    python recorder/ibkr_live.py --book /ES,/NQ --stock-book SPY --tape NVDA,SPY,QQQ

It is its own process, beside the dashboard's recorder, and records from its
own IB Gateway connection (read-only, its own client ID):

  - **Order book** (--book): reqMktDepth on each future's front month
    (CME, not smart depth). This file keeps the book from IBKR's raw
    position updates (apply_depth; ib_async's own book drifts), read on
    every packet through pendingTickersEvent, as are the trades; every
    --book-ms (default 1000) each book that changed is written whole, best
    first, as one row of data/book-ibkr.sqlite (`book`). A heatmap needs
    the resting size at each price over time, which snapshots give without
    replaying every insert/update/delete. `book_sessions` says when each
    symbol was being recorded, so a gap is drawn as a gap.
  - **Stock order book** (--stock-book, 2026-11-25): reqMktDepth with smart
    depth, IBKR's book merged across every exchange the account has depth
    for (free: IEX only; ArcaBook, TotalView, BZX... add theirs with no
    change here; IBKR names them in its 2152 message at start). Rows at one
    price from several exchanges are summed (book_row). A stock book isn't
    held back when crossed: across exchanges a moment's lock or cross is
    real, unlike on one futures exchange.
  - **Every trade** (--tape): reqTickByTickData "AllLast" per stock (every
    print on every venue, odd lots and off-exchange included, by IBKR's
    docs), each stamped with the stock's quote from an ordinary market data
    line at that moment and its side classified as everywhere else
    (classify.py). Written to data/tape-ibkr.sqlite (`stock_prints`, the
    same file shape as every recorder's), so the Flow tab's large prints and
    range bars read it as they read Tradier's, and its per-minute flow is
    uploaded each minute as source "ibkr" (pusher.push_stock).

Rules that are easy to undo:

  - **A trade's time is when it arrived, to the millisecond.** IBKR stamps a
    tick-by-tick trade with whole seconds only (and ib_async drops even
    that, using the message's arrival). The tape's "one order = one
    millisecond" rule (server/prints.py) then groups by arrival, which for a
    sweep delivered in one message is the same thing.
  - **FINRA is exchange "D".** IBKR names the off-exchange reporting
    facility FINRA where other feeds say D; prints.py's late-report rule
    looks for D.
  - **Limits.** IBKR allows 3 depth streams on an ordinary account (1 per
    100 market data lines with Quote Booster packs) and about 5 tick-by-tick
    streams per 100 lines. A refusal (errors 309, 10190) is logged and that
    symbol skipped; nothing else stops.
  - **Not subscribed (354, 10089, 10092...)**: logged once per symbol and
    asked again every RESUBSCRIBE_S, so turning the data on in Client
    Portal needs no restart.
  - **Gateway's daily restart** drops the connection; this reconnects with
    a growing pause (up to RECONNECT_MAX_S) and goes on.
  - **Gateway losing IBKR (1100) or getting it back (1101, 1102)** starts
    the connection over too: IBKR re-sends each book as fresh inserts, which
    on top of the old rows made a crossed book with duplicate prices
    (2026-11-25, /ES overnight). A book still crossed after CROSSED_S is
    asked for again, and a crossed book is never written.
  - **The computer sleeping** (a loop pause over SLEPT_S) ends the book
    session where it stopped, so the Flow tab draws the sleep as a gap
    instead of carrying the last book through it.

Every STATUS_S it writes data/ibkr-live-status.json and logs one line: its
own CPU (share of one core), depth updates and book rows per second, and per
stock the shares recorded since the line came up against IBKR's own day
volume over the same time (`complete`): the test of whether the tape is
every trade. tools/ibkr_compare.py sets it against Tradier's tape.
"""

import argparse
import asyncio
import json
import logging
import math
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

from classify import stock_row  # noqa: E402
from store import Store  # noqa: E402

log = logging.getLogger("ibkr-live")

SOURCE = "ibkr"
DEFAULT_CLIENT_ID = 90            # beside the dashboard's 47..51 (connectors/ibkr.py)
DEFAULT_INGEST = "http://127.0.0.1:8787/api/tape/ingest"
BOOK_ROWS = 20                    # asked for; CME through IBKR is said to give 10
BOOK_RETENTION_DAYS = 14
RESUBSCRIBE_S = 300
RECONNECT_MAX_S = 120
STATUS_S = 60
PUSH_S = 60
FLUSH_S = 1.0
TICK_S = 0.1
# Errors that mean "your account doesn't have this data", per IBKR's list.
NOT_SUBSCRIBED = {354, 10089, 10090, 10091, 10092, 10167, 10168}
TOO_MANY = {309, 10190, 101}
INFO = {2104, 2106, 2107, 2108, 2119, 2158, 2100, 2150}
# IB Gateway lost (1100) or got back (1101, 1102) its link to IBKR. On the
# way back IBKR sends each depth book again as fresh inserts, on top of what
# this file still holds: duplicate prices and a bid above the offer (seen
# 2026-11-25). So start the connection over: empty books, new subscriptions,
# and a new book session, so the outage shows as a gap.
GATEWAY_LINK = {1100, 1101, 1102}
CROSSED_S = 5.0                   # a book crossed this long is asked for again
SLEPT_S = 30.0                    # a loop pause this long means the computer slept
# Futures: the exchange each root trades on (front month via ContFuture).
FUTURE_EXCHANGE = {"ES": "CME", "MES": "CME", "NQ": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME",
                   "YM": "CBOT", "MYM": "CBOT", "CL": "NYMEX", "GC": "COMEX"}
EXCHANGE_ALIASES = {"FINRA": "D"}


# ---- pure pieces (test_ibkr_live.py) -------------------------------------

def parse_symbols(text: str | None) -> list[str]:
    return [s.strip().upper() for s in (text or "").split(",") if s.strip()]


def book_levels(levels, best_first=True) -> list[list[float]]:
    """DOMLevels or [price, size] pairs -> [[price, size], ...], empty and
    non-finite levels dropped."""
    out = []
    for lv in levels or []:
        if isinstance(lv, (list, tuple)) and not hasattr(lv, "price"):
            p, s = (lv[0], lv[1]) if len(lv) >= 2 else (None, None)
        else:
            p, s = getattr(lv, "price", None), getattr(lv, "size", None)
        try:
            p, s = float(p), float(s)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(p) and math.isfinite(s)) or p <= 0 or s <= 0:
            continue
        out.append([p, int(s) if s == int(s) else s])
    return out


def apply_depth(side: list, operation: int, position: int, price: float, size: float,
                max_rows: int = 0) -> None:
    """One IBKR depth update on one side of the book (a list of [price,
    size], best first), as IBKR defines it: insert at `position` pushes the
    rows below it down, delete closes the gap, update replaces. ib_async
    2.0.1 treats an insert as an overwrite and leaves gaps after a delete,
    so its domBids/domAsks fill with stale levels (duplicate prices, a bid
    above the offer); this file keeps its own book from the raw updates."""
    if position < 0:
        return
    if operation == 0:
        side.insert(min(position, len(side)), [price, size])
        if max_rows and len(side) > max_rows:
            del side[max_rows:]
    elif operation == 1:
        if position < len(side):
            side[position] = [price, size]
        else:
            side.append([price, size])
    elif operation == 2:
        if position < len(side):
            side.pop(position)


def crossed(bids, asks) -> bool:
    """True when the best bid is at or above the best offer: a book that has
    gone wrong (a real CME book never stays crossed)."""
    b = [p for p, _ in book_levels(bids)]
    a = [p for p, _ in book_levels(asks)]
    return bool(b and a) and max(b) >= min(a)


def _summed(levels: list[list[float]]) -> list[list[float]]:
    """One row per price, sizes added: smart depth gives each exchange's
    size at a price as a row of its own."""
    out: dict[float, float] = {}
    for p, s in levels:
        out[p] = out.get(p, 0) + s
    return [[p, int(s) if s == int(s) else s] for p, s in out.items()]


def book_row(symbol: str, ts_ms: int, bids, asks) -> tuple:
    """A `book` row: bids highest first, asks lowest first, as JSON."""
    b = sorted(_summed(book_levels(bids)), key=lambda r: -r[0])
    a = sorted(_summed(book_levels(asks)), key=lambda r: r[0])
    return (symbol, ts_ms, json.dumps(b, separators=(",", ":")), json.dumps(a, separators=(",", ":")))


def trade_event(symbol: str, tick, bid, ask, rx_ms: int) -> dict | None:
    """A TickByTickAllLast -> the stream event classify.stock_row takes."""
    price, size = getattr(tick, "price", None), getattr(tick, "size", None)
    try:
        price, size = float(price), float(size)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(price) and price > 0 and math.isfinite(size) and size > 0):
        return None
    exch = str(getattr(tick, "exchange", "") or "")
    q = lambda v: float(v) if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else None
    ev = {"kind": "stock", "symbol": symbol, "ts_ms": int(rx_ms), "price": price, "size": int(round(size)),
          "bid": q(bid), "ask": q(ask), "exch": EXCHANGE_ALIASES.get(exch, exch) or None}
    # Its sale conditions, raw, as connectors/ibkr.py special_conditions.
    cond = getattr(tick, "specialConditions", None)
    if isinstance(cond, str) and cond:
        ev["cond"] = cond
    return ev


def contract_symbol(contract) -> str:
    """How this file names a contract IBKR mentions in an error: '/ES' for
    a future, 'NVDA' for a stock, '' when there is none."""
    sym = getattr(contract, "symbol", "") or ""
    if not sym:
        return ""
    return "/" + sym if getattr(contract, "secType", "") in ("FUT", "CONTFUT") else sym


BOOK_SCHEMA = """
CREATE TABLE IF NOT EXISTS book (
  symbol TEXT    NOT NULL,     -- '/ES'
  ts_ms  INTEGER NOT NULL,     -- when the snapshot was taken, epoch ms
  bids   TEXT    NOT NULL,     -- [[price, size], ...] highest first
  asks   TEXT    NOT NULL,     -- [[price, size], ...] lowest first
  PRIMARY KEY (symbol, ts_ms)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS book_sessions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  symbol     TEXT    NOT NULL,
  contract   TEXT    NOT NULL,   -- IBKR's local symbol, 'ESZ6'
  started_ms INTEGER NOT NULL,
  ended_ms   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS book_sessions_sym ON book_sessions (symbol, ended_ms);
"""


class BookStore:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.execute("PRAGMA busy_timeout = 5000")
        self.db.executescript(BOOK_SCHEMA)
        self._rows = []

    def add(self, row: tuple) -> None:
        self._rows.append(row)

    def flush(self) -> int:
        rows, self._rows = self._rows, []
        if rows:
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO book VALUES (?, ?, ?, ?)", rows)
        return len(rows)

    def start(self, symbol: str, contract: str) -> int:
        now = int(time.time() * 1000)
        with self.db:
            return self.db.execute("INSERT INTO book_sessions (symbol, contract, started_ms, ended_ms) "
                                   "VALUES (?, ?, ?, ?)", (symbol, contract, now, now)).lastrowid

    def touch(self, ids) -> None:
        now = int(time.time() * 1000)
        with self.db:
            self.db.executemany("UPDATE book_sessions SET ended_ms = ? WHERE id = ?", [(now, i) for i in ids])

    def prune(self, now_ms: int) -> None:
        cut = now_ms - BOOK_RETENTION_DAYS * 86_400_000
        with self.db:
            self.db.execute("DELETE FROM book WHERE ts_ms < ?", (cut,))
            self.db.execute("DELETE FROM book_sessions WHERE ended_ms < ?", (cut,))

    def close(self) -> None:
        self.flush()
        self.db.close()


# ---- the live part --------------------------------------------------------

class Live:
    def __init__(self, args):
        self.args = args
        self.data = Path(args.data_dir)
        self.data.mkdir(parents=True, exist_ok=True)
        self.books = BookStore(self.data / "book-ibkr.sqlite") if (args.book or args.stock_book) else None
        self.tape = Store(str(self.data / "tape-ibkr.sqlite")) if args.tape else None
        self.status_path = self.data / "ibkr-live-status.json"
        self.stopping = False
        self.ib = None
        self.reported = set()      # (symbol, code) logged once per connection
        self.refused = {}          # symbol -> monotonic time to ask again
        self.restart = None        # why the connection should start over
        self.cfg = SimpleNamespace(ingest_url=args.ingest_url, ingest_token=args.ingest_token or None,
                                   source=SOURCE)
        self._pushing = False

    # -- connection ----------------------------------------------------------

    async def run(self):
        pause = 5
        while not self.stopping:
            started = time.monotonic()
            try:
                await self.session()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 -- logged, then reconnect
                log.warning("IBKR connection ended: %s", e)
            if self.stopping:
                break
            pause = 5 if time.monotonic() - started > 600 else min(pause * 2, RECONNECT_MAX_S)
            log.info("reconnecting in %ss", pause)
            await asyncio.sleep(pause)

    def on_error(self, req_id, code, message, contract=None):
        sym = contract_symbol(contract)
        if code in GATEWAY_LINK:
            log.warning("IBKR %s: %s; starting the connection over", code, message[:200])
            self.restart = f"IB Gateway's link to IBKR changed ({code})"
            return
        if code in INFO:
            return
        key = (sym, code)
        if key in self.reported:
            return
        self.reported.add(key)
        if code in NOT_SUBSCRIBED:
            log.warning("%s: not subscribed (%s); asking again every %ss", sym or req_id, code, RESUBSCRIBE_S)
            if sym:
                self.refused[sym] = time.monotonic() + RESUBSCRIBE_S
        elif code in TOO_MANY:
            log.warning("%s: over IBKR's limit (%s): %s", sym or req_id, code, message[:200])
            if sym:
                self.refused[sym] = time.monotonic() + RESUBSCRIBE_S
        else:
            log.warning("IBKR %s %s: %s", code, sym or req_id, message[:200])

    async def session(self):
        # Whatever ends the session, the client ID is let go: a failure
        # while setting up left it held, and every retry got 326 (in use).
        try:
            await self._session()
        finally:
            if self.ib is not None and self.ib.isConnected():
                self.ib.disconnect()

    async def _session(self):
        from ib_async import IB, ContFuture, Future, Stock
        a = self.args
        ib = self.ib = IB()
        self.reported = set()
        self.restart = None
        ib.errorEvent += self.on_error
        await ib.connectAsync(a.host, a.port, clientId=a.client_id, readonly=True, timeout=20)
        ib.reqMarketDataType(1)
        log.info("connected to IB Gateway %s:%s as client %s", a.host, a.port, a.client_id)

        books, book_ids = {}, {}
        for sym in a.book:
            root = sym.lstrip("/")
            cds = await ib.reqContractDetailsAsync(ContFuture(root, FUTURE_EXCHANGE.get(root, "CME")))
            if not cds:
                log.warning("%s: no front month found", sym)
                continue
            c = cds[0].contract
            fut = Future(conId=c.conId, exchange=c.exchange or FUTURE_EXCHANGE.get(root, "CME"))
            await ib.qualifyContractsAsync(fut)
            books[sym] = {"contract": fut, "ticker": None, "last": None, "bids": [], "asks": [],
                          "smart": False}
            book_ids[sym] = self.books.start(sym, fut.localSymbol or root)
            log.info("%s: book from %s", sym, fut.localSymbol)
        for sym in a.stock_book:
            st = Stock(sym, "SMART", "USD")
            if not await ib.qualifyContractsAsync(st) or not st.conId:
                log.warning("%s: no such stock at IBKR", sym)
                continue
            books[sym] = {"contract": st, "ticker": None, "last": None, "bids": [], "asks": [],
                          "smart": True}
            book_ids[sym] = self.books.start(sym, sym)
            log.info("%s: book across exchanges (smart depth)", sym)

        stocks = {}
        for sym in a.tape:
            st = Stock(sym, "SMART", "USD")
            await ib.qualifyContractsAsync(st)
            stocks[sym] = {"contract": st, "quote": None, "tbt": None, "vol0": None, "shares": 0}
        tape_session = self.tape.start_session(time.strftime("%Y-%m-%d"), len(stocks), (), tuple(stocks)) \
            if stocks else None

        # Tickers -> what they are, for on_pending.
        book_of, stock_of = {}, {}

        def subscribe_book(sym):
            b = books[sym]
            b["bids"], b["asks"], b["crossed_at"] = [], [], None
            b["ticker"] = ib.reqMktDepth(b["contract"], numRows=BOOK_ROWS, isSmartDepth=b["smart"])
            book_of[id(b["ticker"])] = sym

        def subscribe_stock(sym):
            s = stocks[sym]
            s["quote"] = ib.reqMktData(s["contract"], "", False, False)
            s["tbt"] = ib.reqTickByTickData(s["contract"], "AllLast", 0, False)
            s["vol0"], s["shares"] = None, 0
            stock_of[id(s["quote"])] = sym
            stock_of[id(s["tbt"])] = sym

        counts = {"depth": 0, "rows": 0, "prints": 0}
        depth_seen = {}

        def on_pending(tickers):
            # Called once per packet from IB Gateway, before ib_async empties
            # the tickers' domTicks and tickByTicks at the next packet: a
            # poll would miss most of them (at 60+ depth updates a second, a
            # trade is gone within milliseconds).
            rx = int(time.time() * 1000)
            for t in tickers:
                sym = book_of.get(id(t))
                if sym is not None and t.domTicks:
                    b = books[sym]
                    for d in t.domTicks:
                        apply_depth(b["bids"] if d.side else b["asks"], d.operation, d.position,
                                    d.price, d.size, BOOK_ROWS)
                    counts["depth"] += len(t.domTicks)
                    depth_seen[sym] = True
                sym = stock_of.get(id(t))
                if sym is not None and t.tickByTicks:
                    s = stocks[sym]
                    q = s["quote"]
                    bid, ask = (q.bid, q.ask) if q is not None else (None, None)
                    for tick in t.tickByTicks:
                        if type(tick).__name__ != "TickByTickAllLast":
                            continue
                        ev = trade_event(sym, tick, bid, ask, rx)
                        if ev:
                            self.tape.add_stock(stock_row(ev, rx), is_replay=False)
                            s["shares"] += ev["size"]
                            counts["prints"] += 1

        ib.pendingTickersEvent += on_pending
        for sym in books:
            subscribe_book(sym)
        for sym in stocks:
            subscribe_stock(sym)

        cpu0, wall0 = time.process_time(), time.monotonic()
        last_book = last_flush = last_status = last_push = time.monotonic()
        last_prune = 0.0
        wall = time.time()
        slept = False
        try:
            while not self.stopping:
                if not ib.isConnected():
                    raise ConnectionError("IB Gateway disconnected")
                if self.restart:
                    raise ConnectionError(self.restart)
                await asyncio.sleep(TICK_S)
                # The computer slept: what's held is from before it, and the
                # book session must end where the recording stopped, not now.
                if time.time() - wall > SLEPT_S:
                    slept = True
                    raise ConnectionError(f"no time passed here for {time.time() - wall:.0f}s "
                                          "(the computer slept?)")
                wall = time.time()
                now = time.monotonic()
                rx = int(time.time() * 1000)

                if now - last_book >= self.args.book_ms / 1000:
                    last_book = now
                    for sym, b in books.items():
                        if not (b["bids"] or b["asks"]):
                            continue
                        if not b["smart"] and crossed(b["bids"], b["asks"]):
                            b["crossed_at"] = b["crossed_at"] or now
                            if now - b["crossed_at"] >= CROSSED_S:
                                log.warning("%s: book crossed for %.0fs; asking IBKR for it again",
                                            sym, now - b["crossed_at"])
                                ib.cancelMktDepth(b["contract"], isSmartDepth=b["smart"])
                                subscribe_book(sym)
                            continue      # a crossed book isn't written
                        b["crossed_at"] = None
                        row = book_row(sym, rx, b["bids"], b["asks"])
                        if row[2:] != b["last"]:
                            b["last"] = row[2:]
                            self.books.add(row)
                            counts["rows"] += 1

                if now - last_flush >= FLUSH_S:
                    last_flush = now
                    if self.books:
                        self.books.flush()
                        if book_ids:
                            self.books.touch(book_ids.values())
                    if self.tape and tape_session:
                        self.tape.flush()
                        self.tape.touch_session(tape_session)

                # Ask again for what IBKR refused (not subscribed, over a limit).
                for sym, when in list(self.refused.items()):
                    if now >= when:
                        del self.refused[sym]
                        self.reported = {k for k in self.reported if k[0] != sym}
                        if sym in books:
                            ib.cancelMktDepth(books[sym]["contract"], isSmartDepth=books[sym]["smart"])
                            subscribe_book(sym)
                        elif sym in stocks:
                            ib.cancelMktData(stocks[sym]["contract"])
                            ib.cancelTickByTickData(stocks[sym]["contract"], "AllLast")
                            subscribe_stock(sym)

                for s in stocks.values():
                    v = getattr(s["quote"], "volume", None)
                    if s["vol0"] is None and isinstance(v, (int, float)) and math.isfinite(v) and v > 0:
                        s["vol0"], s["shares"] = v, 0

                if self.tape and stocks and now - last_push >= PUSH_S and not self._pushing:
                    last_push = now
                    self._push_in_thread(list(stocks), rx)

                if self.books and time.time() - last_prune > 3600:
                    last_prune = time.time()
                    self.books.prune(rx)

                if now - last_status >= STATUS_S:
                    span = now - last_status
                    last_status = now
                    cpu = (time.process_time() - cpu0) / max(now - wall0, 1e-9)
                    self.write_status(span, cpu, counts, books, stocks, depth_seen)
                    counts.update(depth=0, rows=0, prints=0)
        finally:
            ib.pendingTickersEvent -= on_pending
            if self.books:
                self.books.flush()
                if book_ids and not slept:
                    self.books.touch(book_ids.values())
            if self.tape and tape_session:
                self.tape.flush(final=True)
                self.tape.end_session(tape_session, "disconnected" if not self.stopping else "stopped")
            if ib.isConnected():
                ib.disconnect()

    def _push_in_thread(self, symbols, now_ms):
        """pusher.push_stock for each stock, on its own sqlite connection in a
        worker thread (the upload is an HTTP call)."""
        import pusher
        self._pushing = True
        path = str(self.data / "tape-ibkr.sqlite")

        def work():
            db = sqlite3.connect(path, timeout=5)
            try:
                for sym in symbols:
                    try:
                        pusher.push_stock(db, self.cfg, sym, now_ms)
                    except Exception as e:  # noqa: BLE001 -- next minute retries
                        log.warning("upload %s failed (kept, retried next minute): %s", sym, e)
            finally:
                db.close()
                self._pushing = False
        threading.Thread(target=work, name="ibkr-live-push", daemon=True).start()

    def write_status(self, span, cpu, counts, books, stocks, depth_seen):
        st = {
            "at_ms": int(time.time() * 1000),
            "cpu_core_share": round(cpu, 4),
            "depth_updates_per_s": round(counts["depth"] / span, 1),
            "book_rows_per_s": round(counts["rows"] / span, 2),
            "prints_per_s": round(counts["prints"] / span, 1),
            "books": {s: {"levels": [len(b["bids"]), len(b["asks"])],
                          "best": [b["bids"][0][0] if b["bids"] else None, b["asks"][0][0] if b["asks"] else None],
                          "updating": bool(depth_seen.get(s))} for s, b in books.items()},
            "stocks": {},
            "refused": sorted(self.refused),
        }
        for sym, s in stocks.items():
            v = getattr(s["quote"], "volume", None)
            dv = (v - s["vol0"]) if (s["vol0"] is not None and isinstance(v, (int, float)) and math.isfinite(v)) else None
            st["stocks"][sym] = {"shares_since_start": s["shares"], "ibkr_volume_since_start": dv,
                                 "complete": round(s["shares"] / dv, 3) if dv else None}
        try:
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, indent=1))
            os.replace(tmp, self.status_path)
        except OSError as e:
            log.warning("status not written: %s", e)
        log.info("cpu %.1f%% of a core | depth %.0f/s, book rows %.1f/s | prints %.0f/s | %s%s",
                 cpu * 100, st["depth_updates_per_s"], st["book_rows_per_s"], st["prints_per_s"],
                 " ".join(f"{s}:{v['complete']}" for s, v in st["stocks"].items()) or "no stocks",
                 f" | refused {','.join(st['refused'])}" if st["refused"] else "")

    def close(self):
        if self.books:
            self.books.close()
        if self.tape:
            self.tape.close()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--book", type=parse_symbols, default=[], help="futures to record the order book of: /ES,/NQ")
    p.add_argument("--stock-book", type=parse_symbols, default=[],
                   help="stocks to record the order book of, across exchanges: SPY,QQQ")
    p.add_argument("--tape", type=parse_symbols, default=[], help="stocks to record every trade of: NVDA,SPY,QQQ")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4001)
    p.add_argument("--client-id", type=int, default=DEFAULT_CLIENT_ID)
    p.add_argument("--book-ms", type=int, default=1000, help="how often a changed book is written")
    p.add_argument("--data-dir", default=None, help="default: the dashboard's recorder data folder")
    p.add_argument("--ingest-url", default=os.environ.get("TAPE_INGEST_URL") or DEFAULT_INGEST)
    p.add_argument("--ingest-token", default=os.environ.get("TAPE_INGEST_TOKEN"))
    p.add_argument("--stop-on-stdin-close", action="store_true",
                   help="stop cleanly when stdin closes (how the dashboard runs it, server/book_job.py)")
    a = p.parse_args(argv)
    a.book = ["/" + s.lstrip("/") for s in a.book]
    a.tape = [s.lstrip("/") for s in a.tape]
    a.stock_book = [s.lstrip("/") for s in a.stock_book]
    if not a.book and not a.tape and not a.stock_book:
        p.error("nothing to record: give --book, --stock-book and/or --tape")
    if a.data_dir is None:
        from core.paths import PATHS
        a.data_dir = str(PATHS.tape)
    return a


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    live = Live(parse_args(argv))

    def stop(*_):
        live.stopping = True
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, stop)
        except (ValueError, OSError):
            pass
    if live.args.stop_on_stdin_close and sys.stdin is not None:
        def watch_stdin():
            try:
                while sys.stdin.read(4096):
                    pass
            except (OSError, ValueError):
                pass
            log.info("stopping: the dashboard asked")
            stop()
        threading.Thread(target=watch_stdin, name="stdin-watch", daemon=True).start()
    try:
        asyncio.run(live.run())
    finally:
        live.close()


if __name__ == "__main__":
    main()
