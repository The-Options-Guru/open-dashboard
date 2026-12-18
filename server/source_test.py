"""Testing the sources against each other: record from every source at once,
and look at what each one sent side by side (the Recorder tab).

Two switches, kept in data/source-test.json and off until turned on:

  tapeAll   time & sales from every connection with a trade stream, not just
            the one serving it: one more recorder per connection
            (server/recorder_job.py ExtraRecorders). Each tape is stored
            under its own connection id, and the Flow tab can show either.
  capture   every `intervalS` on weekdays, around the clock, each connection with
            option chains is asked for the quote and the nearest expiration's
            chain of every recorded symbol, at the same moment, and what it
            answered is kept in data/source-capture.db (CaptureStore) for
            CAPTURE_DAYS. Only strikes within WINDOW_PCT of the price are
            kept: the comparison is about the strikes that trade.

Every source is asked in its own thread, so one slow source doesn't hold
the others back or shift their timestamps; a source still busy from the last
round is skipped for this one (and that is recorded). Nothing captured here
leaves this machine.
"""

import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from connectors import ConnectorError
from core.sessions import ET, is_market_hours

log = logging.getLogger("open-dashboard")

DEFAULTS = {"tapeAll": False, "capture": False, "intervalS": 60}
INTERVALS = (30, 60, 120, 300)
WINDOW_PCT = 2.0           # strikes kept, either side of the price
CAPTURE_DAYS = 7
MAX_NAP_S = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS capture (
  ts_ms INTEGER NOT NULL,          -- the round's start: the same for every source
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, root TEXT NOT NULL, expiration TEXT NOT NULL,
  spot REAL,                       -- the round's reference price (the strikes' centre)
  quote TEXT,                      -- {"last", "close", "prevclose"} or NULL
  rows TEXT NOT NULL,              -- [[strike, "C"|"P", bid, ask, last, volume, oi, iv, gamma], ...]
  error TEXT,
  took_ms INTEGER NOT NULL,
  PRIMARY KEY (ts_ms, source, symbol, root)
);
CREATE INDEX IF NOT EXISTS capture_combo ON capture (symbol, root, ts_ms);
"""


class TestSettings:
    """The two switches and the capture interval, saved as the user sets them."""

    __test__ = False   # not a test case, whatever pytest makes of the name

    def __init__(self, path: Path):
        self.path = path
        self.values = dict(DEFAULTS)
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.values.update({k: saved[k] for k in DEFAULTS if k in saved})
        except (OSError, ValueError):
            pass
        self._listeners = []

    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    def update(self, changes: dict) -> dict:
        """Apply {tapeAll, capture, intervalS} (any of them). Raises ValueError."""
        new = dict(self.values)
        for k, v in changes.items():
            if k in ("tapeAll", "capture"):
                if not isinstance(v, bool):
                    raise ValueError(f"{k} must be true or false")
                new[k] = v
            elif k == "intervalS":
                if v not in INTERVALS:
                    raise ValueError(f"intervalS must be one of {', '.join(map(str, INTERVALS))}")
                new[k] = v
            else:
                raise ValueError(f"unknown setting {k!r}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        self.values = new
        for fn in self._listeners:
            fn()
        return dict(new)


class CaptureStore:
    """data/source-capture.db: one row per round, source and symbol."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def save(self, ts_ms: int, source: str, combo: dict, spot, quote, rows, error, took_ms) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO capture VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ts_ms, source, combo["symbol"], combo["root"], combo["expiration"], spot,
                 json.dumps(quote) if quote is not None else None, json.dumps(rows), error, took_ms))

    def prune(self, now_ms: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM capture WHERE ts_ms < ?", (now_ms - CAPTURE_DAYS * 86_400_000,))

    def query(self, sql: str, args=()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def close(self) -> None:
        with self._lock:
            self._db.close()


def _price(q: dict | None):
    if not q:
        return None
    return q.get("last") if q.get("last") is not None else (q.get("close") or q.get("prevclose"))


def chain_rows(contracts: list[dict], root: str, spot: float | None) -> list[list]:
    """One root's contracts as stored rows, within WINDOW_PCT of `spot`
    (all of them when there's no price to centre on)."""
    lo = spot * (1 - WINDOW_PCT / 100) if spot else float("-inf")
    hi = spot * (1 + WINDOW_PCT / 100) if spot else float("inf")
    return sorted(
        [c["strike"], "C" if c["right"] == "call" else "P", c["bid"], c["ask"], c["last"],
         c["volume"], c["open_interest"], c["vendor_iv"], c["vendor_gamma"]]
        for c in contracts if c["root"] == root and lo <= c["strike"] <= hi)


class CaptureJob:
    """Captures every source's quotes and chains on a timer (module docstring)."""

    def __init__(self, connections, recording, settings: TestSettings, store: CaptureStore, allowed=None):
        """`allowed`: False while this copy isn't premium (the Recorder tab
        is), and then nothing is captured; call wake() when it changes."""
        self.connections, self.recording, self.settings, self.store = connections, recording, settings, store
        self.allowed = allowed
        self._wake = threading.Event()
        self._stopping = False
        self._thread: threading.Thread | None = None
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="capture")
        self._busy: set[str] = set()
        self._lock = threading.Lock()
        self.state, self.detail = "off", ""
        self.last_ms: int | None = None
        self.sources: dict[str, dict] = {}    # id -> {ok, failed, skipped, tookMs, lastError}
        settings.on_change(self._wake.set)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="capture-job")
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._thread:
            self._thread.join(10)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def status(self) -> dict:
        with self._lock:
            return {"state": self.state, "detail": self.detail, "lastMs": self.last_ms,
                    "intervalS": self.settings.values["intervalS"],
                    "sources": {k: dict(v) for k, v in self.sources.items()}}

    def _set(self, state: str, detail: str = "") -> None:
        with self._lock:
            self.state, self.detail = state, detail

    def _run(self) -> None:
        last_prune = 0.0
        while not self._stopping:
            interval = self.settings.values["intervalS"]
            if not self.settings.values["capture"] or (self.allowed is not None and not self.allowed()):
                self._set("off", "")
                self._nap(MAX_NAP_S)
                continue
            now = datetime.now(ET)
            if not is_market_hours(now):
                self._set("waiting", "captures on weekdays, ET")
                self._nap(MAX_NAP_S)
                continue
            self._set("capturing", "")
            self.round(int(time.time() * 1000))
            if time.time() - last_prune > 3600:
                self.store.prune(int(time.time() * 1000))
                last_prune = time.time()
            # The next round on the interval's own beat (every minute at :00).
            self._nap(interval - time.time() % interval)

    def _nap(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stopping and time.monotonic() < end:
            if self._wake.wait(min(MAX_NAP_S, end - time.monotonic())):
                self._wake.clear()
                return

    def _note(self, source: str, **counts) -> None:
        with self._lock:
            s = self.sources.setdefault(source, {"ok": 0, "failed": 0, "skipped": 0,
                                                 "tookMs": None, "lastError": ""})
            for k, v in counts.items():
                if k in ("ok", "failed", "skipped"):
                    s[k] += v
                else:
                    s[k] = v

    def round(self, ts_ms: int) -> None:
        """One capture: every recorded symbol's nearest expiration, from every
        connection with option chains, all asked at once."""
        described = self.connections.describe()
        sources = [c["id"] for c in described["connections"] if "option_chains" in c["capabilities"]]
        with self._lock:
            self.last_ms = ts_ms
        combos = self._plan()
        for source in sources:
            with self._lock:
                if source in self._busy:
                    busy = True
                else:
                    busy = False
                    self._busy.add(source)
            if busy:
                self._note(source, skipped=1, lastError="still busy with the last round: skipped one")
                continue
            self._pool.submit(self._capture_source, ts_ms, source, combos)

    def _plan(self) -> list[dict]:
        """[{symbol, root, expiration, spot}]: each recorded symbol's nearest
        expiration, from the connection serving option_chains, and a price
        to centre the strikes on, the same for every source."""
        out = []
        try:
            chains = self.connections.get("option_chains")
        except Exception:  # noqa: BLE001 -- NotConnected: nothing to plan from
            return out
        quotes = self.connections.get("quotes") if self.connections.serving("quotes") else None
        today = datetime.now(ET).date().isoformat()
        for c in self.recording.combos:
            try:
                listed = sorted(e for e in chains.root_expirations(c.symbol).get(c.root, []) if e >= today)
            except ConnectorError as e:
                log.warning("capture: expirations for %s: %s", c, e)
                continue
            if not listed:
                continue
            spot = None
            if quotes is not None:
                try:
                    spot = _price(quotes.quote(c.symbol))
                except ConnectorError as e:
                    log.warning("capture: quote for %s: %s", c, e)
            out.append({"symbol": c.symbol, "root": c.root, "expiration": listed[0], "spot": spot})
        return out

    def _capture_source(self, ts_ms: int, source: str, combos: list[dict]) -> None:
        try:
            try:
                conn = self.connections.by_id(source)
            except ValueError:
                return   # removed since the round began
            for combo in combos:
                began = time.monotonic()
                quote, rows, error = None, [], None
                try:
                    if "quotes" in conn.capabilities():
                        try:
                            quote = conn.quote(combo["symbol"])
                        except ConnectorError as e:
                            error = f"quote: {e}"
                    spot = combo["spot"] or _price(quote)
                    rows = chain_rows(conn.chain(combo["symbol"], combo["expiration"]), combo["root"], spot)
                except ConnectorError as e:
                    error = f"{error}; chain: {e}" if error else f"chain: {e}"
                except Exception as e:  # noqa: BLE001 -- a connector's bug, not the job's
                    log.exception("capture %s %s", source, combo)
                    error = f"{type(e).__name__}: {e}"
                took = int((time.monotonic() - began) * 1000)
                self.store.save(ts_ms, source, combo, combo["spot"] or _price(quote), quote, rows,
                                error[:500] if error else None, took)
                if error:
                    self._note(source, failed=1, tookMs=took, lastError=f"{combo['symbol']}: {error}"[:300])
                else:
                    self._note(source, ok=1, tookMs=took)
        finally:
            with self._lock:
                self._busy.discard(source)


# -- reading it back, for the compare view ------------------------------------------

def capture_days(store: CaptureStore, symbol: str, root: str) -> list[str]:
    """ET dates with captures of this symbol and root, newest first."""
    rows = store.query("SELECT DISTINCT ts_ms / 3600000 FROM capture WHERE symbol = ? AND root = ?",
                       (symbol, root))
    return sorted({datetime.fromtimestamp(h * 3600, ET).date().isoformat() for (h,) in rows}, reverse=True)


def capture_rounds(store: CaptureStore, symbol: str, root: str, day: str) -> list[dict]:
    """[{tsMs, sources}] of one ET day, oldest first."""
    start = datetime.fromisoformat(day).replace(tzinfo=ET)
    lo, hi = int(start.timestamp() * 1000), int((start + timedelta(days=1)).timestamp() * 1000)
    rows = store.query("SELECT ts_ms, GROUP_CONCAT(source) FROM capture WHERE symbol = ? AND root = ? "
                       "AND ts_ms >= ? AND ts_ms < ? GROUP BY ts_ms ORDER BY ts_ms", (symbol, root, lo, hi))
    return [{"tsMs": ts, "sources": sorted(srcs.split(","))} for ts, srcs in rows]


def capture_round(store: CaptureStore, symbol: str, root: str, ts_ms: int) -> list[dict]:
    """Every source's capture of one round."""
    rows = store.query("SELECT source, expiration, spot, quote, rows, error, took_ms FROM capture "
                       "WHERE symbol = ? AND root = ? AND ts_ms = ? ORDER BY source", (symbol, root, ts_ms))
    out = []
    for source, expiration, spot, quote, chain, error, took in rows:
        out.append({"source": source, "expiration": expiration, "spot": spot,
                    "quote": json.loads(quote) if quote else None, "rows": json.loads(chain),
                    "error": error, "tookMs": took})
    return out


class SourceTest:
    """The testing switches and the jobs they drive, for the Recorder tab:
    `extra` (server/recorder_job.py ExtraRecorders) and `capture`."""

    def __init__(self, settings: TestSettings, store: CaptureStore, capture: CaptureJob, extra, connections):
        self.settings, self.store, self.capture, self.extra = settings, store, capture, extra
        self.connections = connections
        settings.on_change(self.sync)
        connections.on_change(lambda c: self.sync())

    def tape_sources(self) -> list[str]:
        """Connections with a trade stream other than the one serving it."""
        serving = self.connections.serving("trade_stream")
        return [c["id"] for c in self.connections.describe()["connections"]
                if "trade_stream" in c["capabilities"] and c["id"] != serving]

    def sync(self) -> None:
        self.extra.sync(self.tape_sources() if self.settings.values["tapeAll"] else [])

    def start(self) -> None:
        self.sync()
        self.capture.start()

    def stop(self) -> None:
        self.capture.stop()
        self.extra.stop()

    def status(self) -> dict:
        return {**self.settings.values, "intervals": list(INTERVALS),
                "tapeSources": self.tape_sources(),
                "chainSources": [c["id"] for c in self.connections.describe()["connections"]
                                 if "option_chains" in c["capabilities"]],
                "recorders": self.extra.status(), "captureJob": self.capture.status()}


def _tape_counts(store, symbol: str, root: str, expiration: str, before_ms: int) -> dict:
    """{source: (minute_ms, {(strike, "C"|"P"): [contracts that minute, contracts that day
    up to it]})} from each source's recorded tape (server/tape.py). The minute is
    the source's newest uploaded one before `before_ms`: a recorder uploads a
    little behind, and one that has stopped shows as an old minute, not as
    nothing traded."""
    from . import tape
    out = {}
    day_start = tape.expiration_day_start_ms(expiration, symbol.startswith("/"))
    for source in tape.sources(store, symbol, root):
        newest = store.query(
            "SELECT MAX(minute_ms) FROM flow_series WHERE source = ? AND symbol = ? AND root = ? "
            "AND expiration = ? AND minute_ms >= ? AND minute_ms < ?",
            (source, symbol, root, expiration, day_start, before_ms - 60_000 + 1))[0][0]
        if newest is None:
            continue
        minute_ms = newest
        rows = store.query(
            "SELECT minute_ms, strikes FROM flow_series WHERE source = ? AND symbol = ? AND root = ? "
            "AND expiration = ? AND minute_ms >= ? AND minute_ms <= ?",
            (source, symbol, root, expiration, day_start, minute_ms))
        if not rows:
            continue
        counts: dict = {}
        for ms, strikes in rows:
            for r in tape._rows(strikes):
                for right, part in (("C", r[1:7]), ("P", r[7:13])):
                    n = int(sum(part))
                    c = counts.setdefault((float(r[0]), right), [0, 0])
                    c[1] += n
                    if ms == minute_ms:
                        c[0] += n
        out[source] = (minute_ms, counts)
    return out


def compare_round(store: CaptureStore, tape_store, symbol: str, root: str, ts_ms: int,
                  risk_free_rate: float) -> dict:
    """One round, every source side by side by strike, with each tape
    source's contract counts for the minute before it and the day so far."""
    from core.gex import computed_ivs
    captures = capture_round(store, symbol, root, ts_ms)
    if not captures:
        return {"symbol": symbol, "root": root, "tsMs": ts_ms, "sources": [], "strikes": []}
    expiration = max({c["expiration"] for c in captures},
                     key=lambda e: sum(c["expiration"] == e for c in captures))
    when = datetime.fromtimestamp(ts_ms / 1000, ET)
    strikes: dict[float, dict] = {}
    sources = []
    for cap in captures:
        contracts = [{"strike": r[0], "right": "call" if r[1] == "C" else "put", "bid": r[2], "ask": r[3],
                      "last": r[4], "root": root} for r in cap["rows"]]
        computed = {}
        if any(r[7] is None for r in cap["rows"]):
            computed = computed_ivs(contracts, _price(cap["quote"]) or cap["spot"], cap["expiration"],
                                    risk_free_rate, when, symbol.startswith("/"))
        for r in cap["rows"]:
            right = "call" if r[1] == "C" else "put"
            iv, solved = r[7], False
            if iv is None and (r[0], right) in computed:
                iv, solved = computed[(r[0], right)], True
            row = strikes.setdefault(r[0], {"strike": r[0], "C": {}, "P": {}})
            row[r[1]][cap["source"]] = {"bid": r[2], "ask": r[3], "last": r[4], "volume": r[5],
                                        "oi": r[6], "iv": iv, "ivSolved": solved, "gamma": r[8]}
        q = cap["quote"] or {}
        sources.append({"source": cap["source"], "expiration": cap["expiration"], "last": q.get("last"),
                        "prevclose": q.get("prevclose"), "contracts": len(cap["rows"]),
                        "error": cap["error"], "tookMs": cap["tookMs"]})
    tape_counts = _tape_counts(tape_store, symbol, root, expiration, ts_ms)
    for source, (_, counts) in tape_counts.items():
        for (strike, right), (minute, day) in counts.items():
            if strike in strikes:
                strikes[strike][right].setdefault("_tape", {})[source] = {"minute": minute, "day": day}
    return {"symbol": symbol, "root": root, "expiration": expiration, "tsMs": ts_ms,
            "spot": next((c["spot"] for c in captures if c["spot"]), None),
            "sources": sources, "tapeSources": sorted(tape_counts),
            "tapeMinutes": {source: minute for source, (minute, _) in tape_counts.items()},
            "strikes": [strikes[k] for k in sorted(strikes)]}
