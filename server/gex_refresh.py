"""Rebuilding a GEX snapshot from the option chains and storing it: shared by
the GEX tab's refresh route (modules/gex/api.py) and the background readings
(server/gex_watch.py), so the two never fetch the same chain twice at once.

- One refresh per combo at a time: a second caller gets the stored
  snapshot instead of waiting (it waits only when nothing is stored yet).
- A refresh within `min_age_s` of the last one returns the stored snapshot.
  Several open tabs each poll on their own timer; this collapses them.
- Failed refreshes are remembered for a while, so a combo that can't succeed
  (a root with no listing on that date, say) isn't fetched on every poll.
- The tab refreshes every minute, but a reading (the series rows the
  session trend and the Flow tab's volume chart are drawn from) is stored
  only every READING_EVERY_S: finer adds rows, not insight.
- A background reading (read()) fetches only its one expiration and stores
  only the series rows, leaving the GEX tab's full snapshot (all ten
  expirations, for the heatmap) as it is. While the GEX tab keeps a combo's
  snapshot fresh, its refreshes take the readings and read() fetches nothing.

Everything stored is labelled with the connection serving option_chains
(server/store.py).
"""

import json
import logging
import threading
import time
from datetime import datetime

from connectors import ConnectorError, NotConnected
from core.moves import next_weekly_expiration
from core.sessions import now_et
from core.snapshot import RefreshError, build_snapshot
from server import chain_oi, open_moves

log = logging.getLogger("open-dashboard")

REFRESH_THROTTLE_S = 15
# A full snapshot younger than this means the GEX tab is showing the combo
# and refreshing it each minute: its refreshes are the readings.
TAB_ACTIVE_S = 90
# A reading is stored at most this often (a little early is fine: refreshes
# come on a 15 s poll, so waiting for the full 300 would drift to 315).
READING_EVERY_S = 300
READING_EARLY_S = 15
NEGATIVE_TTL_STRUCTURAL_S = 300
NEGATIVE_TTL_TRANSIENT_S = 60


class RefreshFailed(Exception):
    """A refresh that didn't produce a snapshot. `status` is the HTTP status
    the route answers with; `payload` the rest of its answer."""

    def __init__(self, status: int, payload: dict):
        super().__init__(payload.get("reason") or payload.get("error") or "refresh failed")
        self.status, self.payload = status, payload


def age_s(snapshot_json: str) -> float:
    as_of = json.loads(snapshot_json)["asOf"]
    return time.time() - datetime.fromisoformat(as_of.replace("Z", "+00:00")).timestamp()


def snapshot_key(symbol: str, root: str, expiration: str) -> str:
    return f"snapshot:{symbol}:{root}:{expiration}"


