"""The order book recorder as a background job of the dashboard: while an
IBKR connection is set up, it runs recorder/ibkr_live.py --book as a child
process, so the Flow tab's order-book heatmap has a book to draw without a
separate window (user, 2026-11-25: "build it so that recorder starts also").

  - **Which books:** the futures on the recording list (/ES, /NQ...), else
    DEFAULT_BOOKS, at most MAX_FUTURE_BOOKS (or all but one of the books
    allowed, if more); then its stocks and ETFs (not indexes like SPX), else
    DEFAULT_STOCK_BOOKS, up to the books allowed in all: the connection's
    _depth_streams(), IBKR's 1 per 100 market data lines, at least
    MAX_BOOKS (3, an ordinary account; more with Quote Booster packs). The
    futures' front month, as ibkr_live.py picks it; a stock's book across
    every exchange the account has depth for (user, 2026-11-25: SPY too;
    free is IEX only, ArcaBook/TotalView add theirs).
  - **Which connection:** the first IBKR connection. ibkr_live.py connects to
    the same IB Gateway with its own client ID, the connection's + 5 (the
    dashboard and its recorders use + 0 to + 4).
  - **When:** around the clock. The book only moves while CME trades; in the
    daily break and the weekend IBKR sends nothing and nothing is written.
  - **Restarts:** a child that ends is started again with backoff (up to
    RETRY_MAX_S). A change of connections, recording list or license
    restarts it with the new setup.
  - **Stops** as the other recorders do: closing its stdin
    (ibkr_live.py --stop-on-stdin-close), which also happens if the
    dashboard dies, so it never outlives it.

Off with [recorder] in_app = false, and while a free copy can't record
(`allowed`, as for RecorderJob). Its output goes to the recorder log,
marked [book].
"""

from __future__ import annotations

import collections
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from core.sessions import ET

MAX_BOOKS = 3
MAX_FUTURE_BOOKS = 2
DEFAULT_BOOKS = ("/ES",)
DEFAULT_STOCK_BOOKS = ("SPY",)
# Cash indexes have no order book (connectors/ibkr.py INDICES).
INDEXES = {"SPX", "XSP", "VIX", "NDX", "RUT", "DJX", "OEX", "XEO", "SPXW", "NDXP"}
BOOK_CLIENT_OFFSET = 5
RETRY_MIN_S = 5.0
RETRY_MAX_S = 300.0
STOP_GRACE_S = 10.0
LOG_LINES = 200


