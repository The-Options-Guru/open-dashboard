"""The recorder as a background job of the dashboard: start the dashboard and
it records during market hours on its own, with no separate window.

Every weekday from the Recorder tab's hours, else [recorder] start to until
(ET, default 09:20-16:05; an until before start starts the evening before),
it runs recorder/record.py as a child process and restarts it if it dies, with
backoff, because a missed session can never be recorded later. A clean exit
means "done for today" (the recorder stops itself at `until`, and exits at
once on a holiday with nothing listed). The same rules recorder/scheduler.py
follows, which is still there for recording on another machine.

A child process rather than a thread: the recorder keeps its own event loop,
stream connection and local tape file, and a crash in it can't take the
dashboard down. Its stdin is a pipe; closing it is how the job asks it to
stop, and the pipe also closes if the dashboard dies, so it never outlives
the dashboard and always stops cleanly (record.py --stop-on-stdin-close).

The recorder uploads to this dashboard over HTTP as before (pusher.py), and
refuses to run twice on one connection (exit 3), so a scheduler.py left
running on the same machine can't double the tape: the job reports it and
retries each minute.

Its output goes to recorder/logs/YYYY-MM-DD.log, as with scheduler.py, and
the last lines are kept for the Recorder tab.

[recorder] in_app = false turns the job off (the recorder runs elsewhere).
While the Recorder tab is premium, a free copy's job waits and records
nothing until premium is unlocked (`allowed`, server/app.py).

For testing, ExtraRecorders runs one more job per other connection with a
trade stream (the Recorder tab's "every source"), so their tapes can be
compared. Each records under its own connection id, so nothing mixes.

Futures on the list ("/ES:ESW") are recorded by a second job, futures=True,
beside the main one: its window is the futures session (18:00 ET the evening
before to 17:00 ET, core/recording.py futures_window), it runs record.py
--futures with only the futures on the list, and the main job runs only the
rest. Its connection is one whose stream carries futures
(TradeStream.streams_futures), which the dashboard picks (server/app.py).

When the stocks' own prints come from another connection than their options
(the Connections tab's Recorder (stock trades), connectors/base.py
STOCK_STREAM), a third job, stock_trades_only=True, records just those on its
connection (record.py --stock-trades-only) beside the main one, which then
records the options. Otherwise it stays off and the main job records both.
"""

import collections
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from core.recording import (ET, FUTURES_START, FUTURES_UNTIL, Combo, futures_window, is_overnight,
                            next_window, read_saved, recorded_combos, schedule, write_hours, write_saved)


RETRY_MIN_S = 5
RETRY_MAX_S = 60
BLOCKED_RETRY_S = 60
# The longest single wait: keeps the job honest across DST, clock
# corrections and the machine waking from sleep.
MAX_NAP_S = 30
# How long a stopping recorder gets to flush and make its last upload.
STOP_GRACE_S = 20
LOG_LINES = 300
EXTRA_LOG_LINES = 40      # of each extra job, for the Recorder tab
NO_SOURCE = "no connection provides trade_stream, so there is nothing to record from"
SAME_AS_OPTIONS = ("the stocks' trades record with their options: Recorder (stock trades) is the same "
                   "connection as Recorder (options)")
LOCKED = "the Recorder is premium: it records once premium is unlocked"
# Symbols a free copy records: the first on its list. Premium has no cap of
# its own; the vendor's stream has one (TradeStream.stream_fits).
FREE_LIMIT = 1
NOTHING_CHOSEN = "nothing to record yet: add the symbols to record below"
ONLY_FUTURES = "only futures on the list: they record on the futures schedule"
NO_FUTURES_SOURCE = ("no connection streams futures (tastytrade does): add one on the Connections "
                     "page to record them")
EXIT_ALREADY_RECORDING = 3   # record.py
EXIT_NO_FUTURES = 4          # record.py: its connection's stream has no futures


def recorder_command(root: Path, frozen: bool | None = None) -> list[str]:
    """The start of the command that runs recorder/record.py. Frozen, there
    is no Python to run it with: sys.executable is the app, which runs the
    recorder when its first argument is `record` (packaging/launch.py)."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        return [sys.executable, "record"]
    return [sys.executable, "-u", str(root / "recorder" / "record.py")]


def _now() -> datetime:
    return datetime.now(ET)


def hours_text(st: dict) -> str:
    """"weekdays 09:20-16:05 ET", or an overnight window's."""
    if st.get("overnight"):
        return f"{st['start']} ET the evening before to {st['until']} ET, weekdays"
    return f"weekdays {st['start']}-{st['until']} ET"


