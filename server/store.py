"""Local SQLite storage: the latest snapshot per combo, the per-refresh GEX
and volume series the session-trend and volume-flow charts read, the
recorder's tape (server/tape.py), the insider filings already read
(InsiderKeep), so a restart doesn't read them from the SEC again, and the
company profiles read for the earnings calendar (server/company_profiles.py),
and the Chain tab's open interest change (server/chain_oi.py).

One file at data/open-dashboard.db. Series rows are kept RETENTION_DAYS.

**Every row carries its source**: the id of the connection that produced it
(settings.toml [[connections]] id, "tradier" by default). Two connections
recording the same thing store side by side and never overwrite or mix with
each other; a read names the source it wants. Deleting one source's data is
`DELETE ... WHERE source = ?` on each table.
"""

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from core.sessions import is_future, session_date_of

log = logging.getLogger("open-dashboard")

RETENTION_DAYS = 30
# One reading every 5 minutes (server/gex_refresh.py, READING_EVERY_S) for a
# whole 24h session bucket, with room to spare. Read newest-first so a cut
# drops the start of the bucket, never the close.
MAX_SESSION_ROWS = 400
# Insider filings kept, by how long ago they were filed: the whole market's
# for its longest window (5 business days) with room; one company's for the
# Insiders tab's longest (a year).
INSIDER_KEEP_DAYS = {"market": 14, "company": 400}
INSIDER_PRUNE_EVERY_S = 24 * 3600
# Company profiles not read again for this long are dropped: a company that
# has reported once a quarter is read again well before.
PROFILE_KEEP_DAYS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  source TEXT NOT NULL,
  key TEXT NOT NULL,              -- snapshot:SYMBOL:ROOT:EXPIRATION
  as_of TEXT NOT NULL,
  json TEXT NOT NULL,
  PRIMARY KEY (source, key)
);
CREATE TABLE IF NOT EXISTS gex_series (
  source TEXT NOT NULL,
  symbol TEXT, root TEXT, expiration TEXT,
  ts_ms INTEGER, session_date TEXT, ts TEXT,
  spot REAL, gamma_flip REAL, call_wall REAL, put_wall REAL, net_gex REAL, abs_gex REAL
);
CREATE INDEX IF NOT EXISTS gex_series_combo
  ON gex_series (source, symbol, root, expiration, session_date, ts_ms);
CREATE INDEX IF NOT EXISTS gex_series_ts ON gex_series (ts_ms);
CREATE TABLE IF NOT EXISTS volume_series (
  source TEXT NOT NULL,
  symbol TEXT, root TEXT, expiration TEXT,
  ts_ms INTEGER, session_date TEXT, ts TEXT,
  strikes TEXT
);
CREATE INDEX IF NOT EXISTS volume_series_combo
  ON volume_series (source, symbol, root, expiration, session_date, ts_ms);
CREATE INDEX IF NOT EXISTS volume_series_ts ON volume_series (ts_ms);

