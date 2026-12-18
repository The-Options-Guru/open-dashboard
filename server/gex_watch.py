"""GEX readings kept in the background: the symbols the user chose (on the GEX
tab's switch, or the Recorder tab's list) are read every 5 minutes while
their market is open, whatever the GEX tab is showing. Each refresh stores a
reading (server/store.py, gex_series and volume_series), so a symbol's
session trend has no gaps when someone looks at another symbol meanwhile.

- Each symbol is read on its root's nearest expiration: today's (0DTE) when
  there is one, else the next listed, the one the session picker shows.
- Free copies keep one symbol, premium ones up to PREMIUM_LIMIT (the license
  decides, server/license.py): far inside any provider's rate limit, so a
  long list can't use up the calls the tabs need. A list saved
  while premium keeps its first symbol only, once the copy is free again;
  the rest wait, unrecorded.
- A reading fetches only that expiration's chain, one call a symbol every
  5 minutes, and stores only the trend's rows (server/gex_refresh.py,
  read()). While the GEX tab shows a symbol, its own refreshes take the
  readings, so a symbol on screen is never fetched twice.
- The loop checks every EVERY_S; a reading is taken only when one is due
  (gex_refresh.READING_EVERY_S).

The list is kept in data/gex-watch.json.
"""

import json
import logging
import re
import threading
import time
from pathlib import Path

from connectors import ConnectorError, NotConnected
from core.recording import Combo
from core.sessions import is_future, is_market_hours, now_et, session_date_of

from .gex_refresh import READING_EVERY_S, RefreshFailed

log = logging.getLogger("open-dashboard")

FREE_LIMIT = 1
# One chain call a symbol every 5 minutes: 50 symbols are 10 calls a minute,
# a twelfth of Schwab's 120, leaving the rest for the tabs.
PREMIUM_LIMIT = 50
EVERY_S = 60


_SYMBOL = re.compile(r"^/?[A-Z0-9.]{1,10}$")


def parse_watch(entries) -> list[Combo]:
    """["SPX:SPXW", "/ES:ESW"] -> combos. Futures (/ES) are allowed here, as on
    the GEX tab, unlike the recorder's list. Raises ValueError."""
    if not isinstance(entries, list):
        raise ValueError("expected a list of \"SYMBOL:ROOT\" strings")
    out = []
    for e in entries:
        if not isinstance(e, str):
            raise ValueError(f"{e!r} is not a \"SYMBOL:ROOT\" string")
        symbol, colon, root = e.strip().upper().partition(":")
        if not colon:
            root = symbol.lstrip("/")
        if not _SYMBOL.match(symbol) or not re.match(r"^[A-Z0-9.]{1,10}$", root):
            raise ValueError(f"{e!r} is not SYMBOL:ROOT")
        c = Combo(symbol, root)
        if c in out:
            raise ValueError(f"{c} is listed twice")
        out.append(c)
    return out


class GexWatch:
    def __init__(self, path: Path, refresher, connections, premium=lambda: True, clock=time.time):
        self.path = path
        self.refresher = refresher
        self.connections = connections
        self.premium = premium
        self.clock = clock
        self.combos: list[Combo] = []
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.combos = parse_watch(saved.get("combos") or [])
        except (OSError, ValueError):
            pass
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {}      # str(combo) -> {expiration, lastMs, error}
        self._expirations: dict[tuple[str, str], str] = {}   # (combo, session day) -> expiration
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    # -- the list -----------------------------------------------------------------

    def limit(self) -> int | None:
        """How many symbols this copy reads, None for all."""
        return PREMIUM_LIMIT if self.premium() else FREE_LIMIT

    def limit_message(self) -> str:
        if self.premium():
            return (f"GEX readings are kept for up to {PREMIUM_LIMIT} symbols, so they stay well "
                    "inside your data provider's rate limit")
        return (f"a free copy keeps GEX readings for one symbol; Premium keeps up to {PREMIUM_LIMIT}")

    def active(self) -> list[Combo]:
        """The symbols actually read: the list, cut to what this copy may keep."""
        return self.combos[:self.limit()]

    def save(self, combos: list[Combo]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"combos": [str(c) for c in combos]}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        with self._lock:
            self.combos = list(combos)
            self._state = {k: v for k, v in self._state.items() if k in {str(c) for c in combos}}
        self._wake.set()   # read a newly added symbol now, not in a minute

    def status(self) -> dict:
        active = set(self.active())
        with self._lock:
            state = dict(self._state)
        return {"limit": self.limit(), "premium": bool(self.premium()), "everyS": READING_EVERY_S,
                "combos": [{"symbol": c.symbol, "root": c.root, "active": c in active,
                            **state.get(str(c), {})} for c in self.combos]}

    # -- reading ------------------------------------------------------------------

    def _expiration(self, combo: Combo, futures: bool, now) -> str | None:
        """The root's nearest expiration on or after the session's day."""
        day = session_date_of(now, futures)
        cache_key = (str(combo), day)
        if cache_key in self._expirations:
            return self._expirations[cache_key]
        chains = self.connections.get("option_chains", combo.symbol)
        if hasattr(chains, "root_expirations"):
            listed = chains.root_expirations(combo.symbol).get(combo.root) or []
        else:
            listed = chains.expirations(combo.symbol)
        upcoming = sorted(d for d in listed if d >= day)
        exp = upcoming[0] if upcoming else None
        if exp:
            self._expirations = {k: v for k, v in self._expirations.items() if k[1] == day}
            self._expirations[cache_key] = exp
        return exp

    def _forget_expiration(self, combo: Combo, futures: bool, now) -> None:
        self._expirations.pop((str(combo), session_date_of(now, futures)), None)

    def _note(self, combo: Combo, **fields) -> None:
        with self._lock:
            before = self._state.get(str(combo), {})
            if fields.get("error") and fields["error"] != before.get("error"):
                log.warning("GEX readings for %s: %s", combo, fields["error"])
            self._state[str(combo)] = {**before, **fields}

    def read_once(self) -> int:
        """One reading of every active symbol whose market is open. Returns
        how many were stored."""
        done = 0
        for combo in self.active():
            now = now_et()
            futures = is_future(combo.symbol)
            if not is_market_hours(now, futures):
                continue
            try:
                exp = self._expiration(combo, futures, now)
                if not exp:
                    self._note(combo, error=f"no {combo.root} expiration listed")
                    continue
                last = self.refresher.read(combo.symbol, combo.root, exp)
                self._note(combo, expiration=exp, lastMs=last, error=None)
                done += 1
            except RefreshFailed as e:
                self._note(combo, error=str(e))
                # Look the expiration up again next time. A stock's session
                # day only rolls at the 09:30 open, but a provider can stop
                # listing the day's expiry in the evening (Tradier does):
                # the cached pick then failed all night ("no SPX expiration
                # on <yesterday>" on Mint, 19:00-09:30, 2026-11-17 to -20).
                # Listed afresh, the next one to come is read instead.
                self._forget_expiration(combo, futures, now)
            except NotConnected:
                self._note(combo, error="no connection provides option chains")
            except ConnectorError as e:
                self._note(combo, error=f"data provider unavailable: {e}")
        return done

    def start(self) -> None:
        def run():
            while not self._stop.is_set():
                began = self.clock()
                try:
                    self.read_once()
                except Exception:   # never take the dashboard down over a reading
                    log.exception("GEX readings")
                self._wake.wait(max(1.0, EVERY_S - (self.clock() - began)))
                self._wake.clear()
        self._thread = threading.Thread(target=run, name="gex-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
