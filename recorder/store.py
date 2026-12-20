"""Local SQLite store for raw prints (stdlib sqlite3; the upsert needs
SQLite >= 3.24, which every current Python ships).

Three decisions worth knowing before changing the schema:

 - The unique key is the whole print tuple, and `seen` counts how many times
   it arrived. ~20% of events repeat an earlier one exactly, and they are
   **real fills, not echoes**: measured 2026-09-23 over 150s, SUM(size * seen)
   matched Tradier's own chain-volume delta at 0.999x while SUM(size) was
   0.870x (docs/tape-notes.md 6.10). So every contract total must weight by `seen`.
   Kept as a count rather than separate rows so the evidence stays in the data.
 - Replayed events (the last-trade burst a subscribe can trigger) never bump
   `seen`. They are real prints with their original timestamps, so a replay
   of one we missed is worth keeping, but a replay of one we already have is
   not a second arrival and must not look like one.
 - The exchange is part of the unique key (since 2026-09-29, docs/tape-notes.md
   6.15 item 3). Before, identical fills on two exchanges folded into one
   row with seen = 2, so an order's exchange count was a lower bound.
   Contracts are unchanged either way -- the same arrivals are split over
   more rows instead of counted on one -- so every SUM(size * seen) still
   reconciles. A missing exchange is stored as '' rather than NULL, because
   SQLite treats NULLs in a unique key as distinct and repeats would never
   fold. Rows written before the change keep their folded counts.
"""

import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS prints (
  symbol     TEXT    NOT NULL,
  ts_ms      INTEGER NOT NULL,   -- exchange print time, epoch ms (UTC)
  price      REAL    NOT NULL,
  size       INTEGER NOT NULL,
  bid        REAL,
  ask        REAL,
  expiration TEXT    NOT NULL,
  right      TEXT    NOT NULL,   -- C | P
  strike     REAL    NOT NULL,
  exch       TEXT,
  side       TEXT    NOT NULL,   -- see classify.py
  seen       INTEGER NOT NULL DEFAULT 1,
  replay     INTEGER NOT NULL DEFAULT 0,  -- 1 = first arrived in a subscribe replay
  rx_ms      INTEGER NOT NULL    -- local receive time, for latency/gap checks
);
-- A unique index rather than a WITHOUT ROWID primary key, because bid/ask can
-- be NULL and a primary key can't hold one. The cost: SQLite treats NULLs as
-- distinct, so repeats with no quote aren't collapsed. None were seen in 6.10.
-- `exch` is in the key and never NULL (see the module docstring). The key
-- before it, prints_tuple, had no exch; dropping it and building this one
-- rewrites the index once, on the first start after the update.
DROP INDEX IF EXISTS prints_tuple;
CREATE UNIQUE INDEX IF NOT EXISTS prints_key ON prints (symbol, ts_ms, price, size, bid, ask, exch);
CREATE INDEX IF NOT EXISTS prints_exp_ts ON prints (expiration, ts_ms);

-- How far each (target, root, expiration) has been uploaded: minutes before
-- through_ms are on that server. Written by pusher.py. Keyed by the upload
-- URL, because progress against one server says nothing about another: the
-- first version keyed only (root, expiration), so after test uploads to a
-- local dev server, production silently skipped every minute already sent
-- there (2026-09-23). Its table, `pushed`, is dropped below.
CREATE TABLE IF NOT EXISTS uploads (
  target      TEXT    NOT NULL,
  root        TEXT    NOT NULL,
  expiration  TEXT    NOT NULL,
  through_ms  INTEGER NOT NULL,
  PRIMARY KEY (target, root, expiration)
);
DROP TABLE IF EXISTS pushed;

-- The upload format each target last got (pusher.UPLOAD_FORMAT). When it
-- rises, everything still in the backfill window is re-sent once, so the
-- server's older minutes gain what a newer format adds (premium, 2026-10-27).
CREATE TABLE IF NOT EXISTS upload_format (
  target  TEXT    PRIMARY KEY,
  version INTEGER NOT NULL
);

-- The underlying's price (SPX, SPY), one row per symbol per second that
-- traded: the median of that second's prints. Added 2026-09-26 so the flow
-- chart and large-orders list can say where spot was at the minute, and the
-- order, instead of at the nearest 5-minute GEX refresh. Median, not last,
-- because SPY's trade feed carries late-reported prints away from the market
-- and one of those must not become the second's spot. `ticks` is the count.
CREATE TABLE IF NOT EXISTS spot (
  symbol  TEXT    NOT NULL,
  sec_ms  INTEGER NOT NULL,   -- start of the second, epoch ms (UTC)
  price   REAL    NOT NULL,
  ticks   INTEGER NOT NULL,
  PRIMARY KEY (symbol, sec_ms)
) WITHOUT ROWID;