def _ms(dt: datetime | None) -> int | None:
    return int(dt.timestamp() * 1000) if dt else None


class Recording:
    """What is recorded, and when: the symbol lists, from data/recording.json
    when the app has saved one, and the hours, from data/recording-hours.json,
    else settings.toml (core/recording.py). Shared by the jobs, the Flow tab
    (which symbols have tape) and the Recorder tab (which edits them)."""

    def __init__(self, settings: dict, saved_path: Path, limit=lambda: None, hours_path: Path | None = None):
        """`limit()`: how many symbols this copy records, None for all.
        `hours_path`: the saved hours, by default beside `saved_path`.
        Raises ValueError on a bad list or settings.toml time."""
        self._settings = settings
        self.saved_path = saved_path
        self.hours_path = hours_path or saved_path.with_name("recording-hours.json")
        self.limit = limit
        self.combos, self.all_combos = recorded_combos(settings, saved_path)
        self.hours = schedule(settings, self.hours_path)
        self._listeners = []

    def recorded(self) -> tuple[list[Combo], list[Combo]]:
        """(combos, all_combos) actually recorded: the list cut to limit()
        symbols, the rest kept but waiting, and "all expirations" for those
        kept only. Uncut when there is no limit."""
        n = self.limit()
        if n is None:
            return list(self.combos), list(self.all_combos)
        kept = self.combos[:n]
        return kept, [c for c in self.all_combos if c in kept]

    @property
    def from_app(self) -> bool:
        """True when the lists come from the app's saved file."""
        try:
            return read_saved(self.saved_path) is not None
        except ValueError:
            return True

    @property
    def in_settings(self) -> bool:
        """True when settings.toml lists symbols of its own ([recorder]
        combos): the developer's setup. A member has none to go back to."""
        rec = self._settings.get("recorder", {})
        return any(k in rec for k in ("combos", "all_combos", "next_combos"))

    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    def off_change(self, fn) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def save(self, combos: list[Combo], all_combos: list[Combo]) -> None:
        write_saved(self.saved_path, combos, all_combos)
        self.combos, self.all_combos = list(combos), list(all_combos)
        self._changed("symbols changed")

    def forget(self) -> None:
        """Drop the app's list and go back to settings.toml's."""
        self.saved_path.unlink(missing_ok=True)
        self.combos, self.all_combos = recorded_combos(self._settings, None)
        self._changed("symbols changed")

    def set_hours(self, start: str, until: str) -> None:
        """Record from `start` to `until` ("HH:MM" ET) from now on. Raises
        ValueError."""
        write_hours(self.hours_path, start, until)
        self.hours = schedule(self._settings, self.hours_path)
        self._changed("hours changed")

    def hours_status(self) -> dict:
        start, until = self.hours
        return {"start": "%02d:%02d" % start, "until": "%02d:%02d" % until,
                "overnight": is_overnight(start, until)}

    def _changed(self, why: str) -> None:
        for fn in self._listeners:
            fn(why)


