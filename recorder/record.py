"""0DTE time & sales recorder -- the symbols added on the dashboard's Recorder
tab (nothing by default since 2026-10-16), or settings.toml [recorder] combos
(docs/tape-notes.md 6.9-6.11).

Holds live streams open (the trade_stream connection, connectors/base.py)
over every contract of each configured root on one expiration, and writes each
print -- with the bid/ask stamped on it and the side that implies -- to local
SQLite. All roots share the connection; see DEFAULT_COMBOS in core/recording.py
for why. --connection picks which connection records (config.py).

Since 2026-10-27 a connection may hold several streams at once (its
`recorder_streams`: Tradier 6 x 2,000 symbols, tastytrade 2 x 8,000). The
list is shared over them (subscription.split), each contract on one stream,
and each stream connects, drops and reconnects on its own. An expiration's
minute counts as whole while every stream carrying its contracts was up: its
sessions row lasts while they are, so a far expiration's stream reconnecting
doesn't mark the 0DTE's minutes as partly recorded.

Every stream carries each combo's underlying (SPX, SPY) too, so none goes
silent; the first stream's are the ones used, for spot at the minute and at
each large order (store.py's `spot` table), and the stocks' own share prints
(`stock_prints`). How the vendor delivers those is the connector's business;
this file sees only its events.

Meant to be *started* by something else (scheduler.py, via run-recorder.bat)
and stops itself at --until (default 16:05 ET). On a market holiday it exits
0, so it can be started every weekday without a holiday calendar: nothing is
listed for the day, and SPY, which lists every trading day, agrees.

A combo with nothing expiring today (a stock with only Friday expirations, on
a Tuesday) is recorded on its nearest listed expiration instead, so a session
is a day's front expiration rather than strictly its 0DTE (server/tape.py).

Futures ("/ES:ESW", the E-mini's PM-settled options) record in a run of their
own, --futures (config.py): from 18:00 ET the evening before to 17:00 ET, on
the expiration that closes that session, beside the stocks' run. The future's
own prints are its `stock_prints`, as SPY's shares are SPY's, when the
connection streams them (connectors/base.py TradeStream.streams_futures).

--all-combos are also recorded on every expiration listed after the one they
record, on the same connection. Each chain is a "leg", keyed (root,
expiration); the subscription is fitted across all of them, every combo's
front expiration first (subscription.fit), and each expiration gets its own
session row so the pusher's coverage stays per expiration. Every chain fetch
also snapshots open interest (store.py's `open_interest`). A later expiration
whose chain fails at startup is tried again at each chain refresh, and the
stocks' and futures' runs on one connection load their chains in turn
(chain_turn).

    python record.py [--until 16:05] [--expiration YYYY-MM-DD]
                     [--combos SPX:SPXW,SPY:SPY,QQQ:QQQ,NDX:NDXP]
                     [--all-combos SPX:SPXW] [--connection ID] [--data-dir PATH]
"""

import sys

# tomllib (settings.toml) arrived in 3.11. Checked before importing anything
# that needs it, so an older Python gets this line rather than a traceback.
if sys.version_info < (3, 11):
    sys.exit(f"The recorder needs Python 3.11 or newer; this is {sys.version.split()[0]}.")

import asyncio
import os
import signal
import threading
import time
from datetime import datetime
from types import SimpleNamespace

from chains import add_all, all_chains, retry_missed, spot_quotes, to_nearest, trading_day
from classify import print_row, stock_row, tick_row
import pusher
from config import ET, connect, et_today, load_config
from store import Store
import subscription

FLUSH_S = 1
# Upload cadence (pusher.py). Each push sends every complete minute not yet
# confirmed, plus the last few again, so this is latency, not correctness.
PUSH_S = 60
STATS_S = 60
CHAIN_REFRESH_S = 15 * 60
# No message at all for this long means the stream is dead even if it hasn't
# said so. The whole SPXW 0DTE chain is never this quiet during the session.
# This is the liveness check, whatever the connector does underneath.
SILENCE_S = 120
# A stream with none of the front expirations: far expirations can go minutes
# without a trade overnight (Tradier's five later SPX streams went silent
# about 1,100 times on the night of 2026-11-02 at 120s), and reconnecting
# loses a second or two of whatever does trade.
QUIET_SILENCE_S = 900
# Outside regular hours only these trade (Cboe's overnight session, and
# futures options nearly round the clock): a stream whose front expirations
# are all of other roots (SPY, QQQ, NDXP, single stocks) gets
# QUIET_SILENCE_S then too. On Tradier's eight streams the night of
# 2026-11-05 those fronts sat on four streams, each reconnecting every 2 min.
OVERNIGHT_ROOTS = {"SPX", "SPXW", "XSP", "VIX", "VIXW"}
REGULAR_OPEN_MINUTE = 9 * 60 + 30
REGULAR_CLOSE_MINUTE = 16 * 60 + 15     # index options' close
# A print stamped this far before the subscription went out is replay, not
# live flow (6.5). The slack absorbs clock skew between this machine and the
# exchange; the stats line reports measured lag so a bad clock shows up.
REPLAY_SLACK_MS = 5_000
BACKOFF_MAX_S = 60
# The first chain fetch is retried rather than fatal: a vendor stalling once
# at 09:20 shouldn't cost a process restart and the minutes it takes.
FIRST_CHAIN_RETRY_S = 5
FIRST_CHAIN_RETRY_MAX_S = 30
# After a vendor's rate limit, retrying every 30 s keeps it tripped: each try
# asks for every chain again (2026-10-16, tastytrade, 51 tries in a row).
RATE_LIMITED_RETRY_S = (120, 300)
# Two runs on one connection (stocks and futures, relaunched together when the
# symbols change) load their chains one after the other: at once, ~115,000
# contracts priced together took 3-4 minutes and tastytrade reset a request
# in each (2026-10-27). The futures run lets the stocks one take its turn
# first, and neither waits longer than CHAIN_TURN_MAX_S.
FUTURES_YIELD_S = 5
CHAIN_TURN_MAX_S = 600