-- The underlyings' own share prints (SPY, QQQ), with the quote stamped on
-- each and the side it implies -- the stock's time & sales, as `prints` is
-- the options'. Added 2026-10-03, recorded locally only so far: what to
-- upload and chart waits on a measured day. Same key and `seen` rule as
-- `prints` (identical repeats are real fills; totals are SUM(size * seen)),
-- and the same replay rule. ~313k SPY prints in the 10-02 cash session by
-- the data provider's history, against ~707k for the SPXW chain (6.6).
CREATE TABLE IF NOT EXISTS stock_prints (
  symbol  TEXT    NOT NULL,
  ts_ms   INTEGER NOT NULL,   -- exchange print time, epoch ms (UTC)
  price   REAL    NOT NULL,
  size    INTEGER NOT NULL,   -- shares
  bid     REAL,
  ask     REAL,
  exch    TEXT    NOT NULL,   -- '' when missing, as in `prints`
  side    TEXT    NOT NULL,   -- see classify.py
  seen    INTEGER NOT NULL DEFAULT 1,
  replay  INTEGER NOT NULL DEFAULT 0,
  rx_ms   INTEGER NOT NULL,
  cond    TEXT                -- the print's sale conditions as its feed sent them, raw; see migrate()
);
CREATE UNIQUE INDEX IF NOT EXISTS stock_prints_key ON stock_prints (symbol, ts_ms, price, size, bid, ask, exch);
CREATE INDEX IF NOT EXISTS stock_prints_ts ON stock_prints (symbol, ts_ms);

-- One row per connection, so a gap in the tape can be told apart from a
-- quiet market after the fact. ended_ms is refreshed every second while the
-- connection lives (touch_session), so it is accurate even after a crash.
CREATE TABLE IF NOT EXISTS sessions (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  started_ms   INTEGER NOT NULL,
  ended_ms     INTEGER,
  expiration   TEXT    NOT NULL,
  symbols      INTEGER NOT NULL,
  end_reason   TEXT
);

-- Each contract's open interest as the chain reported it on `trade_date` (ET),
-- for every chain recorded (docs/tape-notes.md 8.1). The tape never says whether a
-- print opened or closed a position; open interest is the only thing that
-- does, and the OCC settles it once, overnight, so the chain's figure is
-- constant all day and gone the next. A 1DTE contract gets one settlement
-- before it expires: its OI on the 1DTE morning and again on its 0DTE
-- morning bracket a recorded day's tape, and the difference is contracts
-- opened minus closed that day. The day's latest figure wins: every chain
-- fetch offers one, and a contract whose figure changed is rewritten with
-- `taken_ms` the fetch that first showed it. A run that starts the evening
-- before (or a futures run, from 18:00) fetches before the vendor has the
-- overnight settlement, which arrives some time in the morning (SPX via
-- Tradier between 06:00 and 08:00 ET on 2026-11-02); the first fetch alone
-- would keep the day before's figure all day.
-- How much of each day's open_interest is on each server (pusher.py): a row
-- count and the latest taken_ms sent. A day is re-sent whole whenever it has
-- grown (a chain refresh listed new strikes) or a figure changed since,
-- which is idempotent on the server.
-- How far each stock's share flow (stock_prints) is on each server, as
-- `uploads` is for option flow. Per symbol: a share has no root or
-- expiration.
CREATE TABLE IF NOT EXISTS stock_uploads (
  target      TEXT    NOT NULL,
  symbol      TEXT    NOT NULL,
  through_ms  INTEGER NOT NULL,
  PRIMARY KEY (target, symbol)
);

CREATE TABLE IF NOT EXISTS oi_uploads (
  target      TEXT    NOT NULL,
  trade_date  TEXT    NOT NULL,
  rows        INTEGER NOT NULL,
  taken_through INTEGER,          -- latest taken_ms sent; NULL before 0.8.70
  PRIMARY KEY (target, trade_date)
);

CREATE TABLE IF NOT EXISTS open_interest (
  trade_date  TEXT    NOT NULL,   -- ET date, YYYY-MM-DD
  symbol      TEXT    NOT NULL,   -- OCC
  expiration  TEXT    NOT NULL,
  oi          INTEGER NOT NULL,
  taken_ms    INTEGER NOT NULL,
  PRIMARY KEY (trade_date, symbol)
) WITHOUT ROWID;