-- The recorder's tape, as it uploads it (server/tape.py). An absent minute is
-- "not recorded"; a minute with no strikes is "recorded, nothing traded".
CREATE TABLE IF NOT EXISTS flow_series (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, root TEXT NOT NULL, expiration TEXT NOT NULL,
  minute_ms INTEGER NOT NULL,
  strikes TEXT NOT NULL,          -- [[strike, callAsk..callNone, putAsk..putNone], ...]
  received_ms INTEGER NOT NULL,
  spot REAL,
  pkg_strikes TEXT,               -- NULL = not separated, '[]' = no spread legs
  partial INTEGER,                -- 1 = the recorder was connected for only part of it
  prem_strikes TEXT,              -- strikes in premium dollars, NULL = not sent (older recorder)
  pkg_prem_strikes TEXT,          -- pkg_strikes in premium dollars, NULL = not sent
  PRIMARY KEY (source, symbol, root, expiration, minute_ms)
);
CREATE INDEX IF NOT EXISTS flow_series_minute ON flow_series (minute_ms);
CREATE INDEX IF NOT EXISTS flow_series_combo ON flow_series (symbol, root, source);
CREATE TABLE IF NOT EXISTS flow_flags (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, root TEXT NOT NULL, expiration TEXT NOT NULL,
  ts_ms INTEGER NOT NULL, minute_ms INTEGER NOT NULL,
  option_right TEXT NOT NULL, strike REAL NOT NULL,
  contracts INTEGER NOT NULL, premium INTEGER NOT NULL, vwap REAL NOT NULL,
  bought INTEGER NOT NULL, sold INTEGER NOT NULL, unclassified INTEGER NOT NULL,
  exchanges INTEGER NOT NULL, fills INTEGER NOT NULL,
  spot REAL, pkg_legs INTEGER, pkg_premium INTEGER,
  received_ms INTEGER NOT NULL,
  PRIMARY KEY (source, symbol, root, expiration, ts_ms, option_right, strike)
);
CREATE INDEX IF NOT EXISTS flow_flags_minute ON flow_flags (minute_ms);
CREATE TABLE IF NOT EXISTS open_interest (
  source TEXT NOT NULL,
  trade_date TEXT NOT NULL, contract TEXT NOT NULL,
  oi INTEGER NOT NULL, taken_ms INTEGER NOT NULL, received_ms INTEGER NOT NULL,
  PRIMARY KEY (source, trade_date, contract)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stock_flow (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, minute_ms INTEGER NOT NULL,
  levels TEXT NOT NULL,           -- [[price, ask, nearAsk, mid, nearBid, bid, none], ...]
  prints INTEGER NOT NULL, last REAL, received_ms INTEGER NOT NULL,
  PRIMARY KEY (source, symbol, minute_ms)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS insider_filings (
  source TEXT NOT NULL,
  kind TEXT NOT NULL,             -- "company" (insider_trades) or "market" (market_filing_trades)
  accession TEXT NOT NULL, filed TEXT NOT NULL,
  trades TEXT NOT NULL,           -- the filing's trades, as the connector gave them
  PRIMARY KEY (source, kind, accession)
) WITHOUT ROWID;
-- The Chain tab's open interest change (server/chain_oi.py): one root's
-- figures for one expiration as last seen and the settlement before, as
-- {"C7600": oi, ...}, with when each was first seen.
CREATE TABLE IF NOT EXISTS chain_oi (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, root TEXT NOT NULL, expiration TEXT NOT NULL,
  cur TEXT NOT NULL, cur_seen_ms INTEGER NOT NULL,
  prev TEXT, prev_seen_ms INTEGER,
  PRIMARY KEY (source, symbol, root, expiration)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS company_profiles (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL,
  read_ms INTEGER NOT NULL,
  profile TEXT,                   -- CompanyProfiles.company_profile's dict as JSON; NULL: no company
  PRIMARY KEY (source, symbol)
) WITHOUT ROWID;
"""

# Which label rows stored before sources existed get: the snapshot tables were
# written by whatever served option_chains, the tape by the recorder's stream.
_LEGACY_KIND = {
    "snapshots": "chains", "gex_series": "chains", "volume_series": "chains",
    "flow_series": "tape", "flow_flags": "tape", "open_interest": "tape", "stock_flow": "tape",
}
UNKNOWN_SOURCE = "unknown"


def _needs_migration(db: sqlite3.Connection) -> bool:
    for table in _LEGACY_KIND:
        cols = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
        if cols and "source" not in cols:
            return True
    return False


def _migrate(db: sqlite3.Connection, legacy: dict) -> list[str]:
    """Add `source` to tables created before it existed, labelling the rows
    already there with `legacy[kind]` (UNKNOWN_SOURCE if None). A table is
    rebuilt rather than altered, because its primary key changes. Returns the
    tables migrated. All or nothing: sqlite3 leaves DDL outside a transaction
    unless one is begun explicitly, so it is."""
    migrated = []
    db.execute("BEGIN")
    try:
        for table, kind in _LEGACY_KIND.items():
            cols = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
            if not cols or "source" in cols:
                continue
            label = legacy.get(kind) or UNKNOWN_SOURCE
            db.execute(f"ALTER TABLE {table} RENAME TO {table}_old")
            for (idx,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
                    "AND sql IS NOT NULL", (f"{table}_old",)).fetchall():
                db.execute(f"DROP INDEX {idx}")
            create = SCHEMA[SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {table} ("):]
            db.execute(create[:create.index(";")])
            db.execute(f"INSERT INTO {table} (source, {', '.join(cols)}) "
                       f"SELECT ?, {', '.join(cols)} FROM {table}_old", (label,))
            db.execute(f"DROP TABLE {table}_old")
            migrated.append(table)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return migrated


# Columns added after their table shipped: (table, column, type). Appended,
# so they sit last, where SCHEMA lists them too.
_ADDED_COLUMNS = [("flow_series", "partial", "INTEGER"),
                  ("flow_series", "prem_strikes", "TEXT"), ("flow_series", "pkg_prem_strikes", "TEXT")]


def _add_columns(db: sqlite3.Connection) -> None:
    for table, column, kind in _ADDED_COLUMNS:
        if column not in [r[1] for r in db.execute(f"PRAGMA table_info({table})")]:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    db.commit()


def _finite(x):
    return x if isinstance(x, (int, float)) and x == x and abs(x) != float("inf") else None


class Store:
    def __init__(self, path: Path, legacy_sources: dict | None = None):
        """`legacy_sources` labels rows stored before sources existed:
        {"chains": id of the connection serving option_chains, "tape": id of
        the one serving trade_stream}. Only used once, on an old database."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            if _needs_migration(self._db):
                # One-way: an older Open Dashboard can't read the new tables,
                # so the database as it was is kept beside it.
                backup = sqlite3.connect(path.with_name(path.stem + ".before-sources" + path.suffix))
                self._db.backup(backup)
                backup.close()
            self.migrated = _migrate(self._db, legacy_sources or {})
            self._db.executescript(SCHEMA)
            _add_columns(self._db)
        except BaseException:
            self._db.close()
            raise
        self._lock = threading.Lock()
        self._insiders_pruned = 0.0
        self._profiles_pruned = 0.0

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def query(self, sql: str, args=()) -> list[tuple]:
        return self._q(sql, args)

    def ensure(self, schema: str) -> None:
        """Make a module's own tables (server/modules.py): `schema` is its
        CREATE TABLE IF NOT EXISTS and CREATE INDEX IF NOT EXISTS
        statements, run each time the app starts. Nothing else is run, so
        a module's schema can't change or drop what is already stored.
        Name the tables after the module, and give each a `source` column
        (above); read and write them with query() and transaction()."""
        lines = [line.split("--")[0] for line in schema.splitlines()]
        statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
        for s in statements:
            words = " ".join(s.split()).upper()
            if not words.startswith(("CREATE TABLE IF NOT EXISTS ", "CREATE INDEX IF NOT EXISTS ",
                                     "CREATE UNIQUE INDEX IF NOT EXISTS ")):
                raise ValueError(f"only CREATE TABLE/INDEX IF NOT EXISTS belongs in a schema, not: {s[:60]}")
        with self._lock, self._db:
            for s in statements:
                self._db.execute(s)

    @contextmanager
    def transaction(self):
        """The connection, locked, inside one transaction: all or nothing."""
        with self._lock, self._db:
            yield self._db

    # -- snapshots ----------------------------------------------------------

    def get_snapshot(self, source: str, key: str) -> str | None:
        rows = self._q("SELECT json FROM snapshots WHERE source = ? AND key = ?", (source, key))
        return rows[0][0] if rows else None

    def save_snapshot(self, source: str, key: str, snapshot: dict, now: datetime,
                      keep_snapshot: bool = True, reading: bool = True) -> str:
        """Store the snapshot and append its series rows. Returns the JSON text.
        With keep_snapshot False only the series rows are written: a
        background reading's one-expiration snapshot (server/gex_watch.py)
        mustn't replace the GEX tab's full one. With reading False only the
        snapshot is: the series keep one row every few minutes
        (server/gex_refresh.py, READING_EVERY_S) while the tab refreshes
        every minute."""
        text = json.dumps(snapshot, separators=(",", ":"))
        combo = (source, snapshot["underlying"], snapshot["optionRoot"], snapshot["expiration"])
        ts_ms = int(now.timestamp() * 1000)
        cutoff = int((now - timedelta(days=RETENTION_DAYS)).timestamp() * 1000)
        session = session_date_of(now, is_future(snapshot["underlying"]))
        common = (*combo, ts_ms, session, now.isoformat())
        strikes = [[s["strike"], s["callVolume"], s["putVolume"]] for s in snapshot["strikes"]]

        with self._lock, self._db:
            if keep_snapshot:
                self._db.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?, ?, ?)",
                                 (source, key, snapshot["asOf"], text))
            if reading:
                self._db.execute(
                    "INSERT INTO gex_series VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (*common, _finite(snapshot["spot"]), _finite(snapshot["gammaFlip"]),
                     _finite(snapshot["callWall"]), _finite(snapshot["putWall"]),
                     _finite(snapshot["totalGexComputed"]), _finite(snapshot["totalGexComputedAbs"])))
                self._db.execute("INSERT INTO volume_series VALUES (?,?,?,?,?,?,?,?)",
                                 (*common, json.dumps(strikes, separators=(",", ":"))))
                self._db.execute("DELETE FROM gex_series WHERE ts_ms < ?", (cutoff,))
                self._db.execute("DELETE FROM volume_series WHERE ts_ms < ?", (cutoff,))
        return text

    # -- series reads -------------------------------------------------------

    def gex_points(self, source, symbol, root, expiration, session_date: str) -> list[dict]:
        rows = self._q(
            """SELECT ts_ms, ts, spot, gamma_flip, call_wall, put_wall, net_gex, abs_gex
                 FROM gex_series
                WHERE source = ? AND symbol = ? AND root = ? AND expiration = ? AND session_date = ?
                ORDER BY ts_ms DESC LIMIT ?""",
            (source, symbol, root, expiration, session_date, MAX_SESSION_ROWS))
        keys = ("tsMs", "ts", "spot", "gammaFlip", "callWall", "putWall", "netGex", "absGex")
        return [dict(zip(keys, r)) for r in reversed(rows)]

    def last_reading_ms(self, source, symbol, root, expiration) -> int | None:
        """When the combo's latest series row was written, epoch ms."""
        rows = self._q("SELECT MAX(ts_ms) FROM gex_series "
                       "WHERE source = ? AND symbol = ? AND root = ? AND expiration = ?",
                       (source, symbol, root, expiration))
        return rows[0][0] if rows else None

    def gex_sessions(self, source, symbol, root) -> list[dict]:
        """Days with 0DTE readings (expiration == session date), newest first."""
        rows = self._q(
            """SELECT session_date, COUNT(*), MIN(ts_ms), MAX(ts_ms)
                 FROM gex_series
                WHERE source = ? AND symbol = ? AND root = ? AND expiration = session_date
                GROUP BY session_date ORDER BY session_date DESC LIMIT 60""",
            (source, symbol, root))
        return [{"session": s, "readings": n, "firstMs": a, "lastMs": b} for s, n, a, b in rows]

    def volume_readings(self, source, symbol, root, expiration, session_date: str) -> list[dict]:
        rows = self._q(
            """SELECT ts_ms, strikes FROM volume_series
                WHERE source = ? AND symbol = ? AND root = ? AND expiration = ? AND session_date = ?
                ORDER BY ts_ms DESC LIMIT ?""",
            (source, symbol, root, expiration, session_date, MAX_SESSION_ROWS))
        out = []
        for ts_ms, blob in reversed(rows):
            try:
                strikes = [{"strike": s, "callVolume": c, "putVolume": p}
                           for s, c, p in json.loads(blob)]
            except (ValueError, TypeError):
                strikes = []
            out.append({"tsMs": ts_ms, "strikes": strikes})
        return out

    # -- insider filings ----------------------------------------------------

    def insider_filing(self, source: str, kind: str, accession: str) -> list[dict] | None:
        rows = self._q("SELECT trades FROM insider_filings WHERE source = ? AND kind = ? AND accession = ?",
                       (source, kind, accession))
        if not rows:
            return None
        try:
            trades = json.loads(rows[0][0])
        except ValueError:
            return None
        return trades if isinstance(trades, list) else None

    def keep_insider_filing(self, source: str, kind: str, accession: str, filed: str,
                            trades: list[dict], now: datetime | None = None) -> None:
        """Keep one filing's trades; once a day, drop those filed longer ago
        than INSIDER_KEEP_DAYS."""
        now = now or datetime.now()
        text = json.dumps(trades, separators=(",", ":"))
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO insider_filings VALUES (?, ?, ?, ?, ?)",
                             (source, kind, accession, filed, text))
            if now.timestamp() - self._insiders_pruned > INSIDER_PRUNE_EVERY_S:
                self._insiders_pruned = now.timestamp()
                for k, days in INSIDER_KEEP_DAYS.items():
                    self._db.execute("DELETE FROM insider_filings WHERE kind = ? AND filed < ?",
                                     (k, (now - timedelta(days=days)).date().isoformat()))


    def insider_storage(self) -> dict:
        """The insider filings kept, by kind: {kind: {filings, bytes, days}}.
        `bytes` is the rows' data, close to what they take on disk."""
        rows = self._q("""SELECT kind, COUNT(*),
                                 COALESCE(SUM(LENGTH(source) + LENGTH(kind) + LENGTH(accession)
                                              + LENGTH(filed) + LENGTH(trades)), 0)
                            FROM insider_filings GROUP BY kind""")
        found = {kind: (n, size) for kind, n, size in rows}
        return {kind: {"filings": found.get(kind, (0, 0))[0], "bytes": found.get(kind, (0, 0))[1],
                       "days": days} for kind, days in INSIDER_KEEP_DAYS.items()}

    def clear_insider_filings(self) -> int:
        """Delete every insider filing kept, from every connection, and
        compact the file so the space goes back to the disk. Returns the
        filings deleted. They're read from the SEC again when next needed."""
        with self._lock:
            with self._db:
                deleted = self._db.execute("DELETE FROM insider_filings").rowcount
            try:
                self._db.execute("VACUUM")
                self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError as e:   # another reader: the space is reused instead
                log.warning("insider filings cleared, file not compacted: %s", e)
        return deleted


    # -- company profiles -----------------------------------------------------

    def company_profiles(self, source: str, symbols) -> dict[str, tuple[int, dict | None]]:
        """{symbol: (read_ms, profile or None)} for those of `symbols` kept."""
        symbols, out = list(symbols), {}
        for i in range(0, len(symbols), 500):
            part = symbols[i:i + 500]
            rows = self._q(f"SELECT symbol, read_ms, profile FROM company_profiles WHERE source = ? "
                           f"AND symbol IN ({','.join('?' * len(part))})", (source, *part))
            for symbol, read_ms, text in rows:
                try:
                    profile = json.loads(text) if text else None
                except ValueError:
                    continue
                out[symbol] = (read_ms, profile if isinstance(profile, dict) else None)
        return out

    def keep_company_profile(self, source: str, symbol: str, profile: dict | None,
                             now: datetime | None = None) -> None:
        """Keep one symbol's profile (None: the source has no company under
        it); once a day, drop those read longer ago than PROFILE_KEEP_DAYS."""
        now = now or datetime.now()
        text = None if profile is None else json.dumps(profile, separators=(",", ":"))
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO company_profiles VALUES (?, ?, ?, ?)",
                             (source, symbol, int(now.timestamp() * 1000), text))
            if now.timestamp() - self._profiles_pruned > INSIDER_PRUNE_EVERY_S:
                self._profiles_pruned = now.timestamp()
                cutoff = (now - timedelta(days=PROFILE_KEEP_DAYS)).timestamp() * 1000
                self._db.execute("DELETE FROM company_profiles WHERE read_ms < ?", (int(cutoff),))


class InsiderKeep:
    """Where an insider_trades connection keeps the filings it has read
    (InsiderTrades.keep), in the Store, labelled with the connection's id."""

    def __init__(self, store: Store, source: str):
        self.store, self.source = store, source

    def get(self, kind: str, accession: str) -> list[dict] | None:
        return self.store.insider_filing(self.source, kind, accession)

    def put(self, kind: str, accession: str, filed: str, trades: list[dict]) -> None:
        self.store.keep_insider_filing(self.source, kind, accession, filed, trades)
