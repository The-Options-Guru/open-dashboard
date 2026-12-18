"""The Chain tab's open interest change: each expiration's figures as last
seen, and the ones before them, kept in the app's database
(server/store.py chain_oi) so the change survives a restart.

Open interest settles once a day and reaches a vendor at its own time: SPX
between 06:00 and 08:00 ET the next morning (06:32 on 2026-11-03), /ES the
same evening (22:12 ET on 2026-11-02, a preliminary figure) and then a
small revision the next morning (10:07 ET on 2026-11-03). So no clock time
says when a new settlement is in. Instead, a chain whose figures differ
from the ones kept is a new settlement (new_settlement()): the kept ones
become the earlier figures, and the change is each contract's figure less
its earlier one. Other differences are the same settlement still arriving
(a vendor filling it in over a few fetches) or revised (a future's evening
figures, the next morning) and update it in place.

Only what the app fetches is seen: an expiration's change shows once the
app has had its chain on both sides of a settlement. Three things fetch:
the Chain tab (its one expiration), the GEX tab and its background
readings' refreshes (gex_refresh.py: the nearest ten), and OIKeeper below,
which reads the nearest ten expirations of every symbol on the GEX
background list when the app starts and each hour after, until that day's
settlement has been seen. So a symbol on that list needs nothing looked at:
the app open some time each day is enough.

No dates are worked out, so a weekend or a holiday needs nothing special:
Friday's figures stay until Monday morning's differ from them.
"""

import json
import logging
import threading
import time
from datetime import datetime

from connectors import ConnectorError, NotConnected
from core.sessions import ET, is_future, session_date_of

log = logging.getLogger("open-dashboard")

# A stock's or an index's settlement comes once, in the morning, and may
# arrive over a few fetches: differences this soon after its first figures
# are the same one.
SETTLING_S = 4 * 3600
# The least share of an expiration's contracts a new settlement changes;
# fewer is a revision. SPX's changed 37% on 2026-11-03, /ES's 23% the
# evening before, and /ES's morning revisions 1 to 8 of 18,000.
SETTLEMENT_SHARE = 0.01


def new_settlement(symbol: str, start_ms: int, now_ms: int, changed: int, contracts: int) -> bool:
    """Whether `changed` of a settlement's `contracts`, seen at now_ms, are
    the next settlement rather than this one (first seen at start_ms)
    arriving or revised. They must touch SETTLEMENT_SHARE of its contracts,
    and come in a later session for a future (its evening figures come
    after the 17:00 ET close, in the next session, and are revised in that
    session's morning), SETTLING_S or more after it for anything else.
    By session, not by hours since: an app first opened on a future in the
    morning saw that evening's settlement only hours later (2026-11-03)."""
    if not changed or changed < SETTLEMENT_SHARE * contracts:
        return False
    if is_future(symbol):
        def session(ms):
            return session_date_of(datetime.fromtimestamp(ms / 1000, ET), True)
        return session(now_ms) > session(start_ms)
    return now_ms - start_ms >= SETTLING_S * 1000


# OIKeeper: how many of a symbol's nearest expirations it reads (GEX's
# MAX_EXPIRATIONS), how often until the day's settlement is seen, and how
# often its loop looks for a symbol due.
KEEP_EXPIRATIONS = 10
KEEP_EVERY_S = 3600
CHECK_S = 60


def _key(c: dict) -> str:
    return f"{c['right'][0].upper()}{c['strike']:g}"


def _figures(contracts: list[dict]) -> dict[str, int]:
    return {_key(c): int(c["open_interest"]) for c in contracts if c.get("open_interest") is not None}


def observe(store, source: str, symbol: str, root: str, expiration: str, contracts: list[dict],
            now_ms: int | None = None) -> dict | None:
    """Keep this chain's open interest (one root's contracts for one
    expiration) and return the earlier figures to set it against:
    {"prev": {key: oi}, "prevSeenMs", "curSeenMs"}, or None before the app
    has seen a settlement change for it."""
    now_ms = now_ms or int(time.time() * 1000)
    figures = _figures(contracts)
    if not any(figures.values()):
        figures = {}    # nothing, or all zero: a vendor with no open interest now, not a settlement
    pk = (source, symbol, root, expiration)
    with store.transaction() as db:
        row = db.execute("SELECT cur, cur_seen_ms, prev, prev_seen_ms FROM chain_oi "
                         "WHERE source = ? AND symbol = ? AND root = ? AND expiration = ?", pk).fetchone()
        if row is None:
            if figures:
                db.execute("INSERT INTO chain_oi VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
                           (*pk, json.dumps(figures), now_ms))
                today = datetime.fromtimestamp(now_ms / 1000, ET).date().isoformat()
                db.execute("DELETE FROM chain_oi WHERE expiration < ?", (today,))
            return None
        cur, cur_seen, prev, prev_seen = json.loads(row[0]), row[1], row[2], row[3]
        prev = json.loads(prev) if prev is not None else None
        changed = sum(1 for k, v in figures.items() if k in cur and cur[k] != v)
        if new_settlement(symbol, cur_seen, now_ms, changed, len(cur)):
            prev, prev_seen, cur, cur_seen = cur, cur_seen, figures, now_ms
            db.execute("UPDATE chain_oi SET cur = ?, cur_seen_ms = ?, prev = ?, prev_seen_ms = ? "
                       "WHERE source = ? AND symbol = ? AND root = ? AND expiration = ?",
                       (json.dumps(cur), cur_seen, json.dumps(prev), prev_seen, *pk))
        elif changed or figures.keys() - cur.keys():
            # The settlement still arriving, or strikes listed since: into the current figures.
            cur.update(figures)
            db.execute("UPDATE chain_oi SET cur = ? WHERE source = ? AND symbol = ? AND root = ? "
                       "AND expiration = ?", (json.dumps(cur), *pk))
    if prev is None:
        return None
    return {"prev": prev, "prevSeenMs": prev_seen, "curSeenMs": cur_seen}