-- How many units of the underlying one option contract is, per underlying
-- (OptionChains.option_terms): 100 for a stock or index, 50 for /ES. Written
-- each time the recorder starts; the pusher prices orders with it, so a
-- re-send of an old day prices it as recorded. Absent means 100.
CREATE TABLE IF NOT EXISTS terms (
  symbol      TEXT    PRIMARY KEY,
  multiplier  REAL    NOT NULL
) WITHOUT ROWID;
"""

# Which roots a session was subscribed to, comma-separated ("SPXW,SPY"). Added
# 2026-09-23 with SPY. The pusher sends a connected-but-quiet minute as an
# empty row, meaning "nothing traded" -- so coverage has to be per root, or a
# day recorded before SPY was added would upload as a SPY session in which
# nothing traded. NULL on older rows means SPXW, the only root recorded then.
LEGACY_ROOT = "SPXW"


def migrate(db):
    """Schema plus additive columns. Idempotent; the recorder and the pusher's
    own connection both call it, since either may be first to open an old tape."""
    db.executescript(SCHEMA)
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
    if "roots" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN roots TEXT")
        db.commit()
    # Which stocks' share prints a session recorded (stock_prints), comma-
    # separated. Added 2026-10-03: sessions before it carried the stock for
    # spot but kept none of its prints, so NULL means "none" -- otherwise the
    # pusher would upload those days as connected minutes where nothing traded.
    if "stocks" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN stocks TEXT")
        db.commit()
    # A share print's sale conditions, raw as the feed sent them: tastytrade's
    # exchangeSaleConditions (UTP/CTA codes by position, "    " a regular
    # sale; "@O X" a piece of Nasdaq's opening cross), IBKR's tick-by-tick
    # specialConditions, Tradier's timesale `flag`. They say what a print is
    # (average price, prior reference price, sold out of sequence...), which
    # its price can only hint at: SPY 2026-12-18 carried 127k-share prints at
    # $716.43 with SPY at $726. Added 2026-12-19, recorded only so far; NULL
    # on older rows and when the feed sent none.
    if "cond" not in {r[1] for r in db.execute("PRAGMA table_info(stock_prints)")}:
        db.execute("ALTER TABLE stock_prints ADD COLUMN cond TEXT")
        db.commit()
    if "taken_through" not in {r[1] for r in db.execute("PRAGMA table_info(oi_uploads)")}:
        db.execute("ALTER TABLE oi_uploads ADD COLUMN taken_through INTEGER")
        db.commit()

_COLS = "symbol, ts_ms, price, size, bid, ask, expiration, right, strike, exch, side, seen, replay, rx_ms"
_VALS = "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?"
_LIVE = (f"INSERT INTO prints ({_COLS}) VALUES ({_VALS}) "
         "ON CONFLICT (symbol, ts_ms, price, size, bid, ask, exch) DO UPDATE SET seen = seen + 1")
_REPLAY = f"INSERT OR IGNORE INTO prints ({_COLS}) VALUES ({_VALS})"
_STOCK_COLS = "symbol, ts_ms, price, size, bid, ask, exch, side, seen, replay, rx_ms, cond"
_STOCK_VALS = "?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?"
_STOCK_LIVE = (f"INSERT INTO stock_prints ({_STOCK_COLS}) VALUES ({_STOCK_VALS}) "
               "ON CONFLICT (symbol, ts_ms, price, size, bid, ask, exch) DO UPDATE SET seen = seen + 1")
_STOCK_REPLAY = f"INSERT OR IGNORE INTO stock_prints ({_STOCK_COLS}) VALUES ({_STOCK_VALS})"
# A tick for a second already written (one that arrived more than
# SPOT_HOLD_MS late) is dropped rather than re-deciding the median.
_SPOT = "INSERT OR IGNORE INTO spot (symbol, sec_ms, price, ticks) VALUES (?, ?, ?, ?)"
# How long past a second's end its ticks are held before the median is
# written. Prints arrive ~50 ms after their timestamp (6.10), so this is ample.
SPOT_HOLD_MS = 2_000


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _now_ms():
    return int(time.time() * 1000)


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        # The pusher reads from its own connection in a worker thread; wait
        # for a lock rather than failing if the two ever collide.
        self.db.execute("PRAGMA busy_timeout = 5000")
        migrate(self.db)
        self._live = []
        self._replay = []
        self._stock_live = []
        self._stock_replay = []
        self._ticks = {}  # (symbol, sec_ms) -> [prices]

    def set_multiplier(self, symbol, multiplier):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO terms (symbol, multiplier) VALUES (?, ?)",
                            (symbol, float(multiplier)))

    def add(self, r, is_replay):
        """Queue a print; written on the next flush()."""
        args = (r["symbol"], r["ts_ms"], r["price"], r["size"], r["bid"], r["ask"],
                r["expiration"], r["right"], r["strike"], r["exch"] or "", r["side"],
                1 if is_replay else 0, r["rx_ms"])
        (self._replay if is_replay else self._live).append(args)

    def add_stock(self, r, is_replay):
        """Queue an underlying's share print (classify.stock_row)."""
        args = (r["symbol"], r["ts_ms"], r["price"], r["size"], r["bid"], r["ask"],
                r["exch"] or "", r["side"], 1 if is_replay else 0, r["rx_ms"], r.get("cond"))
        (self._stock_replay if is_replay else self._stock_live).append(args)

    def add_tick(self, t):
        """Queue an underlying price (classify.tick_row); its second's
        median is written once the second is complete."""
        key = (t["symbol"], t["ts_ms"] - t["ts_ms"] % 1000)
        self._ticks.setdefault(key, []).append(t["price"])

    def flush(self, final=False, now_ms=None):
        """Write everything queued in one transaction. Returns the option
        print count. Underlying seconds are written once SPOT_HOLD_MS past
        their end, or all of them when `final` (recording has stopped)."""
        live, replay = self._live, self._replay
        stock_live, stock_replay = self._stock_live, self._stock_replay
        cutoff = (now_ms or _now_ms()) - 1000 - SPOT_HOLD_MS
        ready = [k for k in self._ticks if final or k[1] <= cutoff]
        if not live and not replay and not stock_live and not stock_replay and not ready:
            return 0
        self._live, self._replay = [], []
        self._stock_live, self._stock_replay = [], []
        spot = []
        for sym, sec in ready:
            prices = self._ticks.pop((sym, sec))
            spot.append((sym, sec, _median(prices), len(prices)))
        # Replays first: a replay and a live copy of one print in the same
        # batch must count as one arrival, not two.
        with self.db:
            self.db.executemany(_REPLAY, replay)
            self.db.executemany(_LIVE, live)
            self.db.executemany(_STOCK_REPLAY, stock_replay)
            self.db.executemany(_STOCK_LIVE, stock_live)
            self.db.executemany(_SPOT, spot)
        return len(live) + len(replay)

    def start_session(self, expiration, symbol_count, roots, stocks=()):
        with self.db:
            cur = self.db.execute(
                "INSERT INTO sessions (started_ms, expiration, symbols, roots, stocks) VALUES (?, ?, ?, ?, ?)",
                (_now_ms(), expiration, symbol_count, ",".join(sorted(roots)), ",".join(sorted(stocks)) or None))
        return cur.lastrowid

    def touch_session(self, session_id):
        """Mark the connection alive now. Called every flush, so ended_ms is
        always "last known alive" -- after a crash it still says when the
        recording stopped, which is what the pusher uses to tell a quiet
        minute from an unrecorded one."""
        with self.db:
            self.db.execute("UPDATE sessions SET ended_ms = ? WHERE id = ?", (_now_ms(), session_id))

    def end_session(self, session_id, reason):
        with self.db:
            self.db.execute("UPDATE sessions SET ended_ms = ?, end_reason = ? WHERE id = ?",
                            (_now_ms(), reason, session_id))

    def add_open_interest(self, trade_date, options, now_ms=None):
        """Record each option dict's `open_interest` for `trade_date`: a
        contract new that day, or one whose figure changed since (the
        overnight settlement reaching the vendor), with `now_ms` as when.
        Returns rows written or changed."""
        taken = now_ms or _now_ms()
        rows = [(trade_date, o["symbol"], o["expiration"], int(o["open_interest"]), taken)
                for o in options
                if o.get("symbol") and o.get("expiration") and o.get("open_interest") is not None]
        with self.db:
            before = self.db.total_changes
            self.db.executemany(
                "INSERT INTO open_interest (trade_date, symbol, expiration, oi, taken_ms) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (trade_date, symbol) DO UPDATE "
                "SET oi = excluded.oi, taken_ms = excluded.taken_ms WHERE oi != excluded.oi", rows)
            return self.db.total_changes - before

    def close(self):
        self.db.close()


def multiplier(db, symbol):
    """One contract's units of `symbol` (the `terms` table), 100 when not recorded."""
    row = db.execute("SELECT multiplier FROM terms WHERE symbol = ?", (symbol,)).fetchone()
    return row[0] if row else 100.0