class GexRefresher:
    def __init__(self, connections, store, risk_free_rate: float):
        self.connections, self.store, self.risk_free_rate = connections, store, risk_free_rate
        open_moves.ensure(store)
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._negative: dict[str, tuple[float, str]] = {}

    def source(self, symbol: str | None = None) -> str:
        """The connection `symbol`'s snapshots come from (a future's can be
        another than a stock's: Connections.serving). Raises NotConnected."""
        cid = self.connections.serving("option_chains", symbol)
        if cid is None:
            raise NotConnected("option_chains")
        return cid

    def _lock_for(self, lock_key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(lock_key, threading.Lock())

    def _build(self, src: str, lock_key: str, k: str, symbol: str, root: str, expiration: str,
               now, only_expiration: bool) -> dict:
        """build_snapshot, with failures remembered. Raises RefreshFailed."""
        bad = self._negative.get(lock_key)
        if bad and bad[0] > time.time():
            raise RefreshFailed(502, {"ok": False, "reason": bad[1], "key": k})
        try:
            return build_snapshot(self.connections.get("option_chains", symbol), self.connections.get("quotes", symbol),
                                  symbol, root, expiration, now, self.risk_free_rate,
                                  only_expiration=only_expiration,
                                  on_chain=lambda exp, chain: self._keep_oi(src, symbol, root, exp, chain))
        except RefreshError as e:
            # Logged here, once per failure; the polls the negative cache
            # answers in the meantime aren't.
            log.warning("refresh %s from %s: %s", k, src, e.reason)
            ttl = NEGATIVE_TTL_STRUCTURAL_S if e.structural else NEGATIVE_TTL_TRANSIENT_S
            self._negative[lock_key] = (time.time() + ttl, e.reason)
            raise RefreshFailed(502, {"ok": False, "reason": e.reason, "key": k}) from None
        except ConnectorError as e:
            log.warning("refresh %s from %s: %s", k, src, e)
            raise RefreshFailed(500, {"ok": False, "error": f"data provider unavailable: {e}",
                                      "symbol": symbol, "root": root, "expiration": expiration}) from None

    def _keep_oi(self, src: str, symbol: str, root: str, expiration: str, contracts: list[dict]) -> None:
        """Each chain fetched keeps its open interest for the Chain tab's
        change (server/chain_oi.py): GEX's nearest ten expirations at once."""
        try:
            chain_oi.observe(self.store, src, symbol, root, expiration, contracts)
        except Exception:  # noqa: BLE001 -- the snapshot is worth more than this
            log.exception("open interest for %s %s %s", symbol, root, expiration)

    def _keep_open_moves(self, src, symbol, root, snap, now, complete: bool) -> None:
        """The expected moves at the open, for the price chart (server/open_moves.py)."""
        try:
            open_moves.capture(self.store, src, symbol, root, snap.get("moves"), now, complete)
        except Exception:  # noqa: BLE001 -- the snapshot is worth more than this
            log.exception("expected moves at the open for %s %s", symbol, root)

    def _keep_week_close(self, src, symbol, root, now) -> None:
        """On the week's last day, in the minutes before the close, next
        week's expected move (server/open_moves.py): a reading fetches only
        today's expiration, so next week's is fetched here, one more chain
        each reading (three at most a week). While the GEX tab shows the
        symbol, its full refreshes take it instead (no reading is due)."""
        if not open_moves.in_close_window(now):
            return
        try:
            chains = self.connections.get("option_chains", symbol)
            if hasattr(chains, "root_expirations"):
                listed = chains.root_expirations(symbol).get(root) or []
            else:
                listed = chains.expirations(symbol)
            if not open_moves.week_close_day(listed, now):
                return
            nxt = next_weekly_expiration(sorted(listed), now)
            if not nxt:
                return
            k = snapshot_key(symbol, root, nxt)
            snap = self._build(src, f"{src}:{k}", k, symbol, root, nxt, now, only_expiration=True)
            open_moves.capture_week_close(self.store, src, symbol, root,
                                          (snap.get("moves") or {}).get("daily"), now)
        except Exception:  # noqa: BLE001 -- the reading is stored already
            log.exception("weekly expected move at the close for %s %s", symbol, root)

    def _reading_due(self, src: str, symbol: str, root: str, expiration: str) -> tuple[bool, int | None]:
        """(due, last): whether a reading is due, and when the last was taken."""
        last = self.store.last_reading_ms(src, symbol, root, expiration)
        due = not last or time.time() - last / 1000 >= READING_EVERY_S - READING_EARLY_S
        return due, last

    def read(self, symbol: str, root: str, expiration: str) -> int | None:
        """A background reading of the combo: when the latest one was taken
        (epoch ms), fetching only if neither the GEX tab nor an earlier call
        has a recent one. Raises RefreshFailed, or NotConnected."""
        src, k = self.source(symbol), snapshot_key(symbol, root, expiration)
        lock_key = f"{src}:{k}"
        with self._lock_for(lock_key):
            existing = self.store.get_snapshot(src, k)
            due, last = self._reading_due(src, symbol, root, expiration)
            if not due or (existing and 0 <= age_s(existing) < TAB_ACTIVE_S):
                return last
            now = now_et()
            snap = self._build(src, lock_key, k, symbol, root, expiration, now, only_expiration=True)
            self._keep_open_moves(src, symbol, root, snap, now, complete=False)
            self.store.save_snapshot(src, k, snap, now, keep_snapshot=False)
            self._keep_week_close(src, symbol, root, now)
            return int(now.timestamp() * 1000)

    def refresh(self, symbol: str, root: str, expiration: str,
                min_age_s: float = REFRESH_THROTTLE_S) -> str:
        """The combo's snapshot (the stored JSON text), rebuilt unless the
        stored one is younger than `min_age_s`. Raises RefreshFailed, or
        NotConnected when nothing serves option chains.

        While another refresh of the combo is running, the stored snapshot
        is the answer, however old: waiting for it held a worker and one of
        the page's six connections each, and with tastytrade rate-limiting
        a refresh took minutes while the tab asked again every 15 s, so the
        waits filled every connection and the whole page froze (Mint,
        2026-11-09). Only a combo with nothing stored yet waits."""
        src, k = self.source(symbol), snapshot_key(symbol, root, expiration)
        lock_key = f"{src}:{k}"
        lock = self._lock_for(lock_key)
        if not lock.acquire(blocking=False):
            existing = self.store.get_snapshot(src, k)
            if existing:
                return existing
            lock.acquire()
        try:
            existing = self.store.get_snapshot(src, k)
            if existing and 0 <= age_s(existing) < min_age_s:
                return existing
            due, _ = self._reading_due(src, symbol, root, expiration)
            now = now_et()
            snap = self._build(src, lock_key, k, symbol, root, expiration, now, only_expiration=False)
            self._keep_open_moves(src, symbol, root, snap, now, complete=True)
            return self.store.save_snapshot(src, k, snap, now, reading=due)
        finally:
            lock.release()