def earlier_figures(store, symbol: str, root: str, expiration: str) -> dict | None:
    """What observe() would set a chain against, read without keeping
    anything: from whichever connection saw this expiration's newest
    settlement. For another computer showing this one's recordings
    (server/remote.py): its own chain, this copy's history."""
    with store.transaction() as db:
        row = db.execute("SELECT prev, prev_seen_ms, cur_seen_ms FROM chain_oi WHERE symbol = ? AND root = ? "
                         "AND expiration = ? AND prev IS NOT NULL ORDER BY cur_seen_ms DESC LIMIT 1",
                         (symbol, root, expiration)).fetchone()
    if row is None:
        return None
    return {"prev": json.loads(row[0]), "prevSeenMs": row[1], "curSeenMs": row[2]}


def change(contract: dict, earlier: dict | None) -> int | None:
    """One contract's open interest less its earlier figure; None when
    either is unknown (listed since, or no change seen yet)."""
    if earlier is None or contract.get("open_interest") is None:
        return None
    before = earlier["prev"].get(_key(contract))
    return None if before is None else int(contract["open_interest"]) - before


def _et_day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, ET).date().isoformat()


class OIKeeper:
    """Reads the open interest of the nearest KEEP_EXPIRATIONS of each symbol
    on the GEX background list (gex_watch.active(): the free copy's one, or
    premium's list), so their change is there without anyone opening them.
    Each symbol when the app starts, then every KEEP_EVERY_S, until a
    reading shows that day's settlement (figures that changed today); then
    not again that day. Ten chain calls a symbol an hour at most."""

    def __init__(self, watch, connections, store, clock=time.time):
        self.watch, self.connections, self.store, self.clock = watch, connections, store, clock
        self._last: dict[tuple[str, str], float] = {}     # (source, combo) -> last read, epoch s
        self._caught: dict[tuple[str, str], str] = {}     # (source, combo) -> ET day its settlement was seen
        self._errors: dict[tuple[str, str], str] = {}
        self._stop = threading.Event()
        self._thread = None

    def keep_once(self) -> int:
        """Read every symbol due. Returns expirations read."""
        now = self.clock()
        today = _et_day(int(now * 1000))
        read = 0
        for combo in self.watch.active():
            # Per symbol: a future's chains can come from another connection
            # (Connections.serving).
            source = self.connections.serving("option_chains", combo.symbol)
            if source is None:
                continue
            key = (source, str(combo))
            if self._caught.get(key) == today or now - self._last.get(key, float("-inf")) < KEEP_EVERY_S:
                continue
            self._last[key] = now
            try:
                n, caught = self._keep(source, combo, now)
                read += n
                if caught:
                    self._caught[key] = today
                self._errors.pop(key, None)
            except (ConnectorError, NotConnected) as e:
                if self._errors.get(key) != str(e):
                    log.warning("open interest for %s: %s", combo, e)
                self._errors[key] = str(e)
        return read

    def _keep(self, source: str, combo, now: float) -> tuple[int, bool]:
        chains = self.connections.get("option_chains", combo.symbol)
        if hasattr(chains, "root_expirations"):
            listed = chains.root_expirations(combo.symbol).get(combo.root) or []
        else:
            listed = chains.expirations(combo.symbol)
        day = session_date_of(datetime.fromtimestamp(now, ET), is_future(combo.symbol))
        today = _et_day(int(now * 1000))
        caught, n = False, 0
        # A slow source (Connector.max_expirations) reads fewer.
        keep = min(KEEP_EXPIRATIONS, getattr(chains, "max_expirations", None) or KEEP_EXPIRATIONS)
        for exp in sorted(d for d in listed if d >= min(day, today))[:keep]:
            contracts = [c for c in chains.chain(combo.symbol, exp) if c["root"] == combo.root]
            got = observe(self.store, source, combo.symbol, combo.root, exp, contracts, int(now * 1000))
            n += 1
            caught = caught or bool(got and _et_day(got["curSeenMs"]) == today)
        return n, caught

    def start(self) -> None:
        def run():
            while not self._stop.is_set():
                try:
                    self.keep_once()
                except Exception:   # never take the dashboard down over this
                    log.exception("open interest")
                self._stop.wait(CHECK_S)
        self._thread = threading.Thread(target=run, name="oi-keeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
