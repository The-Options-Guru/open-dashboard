"""Company profiles (name, industry, market cap) for the News tab's earnings
calendar, read in the background and kept.

A source gives one symbol a call (connectors/base.py CompanyProfiles), and a
week's calendar is 400 to 500 companies: at Finnhub's free key, about ten
minutes. So the calendar asks for what it lists, soonest first, and this
reads them one at a time at the source's pace (profiles_per_minute),
keeping each in the app's database (server/store.py), where the calendar
reads them from. Once asked, it keeps going until the list is done, whether
or not anyone is still looking; asking again replaces the list.

A profile is read again after REFRESH_DAYS: market value moves with the
price, but a week old still tells a large company from a small one.
"""

import logging
import threading
import time

from connectors import ConnectorError

log = logging.getLogger("open-dashboard")

REFRESH_DAYS = 7
RETRY_S = 60           # after a failure, before the next call
TRIES = 2              # failures on one symbol before it's left for SKIP_S
SKIP_S = 3600
REFUSED = "the source failed or refused (the reason is in the log); trying again in a minute"


class ProfileLoader:
    """Reads the company profiles asked for, one at a time, into the store."""

    def __init__(self, store, sleep=time.sleep):
        self.store, self.sleep = store, sleep
        self.lock = threading.Lock()
        self.source = None
        self.connector = None
        self.queue: list[str] = []          # symbols to read, in order
        self.tries: dict[str, int] = {}     # failures, by symbol
        self.skipped: dict[str, float] = {}  # symbol -> until when it isn't asked for
        self.error = ""
        self.thread: threading.Thread | None = None

    def ask(self, source: str, connector, symbols: list[str]) -> tuple[dict, dict]:
        """({symbol: profile or None} of those of `symbols` kept, those not
        read yet left out; {"left", "error"}), and has whatever is missing
        or older than REFRESH_DAYS read, in the order given."""
        symbols = list(dict.fromkeys(symbols))
        kept = self.store.company_profiles(source, symbols)
        now = time.time()
        stale_ms = (now - REFRESH_DAYS * 86400) * 1000
        with self.lock:
            if source != self.source or connector is not self.connector:
                self.source, self.connector = source, connector
                self.tries, self.skipped, self.error = {}, {}, ""
            self.queue = [s for s in symbols if (s not in kept or kept[s][0] < stale_ms)
                          and self.skipped.get(s, 0) < now]
            if self.queue and self.thread is None:
                self.thread = threading.Thread(target=self._run, name="company-profiles", daemon=True)
                self.thread.start()
            state = {"left": len(self.queue), "error": self.error}
        return {s: profile for s, (_, profile) in kept.items()}, state

    def _run(self):
        while self._step():
            pass

    def _step(self) -> bool:
        """Read the next symbol. False when the list is done."""
        with self.lock:
            if not self.queue:
                self.thread = None
                return False
            symbol, source, connector = self.queue[0], self.source, self.connector
        pace = 60 / max(1, getattr(connector, "profiles_per_minute", 30))
        try:
            profile = connector.company_profile(symbol)
        except ConnectorError as e:
            log.warning("company profile %s: %s", symbol, e)
            with self.lock:
                self.error = REFUSED
                self.tries[symbol] = self.tries.get(symbol, 0) + 1
                if self.tries[symbol] >= TRIES:
                    self.tries.pop(symbol)
                    self.skipped[symbol] = time.time() + SKIP_S
                    if symbol in self.queue:
                        self.queue.remove(symbol)
            self.sleep(RETRY_S)
            return True
        with self.lock:
            current = source == self.source and connector is self.connector
        if current:
            self.store.keep_company_profile(source, symbol, profile)
        with self.lock:
            if current:
                self.error = ""
                self.tries.pop(symbol, None)
                if symbol in self.queue:
                    self.queue.remove(symbol)
        self.sleep(pace)
        return True