def now_ms():
    return int(time.time() * 1000)


def log(*parts):
    # Never let logging stop the recording: when the dashboard that reads
    # this output has died, stdout is a broken pipe.
    try:
        print(f"[{datetime.now(ET):%H:%M:%S} ET]", *parts, flush=True)
    except (OSError, ValueError):
        pass


# Exit code when another recorder already records from this connection. Not 0:
# a scheduler retries it, which is right when the other one stops.
EXIT_ALREADY_RECORDING = 3
# Exit code when --futures is asked of a connection whose stream has none
# (server/recorder_job.py says so rather than retrying).
EXIT_NO_FUTURES = 4


def lock_tape(db_path):
    """Hold an exclusive lock beside the tape file for this process's life, so
    two recorders never record from one connection at once (both would write
    the same prints and upload them twice). Returns the open lock file, or
    None when another process holds it. The OS releases it however this
    process ends."""
    return try_lock(db_path.with_suffix(".lock"))


def try_lock(path):
    """An exclusive lock on `path`: the open file, or None when another
    process holds it. Released by unlock(), or however this process ends."""
    f = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def unlock(f):
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()


async def chain_turn(cfg, stop):
    """Wait for this run's turn to load chains on its connection (see
    FUTURES_YIELD_S). Returns the lock to unlock() once loaded, or None when
    stopped, or when the wait ran out (it loads anyway)."""
    async def nap(s):
        try:
            await asyncio.wait_for(stop.wait(), s)
        except asyncio.TimeoutError:
            pass
    if cfg.futures:
        await nap(FUTURES_YIELD_S)
    path = cfg.db_path.parent / f"chains-{cfg.source}.lock"
    deadline = time.monotonic() + CHAIN_TURN_MAX_S
    said = False
    while not stop.is_set() and time.monotonic() < deadline:
        f = try_lock(path)
        if f is not None:
            return f
        if not said:
            log("waiting for the other recorder on this connection to load its chains")
            said = True
        await nap(1)
    return None


def stop_when_stdin_closes(stop):
    """The dashboard runs the recorder with stdin as a pipe and asks it to
    stop by closing it. The pipe also closes if the dashboard dies, so the
    recorder never outlives it, and either way it stops cleanly: last
    prints flushed, final upload tried."""
    loop = asyncio.get_running_loop()

    # The raw descriptor, not sys.stdin.buffer: a thread blocked in the
    # buffered reader holds its lock, and when the recorder then finishes on
    # its own (--until) Python's shutdown can't close stdin and aborts
    # ("_enter_buffered_busy ... possibly due to daemon threads": a crash
    # report on every Mac stop, now and then on Windows, 2026-11-02).
    def watch():
        try:
            while os.read(sys.stdin.fileno(), 1024):
                pass
        except (OSError, ValueError):
            pass
        loop.call_soon_threadsafe(lambda: (stop.set(), log("stopping: the dashboard asked")))

    threading.Thread(target=watch, daemon=True, name="stdin-watch").start()


def symbols_of(options):
    """{leg: [option dicts]} -> {leg: [OCC symbols]}."""
    return {leg: sorted(o["symbol"] for o in opts) for leg, opts in options.items()}


def regular_hours(now: datetime) -> bool:
    """09:30 to 16:15 ET on a weekday, holidays not known."""
    et = now.astimezone(ET)
    return et.weekday() <= 4 and REGULAR_OPEN_MINUTE <= et.hour * 60 + et.minute < REGULAR_CLOSE_MINUTE


