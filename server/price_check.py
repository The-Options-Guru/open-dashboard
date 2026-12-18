"""The stock's price now, to check the prices insiders filed against
(core/insiders.py misfiled): now and then a filer types the order's total,
or a typo, in the per-share box, and a few-thousand-dollar warrant
exercise reads as a billion-dollar buy. One copy for the app, shared by the
Insiders and AI tabs.

The prices come from the quotes connection, whichever the user has. Each is
kept a while, and only a few are read each time one is asked for, at a pace
that leaves the connection's rate limit to the rest of the app: a long list
(the whole market's largest) is checked over a few asks, largest first.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from connectors import ConnectorError

log = logging.getLogger("open-dashboard")

KEEP_S = 30 * 60      # a price is good for this long: the check is 5 times either way
RETRY_S = 5 * 60      # after a quote failed
PER_ASK = 12          # quotes read for one ask, at most
PER_MINUTE = 30       # and over a minute
MAX_KEPT = 5000


def _price(q: dict) -> float | None:
    for k in ("last", "close", "prevclose"):
        v = q.get(k)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return None


class PriceCheck:
    """Prices now, by symbol, read from the quotes connection and kept."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.source = None
        self.kept: dict[str, tuple[float, float | None]] = {}   # symbol -> (good until, price)
        self.reads: list[float] = []    # when quotes were read, over the last minute

    def lookup(self, connections, symbols: list[str]) -> dict[str, float | None] | None:
        """{symbol: price, None when there's none} of `symbols` known, the
        rest read when there's room (in the order given) or left out until a
        later ask. None when no connection provides quotes."""
        source = connections.serving("quotes")
        if source is None:
            return None
        return self.prices(source, connections.get("quotes"), symbols)

    def prices(self, source: str, connector, symbols: list[str]) -> dict[str, float | None]:
        now = self.clock()
        with self.lock:
            if source != self.source:
                self.source, self.kept = source, {}
            known = {s: hit[1] for s in symbols if (hit := self.kept.get(s)) and hit[0] > now}
            self.reads = [t for t in self.reads if now - t < 60]
            room = max(0, min(PER_ASK, PER_MINUTE - len(self.reads)))
            todo = [s for s in dict.fromkeys(symbols) if s not in known][:room]
            self.reads += [now] * len(todo)
        if not todo:
            return known
        with ThreadPoolExecutor(min(4, len(todo))) as pool:
            got = list(pool.map(lambda s: _read(connector, s), todo))
        with self.lock:
            if len(self.kept) > MAX_KEPT:
                self.kept = {}
            for s, (ok, price) in zip(todo, got):
                self.kept[s] = (now + (KEEP_S if ok else RETRY_S), price)
                known[s] = price
        return known


def _read(connector, symbol: str) -> tuple[bool, float | None]:
    """(answered, price)."""
    try:
        return True, _price(connector.quote(symbol) or {})
    except (ConnectorError, ValueError, KeyError) as e:
        log.info("price check %s: %s", symbol, e)
        return False, None