def book_command(root: Path, frozen: bool | None = None) -> list[str]:
    """The start of the command that runs recorder/ibkr_live.py. Frozen,
    sys.executable is the app, which runs it when its first argument is
    `book` (packaging/launch.py)."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        return [sys.executable, "book"]
    return [sys.executable, "-u", str(root / "recorder" / "ibkr_live.py")]


def book_symbols(combos, max_books: int = MAX_BOOKS) -> tuple[list[str], list[str]]:
    """(futures, stocks) to record the book of, from the recording list in
    its order, each once, `max_books` in all (module docstring)."""
    futures, stocks = [], []
    for c in combos:
        sym = str(getattr(c, "symbol", c)).upper()
        if sym.startswith("/"):
            if sym not in futures:
                futures.append(sym)
        elif sym not in INDEXES and sym not in stocks:
            stocks.append(sym)
    futures = futures[:max(MAX_FUTURE_BOOKS, max_books - 1)] or list(DEFAULT_BOOKS)
    stocks = (stocks or list(DEFAULT_STOCK_BOOKS))[:max_books - len(futures)]
    return futures, stocks


def ibkr_gateway(connections) -> tuple[str, int, int, int] | None:
    """(host, port, client ID, books allowed) for the book recorder from the
    first IBKR connection, or None without one."""
    for entry in connections.describe()["connections"]:
        if entry["connector"] != "ibkr":
            continue
        try:
            conn = connections.by_id(entry["id"])
        except ValueError:
            continue
        gw = getattr(conn, "_book_gateway", None)
        if gw is not None:
            host, port, client_id = gw()
            depth = getattr(conn, "_depth_streams", None)
            return host, port, client_id + BOOK_CLIENT_OFFSET, depth() if depth else MAX_BOOKS
    return None


class BookJob:
    def __init__(self, root: Path, settings: dict, recording, connections, log_dir: Path,
                 allowed=None):
        self.root, self.recording, self.connections = root, recording, connections
        self.log_dir = log_dir
        self.allowed = allowed
        self.enabled = bool(settings.get("recorder", {}).get("in_app", True))
        self.lines = collections.deque(maxlen=LOG_LINES)
        self.state, self.detail = "off", ""
        self._wake = threading.Event()
        self._stopping = False
        self._restart = False
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        recording.on_change(self.restart)
        connections.on_change(lambda _c: self.restart("connections changed"))

    # -- what to run -----------------------------------------------------

    def plan(self) -> tuple[list[str] | None, str]:
        """(the command's arguments, "") or (None, why it isn't running)."""
        if not self.enabled:
            return None, "the recorders are off in settings.toml ([recorder] in_app = false)"
        if self.allowed is not None and not self.allowed():
            return None, "paused: this computer shows another computer's recordings (About tab)"
        gw = ibkr_gateway(self.connections)
        if gw is None:
            return None, "no IBKR connection: the order book comes from IBKR depth of book"
        host, port, client_id, max_books = gw
        futures, stocks = book_symbols(self.recording.recorded()[0], max_books)
        return ["--book", ",".join(s.lstrip("/") for s in futures),
                *(["--stock-book", ",".join(stocks)] if stocks else []),
                "--host", host, "--port", str(port), "--client-id", str(client_id),
                "--stop-on-stdin-close"], ""

    def status(self) -> dict:
        return {"state": self.state, "detail": self.detail, "running": self._proc is not None,
                "lines": list(self.lines)[-20:]}

    # -- control ---------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="book-recorder", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        self._stop_child(wait=True)
        if self._thread is not None:
            self._thread.join(STOP_GRACE_S + 2)

    def restart(self, why: str = "") -> None:
        if self._thread is None:
            return
        self._restart = True
        if why:
            self._say(f"{why}; restarting the order book recorder")
        self._wake.set()
        self._stop_child(wait=False)

    # -- the loop ----------------------------------------------------------

    def _run(self) -> None:
        retry = RETRY_MIN_S
        while not self._stopping:
            self._restart = False
            args, why = self.plan()
            if args is None:
                if (self.state, self.detail) != ("waiting", why):
                    self.state, self.detail = "waiting", why
                    self._say(f"order book recorder off: {why}")
                self._nap(60)
                continue
            self.state, self.detail = "recording", " ".join(args[:args.index("--host")])
            started = time.monotonic()
            code = self._run_child(args)
            if self._stopping:
                break
            if self._restart:
                retry = RETRY_MIN_S
                continue
            retry = RETRY_MIN_S if time.monotonic() - started > 600 else min(retry * 2, RETRY_MAX_S)
            self.state, self.detail = "retrying", f"exit {code}"
            self._say(f"the order book recorder stopped (exit {code}); starting it again in {retry:.0f}s")
            self._nap(retry)
        self.state = "off"

    def _run_child(self, args: list[str]) -> int:
        self._say("launching the order book recorder: " + " ".join(args[:args.index("--host")]))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [*book_command(self.root), *args], cwd=self.root / "recorder", stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, creationflags=flags,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        except OSError as e:
            self._say(f"couldn't start the order book recorder: {e}")
            return -1
        self._proc = proc
        if self._stopping or self._restart:
            self._stop_child(wait=False)
        with proc:
            for line in proc.stdout:
                self._write(f"[book] {line.rstrip()}")
            code = proc.wait()
        self._proc = None
        return code

    def _stop_child(self, wait: bool) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.stdin.close()   # ibkr_live.py stops cleanly on this
        except OSError:
            pass

        def end_if_still_running():
            try:
                proc.wait(STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                self._say("the order book recorder didn't stop in time; ending it")
                proc.kill()

        if wait:
            end_if_still_running()
        else:
            threading.Thread(target=end_if_still_running, daemon=True).start()

    def _nap(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    # -- output ------------------------------------------------------------

    def _write(self, line: str) -> None:
        self.lines.append(line)
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_dir / f"{datetime.now(ET):%Y-%m-%d}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def _say(self, msg: str) -> None:
        self._write(f"[book] [{datetime.now(ET):%H:%M:%S} ET] dashboard: {msg}")