class Recorder:
    def __init__(self, cfg, legs, options, spots=None, stream=None, chains=None):
        self.cfg = cfg
        # Connections (connectors/base.py): TradeStream, and OptionChains for
        # the chain refresh. None in tests that never connect.
        self.stream_source = stream
        self.chain_source = chains
        # [(combo, expiration)]: every combo's front expiration (the 0DTE, or
        # the nearest listed when it has none today), then any later ones.
        self.legs = legs
        # The front legs, {(root, expiration)}: kept whole in the
        # subscription before any later expiration gets room.
        front = {}
        for c, exp in legs:
            front[(c.symbol, c.root)] = min(exp, front.get((c.symbol, c.root), exp))
        self.front = {(c.root, exp) for c, exp in legs if front[(c.symbol, c.root)] == exp}
        # Those that trade outside regular hours (OVERNIGHT_ROOTS, futures).
        self.front_overnight = {(c.root, exp) for c, exp in legs if (c.root, exp) in self.front
                                and (c.symbol.startswith("/") or c.root in OVERNIGHT_ROOTS)}
        # {(root, expiration): [OCC symbols]}. Kept per leg so each session row
        # can record which roots it covered (store.py) and the stats line can
        # split by root and day.
        self.chains = symbols_of(options)
        # {underlying symbol} -- SPX for SPXW, SPY for SPY.
        self.underlyings = frozenset(c.symbol for c, _ in legs)
        self.leg_underlying = {(c.root, exp): c.symbol for c, exp in legs}
        # {underlying: last price}: the REST quote at startup, then every
        # streamed tick. Only used to centre a trimmed subscription.
        self.spots = dict(spots or {})
        # What the streams were sent -- all of self.symbols unless that was
        # over their size caps (subscription.py).
        self.subscribed = []
        self.trim_logged = None
        self.store = Store(cfg.db_path)
        self.stop = asyncio.Event()
        # How many streams this connection may hold, and each one's state:
        # its options (`assigned`, from subscription.split), the open
        # StreamSession while connected, when it last subscribed (for
        # replays), and `wake`, set when an idle stream is given contracts.
        self.n_streams = max(1, int(getattr(stream, "recorder_streams", 1) or 1))
        self.assigned = [[] for _ in range(self.n_streams)]
        # From self.assigned (place()): {expiration: {streams carrying it}},
        # and for each stream whether it carries none of the front expirations,
        # and none that trades outside regular hours.
        self.carried = {}
        self.quiet = [False] * self.n_streams
        self.quiet_overnight = [False] * self.n_streams
        self.slots = [SimpleNamespace(stream=None, subscribed_at=0, wake=asyncio.Event())
                      for _ in range(self.n_streams)]
        self.up = set()     # streams connected and subscribed, or with nothing to carry
        # [(combo, expiration)]: later expirations whose chain failed at
        # startup (chains.add_all), tried again at each chain refresh.
        self.missed = []
        self.subscribed_at = 0
        # {expiration: sessions row id} for the live connection.
        self.db_sessions = {}
        self.push_failing = False
        self.reset_stats()
        self.snapshot_oi(options)

    @property
    def symbols(self):
        options = set(s for syms in self.chains.values() for s in syms)
        return sorted(options | self.underlyings)

    def roots_by_expiration(self):
        """{expiration: [roots with contracts listed]} -- what each session row covers."""
        out = {}
        for (root, exp), syms in self.chains.items():
            if syms:
                out.setdefault(exp, []).append(root)
        return out

    def label(self, leg):
        root, exp = leg
        return root if exp == self.cfg.expiration else f"{root} {exp}"

    def snapshot_oi(self, options):
        try:
            self.store.add_open_interest(et_today(), [o for opts in options.values() for o in opts])
        except Exception as err:  # noqa: BLE001 -- never worth losing the tape over
            log(f"open interest snapshot failed: {err}")

    def carriers(self, exp):
        """The streams carrying any of `exp`'s contracts; every stream when
        none does (all trimmed away), as before streams were per expiration."""
        return self.carried.get(exp) or set(range(self.n_streams))

    def place(self):
        """After the lists change: which streams carry each expiration, and
        which carry none of the front expirations (QUIET_SILENCE_S), and
        which none that trades outside regular hours (`quiet_overnight`)."""
        lists = [set(a) for a in self.assigned]
        self.carried = {}
        for (_, exp), leg in self.chains.items():
            for i, a in enumerate(lists):
                if not a.isdisjoint(leg):
                    self.carried.setdefault(exp, set()).add(i)
        front = {s for leg in self.front for s in self.chains.get(leg, [])}
        self.quiet = [i > 0 and front.isdisjoint(a) for i, a in enumerate(lists)]
        night = {s for leg in self.front_overnight for s in self.chains.get(leg, [])}
        self.quiet_overnight = [night.isdisjoint(a) for a in lists]

    def start_sessions(self):
        """A sessions row for each expiration on this connection that has
        none and whose streams are all up. The count is that expiration's
        subscribed options, so a trimmed leg shows it."""
        subscribed = set(self.subscribed)
        by_exp = self.roots_by_expiration()
        # A run of the underlyings' own prints only (--stock-trades-only, a
        # futures run that leaves the options to another) lists no options,
        # but its stocks are recorded all the same: one row for the day, or
        # their prints read as never covered (outcomes "not recorded after",
        # every minute partial). Missing from 0.9.70 to 0.9.87.
        if not by_exp and getattr(self, "underlyings_only", False):
            by_exp = {self.cfg.expiration: []}
        for exp, roots in by_exp.items():
            if exp in self.db_sessions or not self.carriers(exp) <= self.up:
                continue
            n = sum(1 for (_, e), syms in self.chains.items() if e == exp for s in syms if s in subscribed)
            # Every underlying is subscribed (subscription.fit keeps them), and
            # any that sends timesales lands in stock_prints.
            self.db_sessions[exp] = self.store.start_session(exp, n, roots, self.underlyings)

    def end_sessions(self, reason, stream=None):
        """End the sessions rows of the expirations stream `stream` carries;
        every one when None."""
        for exp, sid in list(self.db_sessions.items()):
            if stream is None or stream in self.carriers(exp):
                self.store.end_session(sid, reason)
                del self.db_sessions[exp]

    def reset_stats(self):
        self.n_prints = self.n_replay = self.n_rejected = 0
        self.by_side = {}  # {(root, expiration): {side: contracts}}
        self.spot_ticks = {}  # {symbol: [count, last price]}
        self.stock_side = {}  # {underlying: {side: shares, "prints": n}}
        self.lag = []

    def stream_fits(self):
        """One stream's size check (connectors/base.py TradeStream)."""
        return self.stream_source.stream_fits if self.stream_source else (lambda syms: True)

    def fitted_symbols(self):
        fits = subscription.fits_streams(self.underlyings, self.stream_fits(), self.n_streams)
        syms, cutoff = subscription.fit(self.chains, self.spots, self.leg_underlying,
                                        self.underlyings, fits, self.front)
        return syms, cutoff

    async def assign(self):
        """Fit the list to the streams and share it over them (self.assigned),
        each contract staying on the stream it was on. The fit runs in a
        thread: at ~60,000 contracts it takes about a second, which would
        hold up every stream's reading."""
        syms, cutoff = await asyncio.to_thread(self.fitted_symbols)
        options = [s for s in syms if s not in self.underlyings]
        lists = None
        if self.n_streams > 1:
            lists = subscription.split(options, self.underlyings, self.stream_fits(), self.n_streams,
                                       keep=self.assigned)
        self.assigned = lists or [options] + [[] for _ in range(self.n_streams - 1)]
        self.place()
        self.subscribed = syms
        if cutoff is not None and (syms, cutoff) != self.trim_logged:
            kept = set(syms)
            # A front expiration counts as whole when everything within
            # subscription.FRONT_RANGE of spot is on (subscription.fit).
            spot_of = lambda leg: self.spots.get(self.leg_underlying.get(leg))  # noqa: E731
            front_whole = all(s in kept for leg in self.front for s in self.chains.get(leg, [])
                              if not spot_of(leg)
                              or abs(subscription.strike_of(s) / spot_of(leg) - 1) <= subscription.FRONT_RANGE)
            which = (f"front expirations within {subscription.FRONT_RANGE * 100:.0f}% of spot, later ones"
                     if front_whole and len(self.front) < len(self.chains) else "strikes")
            limits = (f"{self.n_streams} streams'" if self.n_streams > 1 else "the stream's")
            log(f"subscription over {limits} limits: kept {len(syms)} of {len(self.symbols)} "
                f"symbols, {which} within {cutoff * 100:.1f}% of spot")
            self.trim_logged = (syms, cutoff)

    async def subscribe(self, i):
        """Send stream i its list, replacing what it had."""
        slot = self.slots[i]
        slot.subscribed_at = now_ms()
        if i == 0:
            self.subscribed_at = slot.subscribed_at
        await slot.stream.subscribe(self.assigned[i], sorted(self.underlyings))

    def stream_label(self, i):
        return f"stream {i + 1}/{self.n_streams}: " if self.n_streams > 1 else ""

    def stream_up(self, i):
        """Stream i is carrying its list. Each expiration whose streams are
        all up counts as recorded from here (a sessions row per expiration)."""
        self.up.add(i)
        self.start_sessions()

    def stream_down(self, i, reason):
        """Stream i stopped carrying its list: its expirations' minutes from
        here are partly recorded until it is back."""
        self.up.discard(i)
        self.end_sessions(reason, i)

    def silence_s(self, i, now=None):
        """How long stream i may go without a message before it counts as
        dead: longer for one with no front expiration, and outside regular
        hours for one with none that trades then."""
        if self.quiet[i] or (self.quiet_overnight[i] and not regular_hours(now or datetime.now(ET))):
            return QUIET_SILENCE_S
        return SILENCE_S

    def is_replay(self, ts_ms, subscribed_at=None):
        """The subscribe replays each symbol's last trade, which before the
        open is yesterday's (6.5): anything stamped before it is replay."""
        at = self.subscribed_at if subscribed_at is None else subscribed_at
        return ts_ms < at - REPLAY_SLACK_MS

    def on_events(self, events, rx=None, stream=0, subscribed_at=None):
        """One message's events from stream `stream` (connectors/base.py).
        Every stream carries the underlyings; only the first one's count."""
        rx = now_ms() if rx is None else rx
        is_replay_at = lambda ts: self.is_replay(ts, subscribed_at)  # noqa: E731
        for ev in events:
            kind = ev["kind"]
            if stream and kind in ("tick", "stock"):
                continue
            if kind == "tick":
                if not is_replay_at(ev["ts_ms"]):
                    self.store.add_tick(tick_row(ev, rx))
                    seen = self.spot_ticks.setdefault(ev["symbol"], [0, None])
                    seen[0] += 1
                    seen[1] = ev["price"]
                    self.spots[ev["symbol"]] = ev["price"]
                continue
            if kind == "stock":
                share = stock_row(ev, rx)
                is_replay = is_replay_at(share["ts_ms"])
                self.store.add_stock(share, is_replay)
                if not is_replay:
                    sides = self.stock_side.setdefault(share["symbol"], {})
                    sides[share["side"]] = sides.get(share["side"], 0) + share["size"]
                    sides["prints"] = sides.get("prints", 0) + 1
                continue
            row = print_row(ev, rx) if kind == "option" else None
            if row is None:
                self.n_rejected += 1
                continue
            is_replay = is_replay_at(row["ts_ms"])
            self.store.add(row, is_replay)
            if is_replay:
                self.n_replay += 1
                continue
            self.n_prints += 1
            sides = self.by_side.setdefault((row["root"], row["expiration"]), {})
            sides[row["side"]] = sides.get(row["side"], 0) + row["size"]
            if len(self.lag) < 5000:
                self.lag.append(rx - row["ts_ms"])

    async def run_connection(self, i=0):
        """Stream i's connection, its lifetime. Returns a reason string when
        it ends."""
        slot = self.slots[i]
        stream = await self.stream_source.open_stream()
        slot.stream = stream
        stop_wait = asyncio.ensure_future(self.stop.wait())
        try:
            await self.subscribe(i)
            mine = set(self.assigned[i])
            legs = [self.label(leg) for leg, syms in self.chains.items() if mine.intersection(syms)]
            log(f"{self.stream_label(i)}connected, subscribed "
                f"{len(self.assigned[i]) + len(self.underlyings)} symbols ({', '.join(legs)})")
            self.stream_up(i)
            while True:
                recv = asyncio.ensure_future(stream.recv())
                silence = self.silence_s(i)
                done, _ = await asyncio.wait({recv, stop_wait}, timeout=silence,
                                             return_when=asyncio.FIRST_COMPLETED)
                if stop_wait in done:
                    recv.cancel()
                    return "stop"
                if not done:
                    recv.cancel()
                    return f"silent {silence}s"
                self.on_events(recv.result(), stream=i, subscribed_at=slot.subscribed_at)
        finally:
            stop_wait.cancel()
            slot.stream = None
            await stream.close()

    def has_work(self, i):
        """Whether stream i has anything to carry: options, or for the first
        stream the underlyings, which ride on it (a futures run of only the
        futures' own prints has no options at all, 2026-11-24)."""
        return bool(self.assigned[i]) or (i == 0 and bool(self.underlyings))

    async def run_stream(self, i):
        """Stream i for the whole run: connected while it has contracts to
        carry, reconnecting on its own when it drops."""
        slot = self.slots[i]
        backoff = 1
        while not self.stop.is_set():
            if not self.has_work(i):
                # Nothing for it (a short list): idle, counting as up, until a
                # chain refresh gives it contracts.
                self.stream_up(i)
                waits = {asyncio.ensure_future(self.stop.wait()), asyncio.ensure_future(slot.wake.wait())}
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        w.cancel()
                slot.wake.clear()
                if self.has_work(i) and not self.stop.is_set():
                    self.stream_down(i, "streams changed")
                continue
            began = time.monotonic()
            try:
                reason = await self.run_connection(i)
            except Exception as err:  # noqa: BLE001 -- any failure means reconnect
                reason = f"{type(err).__name__}: {err}"
            self.stream_down(i, reason)
            if self.stop.is_set():
                break
            if not self.has_work(i):
                log(f"{self.stream_label(i)}closed: a chain refresh left nothing for it")
                continue
            # A connection that held for a minute was healthy; reset backoff.
            if time.monotonic() - began > 60:
                backoff = 1
            log(f"{self.stream_label(i)}{reason}; reconnecting in {backoff}s")
            try:
                await asyncio.wait_for(self.stop.wait(), backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, BACKOFF_MAX_S)

    async def refresh_chain(self):
        if getattr(self, "underlyings_only", False):
            return   # no options to keep up to date (main(): streams_futures_options)
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), CHAIN_REFRESH_S)
                return
            except asyncio.TimeoutError:
                pass
            try:
                fetched = await asyncio.to_thread(all_chains, self.chain_source, self.legs)
            except Exception as err:  # noqa: BLE001 -- a failed refresh must not stop recording
                log(f"chain refresh failed: {err}")
                continue
            if self.missed:
                # Later expirations that failed at startup: another try, and
                # the ones that come join the legs from here on.
                got, self.missed = await asyncio.to_thread(retry_missed, self.chain_source, self.missed)
                for c, exp, opts in got:
                    self.legs.append((c, exp))
                    self.leg_underlying[(c.root, exp)] = c.symbol
                    fetched[(c.root, exp)] = opts
                if got:
                    log(f"fetched {len(got)} expirations that failed earlier "
                        f"({', '.join(f'{c.root} {exp}' for c, exp, _ in got)})"
                        + (f"; {len(self.missed)} still missing" if self.missed else ""))
            self.snapshot_oi(fetched)
            nxt = symbols_of(fetched)
            added = sorted(set(s for syms in nxt.values() for s in syms) - set(self.symbols))
            roots_before = self.roots_by_expiration()
            for root, syms in nxt.items():
                self.chains[root] = sorted(set(self.chains.get(root, [])) | set(syms))
            before = [list(x) for x in self.assigned]
            await self.assign()
            if added:
                log(f"chain grew by {len(added)} ({', '.join(added[:3])}{', ...' if len(added) > 3 else ''}); resubscribing")
            elif self.assigned == before:
                # Nothing new listed, and a trimmed window hasn't moved with spot.
                continue
            # Same connections: each changed stream replaces its subscription
            # with its new list; any replay that triggers is caught by
            # timestamp. Streams that only lose contracts go first, so one
            # moving between streams is never on two at once (a double count).
            changed = [i for i in range(self.n_streams) if self.assigned[i] != before[i]]
            changed.sort(key=lambda i: len(set(self.assigned[i]) - set(before[i])))
            for i in changed:
                slot = self.slots[i]
                if slot.stream is None:
                    slot.wake.set()   # idle, or reconnecting: takes its new list when it connects
                    continue
                try:
                    if self.assigned[i]:
                        await self.subscribe(i)
                    else:
                        await slot.stream.close()   # run_stream sees it has nothing left
                except Exception as err:  # noqa: BLE001
                    log(f"{self.stream_label(i)}resubscribe failed: {err}")
            # A root that had nothing listed at connect time (so its session
            # row doesn't name it) just got contracts: start new session rows
            # so its minutes count as covered from here on.
            if self.roots_by_expiration() != roots_before and self.db_sessions:
                self.end_sessions("roots changed")
                self.start_sessions()

    async def periodic(self, every, fn):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), every)
            except asyncio.TimeoutError:
                fn()

    async def push(self, final=False):
        """One upload. Logs a failure once and the recovery once, not every
        minute in between -- a dashboard outage shouldn't bury the stats lines."""
        try:
            sent = await asyncio.to_thread(pusher.push_once, self.cfg, None, final)
        except Exception as err:  # noqa: BLE001 -- retried next minute, watermark unchanged
            if not self.push_failing:
                log(f"upload failed (will keep retrying, nothing is lost): {err}")
            self.push_failing = True
            return
        if self.push_failing:
            log(f"upload recovered, sent {sent} minutes")
        self.push_failing = False

    async def push_loop(self):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), PUSH_S)
                return
            except asyncio.TimeoutError:
                await self.push()

    def flush(self):
        try:
            self.store.flush()
            for sid in self.db_sessions.values():
                self.store.touch_session(sid)
        except Exception as err:  # noqa: BLE001
            log(f"flush failed: {err}")

    def print_stats(self):
        lag = sorted(self.lag)
        p50 = lag[len(lag) // 2] if lag else None
        log(f"{self.n_prints} prints ({self.n_replay} replay, {self.n_rejected} non-print) | "
            f"lag p50 {p50 if p50 is not None else '-'}ms")
        # Spot per underlying. "none" all session means the stream isn't
        # sending it, and the chart is back on the 5-minute GEX readings.
        log("  spot " + " / ".join(
            f"{sym} {self.spot_ticks[sym][1]:.2f} ({self.spot_ticks[sym][0]} ticks)" if sym in self.spot_ticks
            else f"{sym} none" for sym in sorted(self.underlyings)))
        # The stocks' own tape, in shares. An index never prints, so only
        # symbols that traded this minute get a line.
        for sym in sorted(self.stock_side):
            s = self.stock_side[sym]
            buy = s.get("ask", 0) + s.get("near_ask", 0)
            sell = s.get("bid", 0) + s.get("near_bid", 0)
            none = f" / no-quote {s['none']}" if s.get("none") else ""
            unit = "contracts" if sym.startswith("/") else "shares"
            log(f"  {sym:<5} {unit} {s['prints']} prints | ask {s.get('ask', 0)} / near-ask {s.get('near_ask', 0)} / "
                f"mid {s.get('mid', 0)} / near-bid {s.get('near_bid', 0)} / bid {s.get('bid', 0)}{none} | "
                f"buy-sell {buy - sell}")
        # One line per root: an SPY contract and an SPXW contract are ~10x
        # apart in exposure, so a combined buy-sell would mean nothing.
        for leg in self.chains:
            s = self.by_side.get(leg, {})
            buy = s.get("ask", 0) + s.get("near_ask", 0)
            sell = s.get("bid", 0) + s.get("near_bid", 0)
            none = f" / no-quote {s['none']}" if s.get("none") else ""
            log(f"  {self.label(leg):<5} contracts ask {s.get('ask', 0)} / near-ask {s.get('near_ask', 0)} / "
                f"mid {s.get('mid', 0)} / near-bid {s.get('near_bid', 0)} / bid {s.get('bid', 0)}{none} | "
                f"buy-sell {buy - sell}")
        self.reset_stats()

    async def stop_at_until(self):
        try:
            await asyncio.wait_for(self.stop.wait(), max(0, self.cfg.until_ms - now_ms()) / 1000)
        except asyncio.TimeoutError:
            log("stopping: reached --until")
            self.stop.set()

    async def run(self):
        helpers = [
            asyncio.create_task(self.periodic(FLUSH_S, self.flush)),
            asyncio.create_task(self.periodic(STATS_S, self.print_stats)),
            asyncio.create_task(self.refresh_chain()),
            asyncio.create_task(self.stop_at_until()),
        ]
        if pusher.enabled(self.cfg):
            helpers.append(asyncio.create_task(self.push_loop()))
            log(f"uploading each minute to {self.cfg.ingest_url}")
        else:
            log("upload off (set [recorder] ingest_url in config/settings.toml, or TAPE_INGEST_URL)")
        streams = []
        try:
            await self.assign()
            if self.n_streams > 1:
                log(f"{self.n_streams} streams: " + ", ".join(
                    f"{len(a)}" for a in self.assigned) + " contracts, plus the underlyings on each")
            streams = [asyncio.create_task(self.run_stream(i)) for i in range(self.n_streams)]
            await asyncio.gather(*streams)
        finally:
            # Runs on a normal stop and on Ctrl+C (which cancels this task), so
            # the last second of prints is never lost.
            self.stop.set()
            for t in helpers + streams:
                t.cancel()
            # Let each stream close its connection before the store does.
            if streams:
                await asyncio.wait(streams, timeout=10)
            self.end_sessions("interrupted")
            self.store.flush(final=True)
            self.print_stats()
            self.store.close()
            if pusher.enabled(self.cfg):
                # Catch the last minute or two. The recorder has stopped, so
                # anything this misses goes up at the start of the next run.
                try:
                    await asyncio.wait_for(self.push(final=True), 45)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    log("final upload skipped; it will go up on the next run")
            log("stopped")


async def first_chains(chains, legs, until_ms, stop):
    """Every leg's chain, fetched until it comes, or None when stopped or out
    of time first. Waiting gives way to `stop` at once; a fetch already under
    way finishes or times out first (the connector's own timeout)."""
    delay = FIRST_CHAIN_RETRY_S
    while True:
        try:
            return await asyncio.to_thread(all_chains, chains, legs)
        except Exception as err:  # noqa: BLE001 -- anything the vendor does here is worth another try
            if "rate limit" in str(err).lower() or "(429)" in str(err):
                delay = max(delay, RATE_LIMITED_RETRY_S[0])
            if now_ms() + delay * 1000 >= until_ms:
                log(f"chain fetch failed ({err}); stop time reached before it worked")
                return None
            log(f"chain fetch failed ({err}); retrying in {delay}s")
        try:
            await asyncio.wait_for(stop.wait(), delay)
            return None
        except asyncio.TimeoutError:
            pass
        delay = (min(delay * 2, RATE_LIMITED_RETRY_S[1]) if delay >= RATE_LIMITED_RETRY_S[0]
                 else min(delay * 2, FIRST_CHAIN_RETRY_MAX_S))


async def load_chains(cfg, chains, legs, stop):
    """Every leg's chain, moved to its nearest expiration where nothing is
    listed today, plus the later expirations of the all-expirations combos.
    Returns (legs, options, missed), or None when there is nothing to record
    or it was stopped first. `missed`: later expirations that failed, for the
    chain refresh to try again."""
    options = await first_chains(chains, legs, cfg.until_ms, stop)
    if options is None:
        log("stopped before recording began")
        return None
    if not any(options.values()):
        # Nothing expires today: a holiday, or a list of stocks only on a day
        # none of them expires. SPY's expirations tell the two apart.
        try:
            trading = await asyncio.to_thread(trading_day, chains, cfg.expiration)
        except Exception as err:  # noqa: BLE001 -- as before the check: take it as a holiday
            log(f"trading day check failed ({err})")
            trading = False
        if not trading:
            log(f"no {', '.join(r for r, _ in options)} contracts listed for {cfg.expiration} - not a trading day?")
            return None
    legs, options, notes = await asyncio.to_thread(to_nearest, chains, legs, options, cfg.expiration)
    for note in notes:
        log(note)
    missed = []
    for note in await asyncio.to_thread(add_all, chains, legs, options, cfg.all_combos, cfg.expiration,
                                        missed):
        log(note)
    return legs, options, missed


async def main():
    cfg = load_config()
    if now_ms() >= cfg.until_ms:
        log(f"past stop time for {cfg.expiration}; nothing to do")
        return
    lock = lock_tape(cfg.db_path)
    if lock is None:
        log(f"another recorder is already recording from {cfg.source!r} on this machine; not starting a second")
        sys.exit(EXIT_ALREADY_RECORDING)
    early_stop = asyncio.Event()
    if cfg.stop_on_stdin_close:
        stop_when_stdin_closes(early_stop)
    log(f"recording {'futures ' if cfg.futures else ''}from connection {cfg.source!r}")
    stream, chains, quotes = connect(cfg)
    if cfg.futures and not getattr(stream, "streams_futures", False):
        log(f"connection {cfg.source!r} doesn't stream futures; nothing to record")
        sys.exit(EXIT_NO_FUTURES)
    legs = [(c, cfg.expiration) for c in cfg.combos]
    # A connection whose futures run takes only the futures' own prints
    # (TradeStream.streams_futures_options, IBKR): no chains to load, each
    # leg empty, so only the futures themselves are subscribed. Unless no
    # other run records from it (--own-lines): its lines are then all
    # this run's, and the options are recorded too.
    # --stock-trades-only takes the same path for stocks: their own prints
    # only, while another connection records their options.
    stocks_only = getattr(cfg, "stock_trades_only", False) and not cfg.futures
    underlyings_only = stocks_only or (cfg.futures and not getattr(stream, "streams_futures_options", True)
                                       and not getattr(cfg, "own_lines", False))
    if underlyings_only:
        if stocks_only:
            log(f"{', '.join(c.symbol for c in cfg.combos)}: the stocks' own prints only; "
                "their options record from Recorder (options)")
        else:
            log(f"{', '.join(c.symbol for c in cfg.combos)}: the futures' own prints only; "
                f"{cfg.source!r} records their options only while no other run records options from it")
        loaded = (legs, {(c.root, cfg.expiration): [] for c in cfg.combos}, [])
    else:
        turn = await chain_turn(cfg, early_stop)
        if early_stop.is_set():
            if turn is not None:
                unlock(turn)
            log("stopped before recording began")
            return
        try:
            loaded = await load_chains(cfg, chains, legs, early_stop)
        finally:
            if turn is not None:
                unlock(turn)
    if loaded is None:
        return
    legs, options, missed = loaded
    until = datetime.fromtimestamp(cfg.until_ms / 1000, ET)
    listed = ", ".join(f"{len(opts)} {root} {exp}" for (root, exp), opts in list(options.items())[:8])
    if len(options) > 8:
        listed += f" and {sum(len(o) for o in list(options.values())[8:])} more over {len(options) - 8} expirations"
    log(f"contracts: {listed}; recording until {until:%H:%M} ET -> {cfg.db_path}")
    try:
        spots = await asyncio.to_thread(spot_quotes, quotes, {c.symbol for c, _ in legs})
    except Exception as err:  # noqa: BLE001 -- only needed if the list must be trimmed
        log(f"spot quote failed ({err}); a trimmed subscription will centre on each chain's median strike")
        spots = {}
    if early_stop.is_set():
        log("stopped before recording began")
        return
    rec = Recorder(cfg, legs, options, spots, stream=stream, chains=chains)
    rec.missed = missed
    rec.underlyings_only = underlyings_only
    # What one contract is worth, for the pusher's premiums: 50 x an E-mini.
    for sym in sorted({c.symbol for c, _ in legs}):
        try:
            terms = await asyncio.to_thread(chains.option_terms, sym) if hasattr(chains, "option_terms") else {}
        except Exception as err:  # noqa: BLE001 -- premiums only; a stock's 100 is the fallback
            log(f"{sym}: contract size lookup failed ({err}); premiums use 100")
            terms = {}
        rec.store.set_multiplier(sym, terms.get("multiplier", 100.0))
    # Hand the stop request over to the recorder from here on.
    rec.stop = early_stop
    # systemd stops a service with SIGTERM. Windows has no loop signal
    # handlers; Ctrl+C there cancels the task and run()'s finally still flushes.
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lambda s=sig: (log(f"stopping: {s.name}"), rec.stop.set()))
        except (NotImplementedError, RuntimeError):
            pass
    await rec.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(130)