class RecorderJob:
    def __init__(self, root: Path, settings: dict, recording: Recording, source: str | None,
                 log_dir: Path | None = None, tag: str = "", allowed=None, futures: bool = False,
                 stock_trades_only: bool = False):
        """`root`: the program folder, holding recorder/record.py. `source`:
        the connection serving trade_stream, which the recorder records from,
        or None (then the job stays off and says why). `log_dir`: where its
        output goes, by default recorder/logs under `root`. `tag` marks its
        log lines, for a job beside the main one. `allowed`: asked before
        each recording, False while this copy isn't premium; call restart()
        when its answer changes. None records regardless. `futures`: the
        job for the futures on the list, over the futures session (module
        docstring); `source` is then a connection that streams them.
        `stock_trades_only`: the job for the stocks' own prints from another
        connection than their options' (module docstring); `source` None
        while it's the same one."""
        self.root = root
        self.futures = futures
        self.stock_trades_only = stock_trades_only
        self.recording = recording
        self.source = source
        # Its connection's "Recorder streams" (TradeStream.recorder_streams),
        # read by record.py when it launches: a change restarts it.
        self.streams: int | None = None
        rec = settings.get("recorder", {})
        self.enabled = bool(rec.get("in_app", True))
        self.log_dir = log_dir or root / "recorder" / "logs"
        self.lines = collections.deque(maxlen=LOG_LINES)
        self.tag = tag
        self.allowed = allowed
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        self._restart = False
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self.state = "off"
        self.detail = ""
        self.since: datetime | None = None
        self.next_start: datetime | None = None
        self.last_exit: int | None = None
        self._recording_until: datetime | None = None   # the end of the window being recorded
        # The other job (stocks for the futures one and back), and any more
        # (the stock trades job), for own_lines() and set_source().
        self.sibling: "RecorderJob | None" = None
        self.others: list["RecorderJob"] = []
        recording.on_change(self.restart)

    def _peers(self) -> list["RecorderJob"]:
        return ([self.sibling] if self.sibling is not None else []) + [o for o in self.others if o is not self]

    def own_lines(self) -> bool:
        """Whether this job has its connection's time & sales to itself: no
        other job records options on it (each is off, on another connection,
        has nothing of its kind on the list, or records stocks' own prints
        only). A futures run on IBKR then records the futures' options too
        (record.py --own-lines)."""
        return not any(s.enabled and s.source and s.source == self.source and not s.stock_trades_only
                       and s.combos()[0] for s in self._peers())

    # -- control -----------------------------------------------------------

    def start(self) -> None:
        if not self.enabled:
            self._set("off", "[recorder] in_app = false in settings.toml: the recorder runs elsewhere")
            return
        if not self.source:
            self._set("off", self._no_source)
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="recorder-job-futures" if self.futures else "recorder-job")
        self._thread.start()

    def stop(self) -> None:
        """Stop the recorder cleanly and end the job (the dashboard is closing)."""
        self._stopping = True
        self._wake.set()
        self._stop_child(wait=True)
        if self._thread:
            self._thread.join(STOP_GRACE_S + 5)

    def restart(self, why: str = "symbols changed") -> None:
        """Pick up a changed symbol list, connection or hours: a running
        recorder is stopped cleanly and started again at once; otherwise the
        next start uses it. New hours leave a recorder be while the window
        it records still ends when it did (the futures' never changes)."""
        if why == "hours changed" and (self.futures or self._window()[1] == self._recording_until):
            self._wake.set()
            return
        if self._proc is not None and self._proc.poll() is None:
            self._restart = True
            self._say(f"{why}; restarting the recorder")
            self._stop_child(wait=False)
        self._wake.set()

    def set_source(self, source: str | None, streams: int | None = None) -> None:
        """Record from another connection (or none) from now on: the user
        changed which one serves trade_stream. `streams`: that connection's
        recorder_streams; the same connection with a new count restarts the
        recorder, which reads it only at launch."""
        if source == self.source:
            before, self.streams = self.streams, streams
            if source and before is not None and streams is not None and streams != before:
                self.restart(f"recorder streams now {streams}")
            return
        self.streams = streams
        with self._lock:
            old, self.source = self.source, source
        # The futures job's --own-lines depends on this one's connection.
        for s in self._peers():
            if s.futures and s.source and s.source in (old, source):
                s.restart("the stocks' recorder changed connection")
        what = "futures_stream" if self.futures else "stock_stream" if self.stock_trades_only else "trade_stream"
        if source:
            if self._proc is None or self._proc.poll() is not None:
                self._say(f"will record from connection {source!r}")
            self.restart(f"{what} now comes from {source!r}")
        else:
            self._say(SAME_AS_OPTIONS if self.stock_trades_only
                      else f"no connection provides {what} any more; stopping the recorder")
            # Back to the top of the loop, which waits for a connection,
            # rather than counting the clean stop as the day's end.
            if self._proc is not None and self._proc.poll() is None:
                self._restart = True
                self._stop_child(wait=False)
            self._wake.set()

    @property
    def _no_source(self) -> str:
        return NO_FUTURES_SOURCE if self.futures else SAME_AS_OPTIONS if self.stock_trades_only else NO_SOURCE

    def combos(self) -> tuple[list[Combo], list[Combo]]:
        """(combos, all_combos) this job records: what Recording.recorded()
        keeps, of this job's kind (futures or not)."""
        combos, every = self.recording.recorded()
        return ([c for c in combos if c.future == self.futures],
                [c for c in every if c.future == self.futures])

    @property
    def _hours(self) -> tuple[tuple[int, int], tuple[int, int]]:
        return (FUTURES_START, FUTURES_UNTIL) if self.futures else self.recording.hours

    def _window(self) -> tuple[datetime, datetime]:
        if self.futures:
            return futures_window(_now())
        return next_window(_now(), *self._hours)

    def status(self) -> dict:
        start, until = self._hours
        with self._lock:
            return {
                "futures": self.futures, "stockTradesOnly": self.stock_trades_only,
                "enabled": self.enabled, "state": self.state, "detail": self.detail,
                "source": self.source, "sinceMs": _ms(self.since), "nextStartMs": _ms(self.next_start),
                "start": "%02d:%02d" % start, "until": "%02d:%02d" % until,
                "overnight": self.futures or is_overnight(start, until),
                "pid": self._proc.pid if self._proc is not None and self._proc.poll() is None else None,
                "lastExit": self.last_exit, "log": list(self.lines),
            }

    # -- the loop ----------------------------------------------------------

    def _set(self, state: str, detail: str = "") -> None:
        with self._lock:
            if state != self.state:
                self.since = _now()
            self.state, self.detail = state, detail

    def _write(self, line: str) -> None:
        if self.tag:
            line = f"[{self.tag}] {line}"
        self.lines.append(line)
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_dir / f"{_now():%Y-%m-%d}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass  # the tab still has the line

    def _say(self, msg: str) -> None:
        self._write(f"[{_now():%H:%M:%S} ET] dashboard: {msg}")

    def _nap(self, until: datetime | None = None, seconds: float | None = None) -> None:
        """Wait until a time or for a while, waking early for stop/restart."""
        if until is not None:
            seconds = (until - _now()).total_seconds()
        self._wake.wait(max(0.0, min(MAX_NAP_S, seconds or 0)))
        self._wake.clear()

    def _run(self) -> None:
        retry = RETRY_MIN_S
        st = self.status()
        when = (f"futures sessions {st['start']} ET the evening before to {st['until']} ET" if self.futures
                else hours_text(st))
        self._say(f"recorder job started; {when}" + (f" from connection {self.source!r}" if self.source else ""))
        while not self._stopping:
            if self.allowed is not None and not self.allowed():
                with self._lock:
                    self.next_start = None
                self._set("off", LOCKED)
                self._nap(seconds=MAX_NAP_S)
                continue
            if not self.combos()[0]:
                # Nothing of this job's kind: the other job may have it all.
                with self._lock:
                    self.next_start = None
                others = self.recording.recorded()[0]
                self._set("off", NOTHING_CHOSEN if not others
                          else "no futures on the list" if self.futures else ONLY_FUTURES)
                self._nap(seconds=MAX_NAP_S)
                continue
            if not self.source:
                self._set("off", self._no_source)
                self._nap(seconds=MAX_NAP_S)
                continue
            begin, end = self._window()
            if _now() < begin:
                with self._lock:
                    self.next_start = begin
                self._set("waiting", f"next recording {begin:%a %Y-%m-%d %H:%M} ET")
                self._nap(until=begin)
                continue
            with self._lock:
                self.next_start = None
            self._set("recording", "")
            began = time.monotonic()
            self._recording_until = end
            code = self._run_child(end)
            self._recording_until = None
            if self._stopping:
                break
            if self._restart:
                self._restart = False
                continue
            if code == 0:
                self._set("done", f"done for {end:%a %Y-%m-%d}")
                # Until the window ends, or new hours make another one current.
                while not self._stopping and _now() < end and self._window()[1] == end:
                    self._nap(until=end)
                continue
            if code == EXIT_NO_FUTURES:
                self._set("off", f"connection {self.source!r} has no futures stream; retrying each minute")
                self._nap(seconds=BLOCKED_RETRY_S)
                continue
            if code == EXIT_ALREADY_RECORDING:
                self._set("blocked", f"another recorder is already recording from {self.source!r} "
                                     "on this machine (recorder/scheduler.py?); retrying each minute")
                self._nap(seconds=BLOCKED_RETRY_S)
                continue
            if time.monotonic() - began > 300:
                retry = RETRY_MIN_S  # it had been running fine; restart quickly
            self._set("restarting", f"recorder exited with code {code}; restarting in {retry}s")
            self._say(f"recorder exited with code {code}; restarting in {retry}s")
            self._nap(seconds=retry)
            retry = min(retry * 2, RETRY_MAX_S)
        self._set("off", "stopped with the dashboard")

    def _command(self, end: datetime) -> list[str]:
        """How the recorder is started. It is told what to record rather than
        reading the saved list itself, so a free copy's cut applies."""
        combos, all_combos = self.combos()
        # The window's last day is the one recorded, which an overnight
        # window starts the evening before.
        return [*recorder_command(self.root), "--until", f"{end:%H:%M}", "--expiration", f"{end:%Y-%m-%d}",
                *(["--futures"] if self.futures else []),
                *(["--own-lines"] if self.futures and self.own_lines() else []),
                *(["--stock-trades-only"] if self.stock_trades_only else []),
                "--connection", self.source, "--stop-on-stdin-close",
                "--combos", ",".join(map(str, combos)), "--all-combos", ",".join(map(str, all_combos))]

    def _run_child(self, end: datetime) -> int:
        kind = "futures " if self.futures else "stock trades " if self.stock_trades_only else ""
        self._say(f"launching the {kind}recorder for {end:%Y-%m-%d}")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                self._command(end), cwd=self.root / "recorder", stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, creationflags=flags,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        except OSError as e:
            self._say(f"couldn't start the recorder: {e}")
            return -1
        self._proc = proc
        # A stop() that came while this was launching found no child to stop.
        if self._stopping:
            self._stop_child(wait=False)
        with proc:   # closes its pipes once it has exited
            for line in proc.stdout:
                self._write(line.rstrip("\n"))
            code = proc.wait()
        with self._lock:
            self.last_exit = code
        self._proc = None
        return code

    def _stop_child(self, wait: bool) -> None:
        """Ask the recorder to stop (it flushes and makes a last upload), and
        end it if it hasn't within STOP_GRACE_S. `wait` blocks until then;
        otherwise a timer does it and this returns at once."""
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.stdin.close()   # record.py stops cleanly on this
        except OSError:
            pass

        def end_if_still_running():
            try:
                proc.wait(STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                self._say("the recorder didn't stop in time; ending it")
                proc.kill()

        if wait:
            end_if_still_running()
        else:
            threading.Thread(target=end_if_still_running, daemon=True).start()


class ExtraRecorders:
    """One more recorder job per connection with a trade stream besides the
    main one, while testing asks for it. sync() is called with the sources
    wanted; jobs no longer wanted are stopped in the background, so a
    request never waits for a recorder's clean stop."""

    def __init__(self, root: Path, settings: dict, recording: Recording, log_dir: Path | None = None,
                 allowed=None):
        self.root, self.settings, self.recording, self.log_dir = root, settings, recording, log_dir
        self.allowed = allowed
        self.jobs: dict[str, RecorderJob] = {}
        self._lock = threading.Lock()

    def sync(self, sources: list[str]) -> None:
        with self._lock:
            for source in [s for s in self.jobs if s not in sources]:
                job = self.jobs.pop(source)
                self.recording.off_change(job.restart)
                threading.Thread(target=job.stop, daemon=True, name=f"stop-recorder-{source}").start()
            for source in sources:
                if source not in self.jobs:
                    job = RecorderJob(self.root, self.settings, self.recording, source, self.log_dir,
                                      tag=source, allowed=self.allowed)
                    self.jobs[source] = job
                    job.start()

    def restart(self, why: str) -> None:
        with self._lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            job.restart(why)

    def stop(self) -> None:
        with self._lock:
            jobs, self.jobs = list(self.jobs.values()), {}
        for job in jobs:
            self.recording.off_change(job.restart)
            job.stop()

    def status(self) -> list[dict]:
        with self._lock:
            jobs = list(self.jobs.values())
        return [{**st, "log": st["log"][-EXTRA_LOG_LINES:]} for st in (j.status() for j in jobs)]
