"""TOS RTD: quotes and option chains from thinkorswim, through the RTD
(RealTimeData) server it installs for Excel, `Tos.RTD`.

No keys: thinkorswim must be open and logged in on this PC, and it does the
talking to Schwab. Windows only. RTD can only read values; there is nothing in
it that could place an order. thinkorswim's license is for non-professional
use, so this connector is too.

thinkorswim's own notes on RTD (its thinkManual, "Real-Time Data (RTD)
Function"): Windows only; with thinkorswim installed for all users (in
Program Files) the program reading RTD must run as administrator; keep one
thinkorswim open, not several.

The COM interfaces and the way to receive TOS's callback come from pyrtdc
(github.com/tifoji/pyrtdc, MIT).

Quirks worth knowing before editing (measured 2026-10-11, a Sunday, against
thinkorswim on Windows 11; update rates during a session not yet measured):
  - RTD answers per (field, symbol) topic: ConnectData subscribes, TOS calls
    UpdateNotify when something changed, RefreshData collects
    [count, (topic ids, values)]. UpdateNotify arrives only through a plain
    Win32 message loop (MsgWaitForMultipleObjects + PeekMessage/
    DispatchMessage); comtypes.client.PumpEvents never delivered it.
  - Tos.RTD is an in-process DLL registered with no ThreadingModel, so COM
    runs it on the process's first single-threaded apartment. All COM work
    happens on one thread for the whole app (_RtdClient), which imports
    comtypes itself so that it is that apartment.
  - There is no list of expirations or strikes. A symbol that doesn't exist
    answers "N/A" on every field (EXPIRATION goes "N/A", "Dec 31, 1969",
    "N/A"), so both are found by asking: STRIKE is real only for a listed
    contract. TOS answers a symbol it hasn't fetched yet with "N/A" at once
    and the real value 0.6-1.1 s later (313 SPY strikes: 4 real at first, all
    101 listed by 1 s, none after in 25 s), so a batch counts as settled only
    once nothing new has arrived for SETTLE_QUIET_S. Symbols it already has
    answer real at once: 5,008 topics subscribed in 0.17 s, real in ~0.3 s.
    Futures options it hasn't been asked about take longer: 804 /MNQ series
    probes all "N/A" by 1.8 s, the 13 listed real at 3.4-3.6 s. So the
    probes for expirations and strikes wait PROBE_QUIET_S.
  - Symbols: the index is "SPX" ("$SPX" answers an old, wrong price).
    Options are ".SPXW261012C7810": root, YYMMDD, C/P, the strike with no
    padding and no trailing zeros (".SPY261012C670", 670.5 as "670.5").
    The SPX monthly (AM) is root SPX on the third Friday, the dailies SPXW.
  - CLOSE is the previous session's close (on a Sunday, Friday's: NET_CHANGE
    0, OPEN 0), so it is reported as prevclose.
  - VOLUME is "N/A" on a listed contract that hasn't traded: 0. IMPL_VOL is a
    string, "16.97%" (or "--"). GAMMA is per share, like the other vendors'.
    Neither is asked for any more (CHAIN_FIELDS): with GEX's "All" on SPX
    (10 expirations, ~4,400 contracts within 10%) they were two of seven
    fields on ~30,700 topics, and the ones that change on every tick. Kept
    now: 100 strikes per expiration (the setting), five fields, ~10,000.
  - Updates come in batches no closer than ~0.3 s (measured 2026-10-11 in
    the Sunday evening futures session: 132 UpdateNotify in 30 s; /ES bid and
    SPY's overnight bid changed every ~0.8 s at the median). Changes between
    batches are merged, so this is a picture every ~0.3 s, not every trade.
  - Futures need the exchange: "/ES:XCME" (front month) or "/ESZ26:XCME";
    "/ES" alone is all "N/A". The app says "/ES"; tos_underlying adds it.
    Treasuries are quoted in 32nds ("103'13"). Options on them likewise,
    "./E2AV26P7875:XCME", with a series code per expiration; IndexFutureOptions
    has the codes of /ES, /NQ, /RTY, /MES and /MNQ:
    E2AV26 is the 2nd Monday of Oct 2026. An expired series still answers,
    so a series counts as listed only when its DESCRIPTION ("/ESZ26:XCME
    1/50 12 OCT 26 (Monday) (Wk3) /E2AV26:XCME 7875 PUT") names the date
    asked for. The underlying differs by series: the PM options of 18 Dec
    2026 are on /ESH27, the AM quarterly the same day on /ESZ26; GEX takes
    each expiration's forward from put-call parity, so it follows. Measured
    2026-10-11 evening: 54 /ES expirations, 486 contracts on the nearest,
    and GEX from Black-76 within 1% of TOS's own gamma (2.95e9 vs 2.92e9).
"""

import logging
import math
import re
import threading
import time
from datetime import date, datetime

from core.sessions import is_future, now_et, session_date_of
from .base import Connector, ConnectorError, Field, OptionChains, Quotes
from .futures_options import (FUTURES_OPTIONS, candidate_expirations, occ, probe_strikes,
                              series_option, strike_grid, strike_text)

log = logging.getLogger("open-dashboard")

PROG_ID = "Tos.RTD"
# No GAMMA or IMPL_VOL: TOS recomputes both for every contract on every tick
# of the underlying, which made them most of the traffic, and GEX computes its
# own from the bid and ask (core/gex.py), as the Chain tab does its IV.
CHAIN_FIELDS = ("BID", "ASK", "LAST", "VOLUME", "OPEN_INT")
QUOTE_FIELDS = ("LAST", "CLOSE")
NOT_LISTED = "N/A"
_THIRTY_SECONDS_RE = re.compile(r"^(\d+)'(\d{2})(\d)?$")

# Option roots beyond the symbol itself: the index weeklies/dailies.
WEEKLY_ROOTS = {"SPX": "SPXW", "NDX": "NDXP", "RUT": "RUTW", "VIX": "VIXW"}

DEFAULT_STRIKES = "100"       # listed strikes kept per expiration, nearest the price
PROBE_RANGE_PCT = 10.0        # where to look for them, either side of the price
EXPIRATIONS_CACHE_S = 3600    # listed expirations change once a day
STRIKES_CACHE_S = 30 * 60     # re-ask which strikes are listed this often
IDLE_S = 60                   # topics nobody asked for in this long are dropped
SETTLE_QUIET_S = 2.5          # settled: nothing answered or turned real for this long
PROBE_QUIET_S = 5.0           # the same, asking which expirations and strikes exist
SETTLE_MAX_S = 15.0
RETRY_S = 2.0                 # wait this long before reconnecting to TOS
HEARTBEAT_S = 30.0
# TOS can stop calling UpdateNotify while its heartbeat still answers (seen
# 2026-10-15: the app's client heard nothing for 30 min while a fresh one got
# SPY in 0.6 s). So RefreshData is also asked every POLL_S without a notify,
# and topics left unanswered for STALL_S, with nothing arriving meanwhile,
# mean a stuck connection: drop it and reconnect.
POLL_S = 1.0
STALL_S = 20.0
PUMP_S = 0.05


def _num(v) -> float | None:
    """A finite float from TOS's value: a number, or a string like "1,234",
    "16.97%". "N/A", "--" and the like are None."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str):
        v = v.strip().replace(",", "").rstrip("%")
        m = _THIRTY_SECONDS_RE.match(v)
        if m:   # Treasuries: "103'13" is 103 13/32, "104'225" 104 22.5/32
            return int(m[1]) + (int(m[2]) + int(m[3] or 0) / 10) / 32
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _real(v) -> bool:
    return v is not None and v != NOT_LISTED and v != ""


# Futures need their exchange: "/ES:XCME" (front month), "/ESZ26:XCME"; "/ES"
# alone answers "N/A". Each of these answered 2026-10-11.
FUTURES_EXCHANGES = {
    "ES": "XCME", "MES": "XCME", "NQ": "XCME", "MNQ": "XCME", "RTY": "XCME", "M2K": "XCME",
    "6E": "XCME", "YM": "XCBT", "MYM": "XCBT", "ZB": "XCBT", "ZN": "XCBT",
    "CL": "XNYM", "NG": "XNYM", "GC": "XCEC", "SI": "XCEC", "VX": "XCBF",
}
_FUTURE_RE = re.compile(r"^/([A-Z0-9]+?)([FGHJKMNQUVXZ]\d{2})?$")


def tos_underlying(symbol: str) -> str:
    """The app's symbol as TOS knows it: '/ES' -> '/ES:XCME',
    '/ESZ26' -> '/ESZ26:XCME'; anything else unchanged."""
    m = _FUTURE_RE.match(symbol)
    if not m or m[1] not in FUTURES_EXCHANGES:
        return symbol
    return f"{symbol}:{FUTURES_EXCHANGES[m[1]]}"


_DESCRIPTION_DATE_RE = re.compile(r"^/\S+ 1/\d+ (\d{1,2} [A-Z]{3} \d{2})\b")


def futures_option_date(description) -> date | None:
    """The expiration in a futures option's DESCRIPTION,
    '/ESZ26:XCME 1/50 12 OCT 26 (Monday) (Wk3) /E2AV26:XCME 7875 PUT'."""
    m = _DESCRIPTION_DATE_RE.match(description) if isinstance(description, str) else None
    if not m:
        return None
    try:
        return datetime.strptime(m[1].title(), "%d %b %y").date()
    except ValueError:
        return None


def tos_option(root: str, expiration: str, right: str, strike: float) -> str:
    """('SPXW', '2026-10-12', 'C', 7810.0) -> '.SPXW261012C7810'."""
    return f".{root}{expiration[2:4]}{expiration[5:7]}{expiration[8:10]}{right}{strike_text(strike)}"


# -- the COM side ----------------------------------------------------------------

_com = None


def _com_types():
    """The RTD interfaces, made on first use: comtypes exists only on Windows,
    and must be imported on the RTD thread (see the module docstring)."""
    global _com
    if _com is not None:
        return _com
    logging.getLogger("comtypes").setLevel(logging.WARNING)   # its cache-folder chatter
    from ctypes import HRESULT, POINTER, c_int
    from ctypes.wintypes import VARIANT_BOOL

    import comtypes
    import comtypes.client
    from comtypes import COMMETHOD, GUID, COMObject, dispid
    from comtypes.automation import VARIANT, IDispatch, _midlSAFEARRAY

    class IRTDUpdateEvent(IDispatch):
        _case_insensitive_ = True
        _iid_ = GUID("{A43788C1-D91B-11D3-8F39-00C04F3651B8}")
        _idlflags_ = ["dual", "oleautomation"]
        _methods_ = [
            COMMETHOD([dispid(10)], HRESULT, "UpdateNotify"),
            COMMETHOD([dispid(11), "propget"], HRESULT, "HeartbeatInterval",
                      (["out", "retval"], POINTER(c_int), "plRetVal")),
            COMMETHOD([dispid(11), "propput"], HRESULT, "HeartbeatInterval",
                      (["in"], c_int, "plRetVal")),
            COMMETHOD([dispid(12)], HRESULT, "Disconnect"),
        ]

    class IRtdServer(IDispatch):
        _case_insensitive_ = True
        _iid_ = GUID("{EC0E6191-DB51-11D3-8F3E-00C04F3651B8}")
        _idlflags_ = ["dual", "oleautomation"]
        _methods_ = [
            COMMETHOD([dispid(10)], HRESULT, "ServerStart",
                      (["in"], POINTER(IRTDUpdateEvent), "CallbackObject"),
                      (["out", "retval"], POINTER(c_int), "pfRes")),
            COMMETHOD([dispid(11)], HRESULT, "ConnectData",
                      (["in"], c_int, "TopicID"),
                      (["in"], POINTER(_midlSAFEARRAY(VARIANT)), "Strings"),
                      (["in", "out"], POINTER(VARIANT_BOOL), "GetNewValues"),
                      (["out", "retval"], POINTER(VARIANT), "pvarOut")),
            COMMETHOD([dispid(12)], HRESULT, "RefreshData",
                      (["in", "out"], POINTER(c_int), "TopicCount"),
                      (["out", "retval"], POINTER(_midlSAFEARRAY(VARIANT)), "parrayOut")),
            COMMETHOD([dispid(13)], HRESULT, "DisconnectData", (["in"], c_int, "TopicID")),
            COMMETHOD([dispid(14)], HRESULT, "Heartbeat",
                      (["out", "retval"], POINTER(c_int), "pfRes")),
            COMMETHOD([dispid(15)], HRESULT, "ServerTerminate"),
        ]

    class Callback(COMObject):
        _com_interfaces_ = [IRTDUpdateEvent]

        def __init__(self, on_update, on_disconnect):
            super().__init__()
            self._on_update, self._on_disconnect = on_update, on_disconnect

        def UpdateNotify(self):
            self._on_update()

        def _get_HeartbeatInterval(self):
            return int(HEARTBEAT_S * 1000)

        def _set_HeartbeatInterval(self, value):
            pass

        def Disconnect(self):
            self._on_disconnect()

    _com = {"comtypes": comtypes, "client": comtypes.client, "IRtdServer": IRtdServer,
            "Callback": Callback, "VARIANT": VARIANT, "VARIANT_BOOL": VARIANT_BOOL}
    return _com


class _ComServer:
    """Tos.RTD, opened on the RTD thread. The fake in the tests has the same
    methods."""

    def __init__(self, on_update, on_disconnect):
        com = _com_types()
        self._com = com
        try:
            self._server = com["client"].CreateObject(PROG_ID, interface=com["IRtdServer"])
        except OSError as e:
            raise ConnectorError("thinkorswim's RTD server isn't installed on this PC "
                                 f"(install thinkorswim): {e}") from e
        self._callback = com["Callback"](on_update, on_disconnect)   # kept alive
        if self._server.ServerStart(self._callback) != 1:
            raise ConnectorError("thinkorswim's RTD server refused to start")

    def connect(self, tid: int, field: str, symbol: str):
        strings = (self._com["VARIANT"] * 2)()
        strings[0].value = field
        strings[1].value = symbol
        self._server.ConnectData(tid, strings, self._com["VARIANT_BOOL"](True))

    def refresh(self) -> list[tuple[int, object]]:
        count, data = self._server.RefreshData()
        if not count or not data:
            return []
        return list(zip(data[0], data[1]))

    def disconnect(self, tid: int):
        self._server.DisconnectData(tid)

    def heartbeat(self) -> int:
        return self._server.Heartbeat()

    def terminate(self):
        self._server.ServerTerminate()


def _pump_messages(seconds: float):
    """Wait up to `seconds` for a window message, then dispatch every waiting
    one: how TOS's UpdateNotify reaches us."""
    import ctypes
    from ctypes import byref, wintypes
    user32 = ctypes.windll.user32
    user32.MsgWaitForMultipleObjects(0, None, False, int(seconds * 1000), 0x04FF)  # QS_ALLINPUT
    msg = wintypes.MSG()
    while user32.PeekMessageW(byref(msg), None, 0, 0, 1):  # PM_REMOVE
        user32.TranslateMessage(byref(msg))
        user32.DispatchMessageW(byref(msg))


def _start_apartment():
    com = _com_types()
    com["comtypes"].CoInitializeEx(com["comtypes"].COINIT_APARTMENTTHREADED)


class _RtdClient:
    """The one connection to TOS's RTD server, and the thread that owns it.

    Callers ask for topics, (field, symbol), in named groups: watch() keeps a
    group subscribed and waits until its values have settled; a group nobody
    has watched for IDLE_S is dropped. The thread subscribes what the groups
    want, collects what TOS sends, and reconnects if TOS goes away."""

    def __init__(self, open_server=_ComServer, pump=_pump_messages, start=_start_apartment,
                 quiet_s=SETTLE_QUIET_S, max_s=SETTLE_MAX_S, retry_s=RETRY_S, idle_s=IDLE_S,
                 poll_s=POLL_S, stall_s=STALL_S):
        self._open_server, self._pump, self._start = open_server, pump, start
        self._quiet_s, self._max_s, self._retry_s, self._idle_s = quiet_s, max_s, retry_s, idle_s
        self._poll_s, self._stall_s = poll_s, stall_s
        self._cv = threading.Condition()
        self._thread = None
        self._groups: dict = {}          # name -> (frozenset of keys, last watched)
        self._waiting: dict = {}         # name -> callers in watch() for it now: never idle
        self._ids: dict = {}             # key -> topic id, while subscribed
        self._keys: dict = {}            # topic id -> key
        self._values: dict = {}          # key -> latest value
        self._answered_at: dict = {}     # key -> when TOS first answered it
        self._real_at: dict = {}         # key -> when it first had a real value
        self._asked_at: dict = {}        # key -> when it was subscribed
        self._last_refresh = 0.0
        self._last_data = 0.0            # when RefreshData last brought anything
        self._next_id = 1
        self._server = None
        self._error = ""
        self._retry_at = 0.0
        self._update = False
        self._lost = False
        self._last_heartbeat = 0.0
        self._closing = False

    # -- callers' side ------------------------------------------------------

    def watch(self, group, keys, need=(), quiet_s=None) -> dict:
        """Subscribe `keys` as `group` (replacing what it held) and return
        {key: value} once settled: every key answered, and none answered or
        turned real for quiet_s (or all are real, or all of `need`, keys
        known to exist). Raises ConnectorError when TOS can't be reached or
        answers nothing within max_s."""
        keys, need = frozenset(keys), frozenset(need)
        quiet_s = self._quiet_s if quiet_s is None else quiet_s
        with self._cv:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="tos-rtd", daemon=True)
                self._thread.start()
            start = time.monotonic()
            self._groups[group] = (keys, start)
            self._waiting[group] = self._waiting.get(group, 0) + 1
            self._cv.notify_all()
            try:
                return self._settle(group, keys, need, quiet_s, start)
            finally:
                self._waiting[group] -= 1
                if not self._waiting[group]:
                    del self._waiting[group]

    def _settle(self, group, keys, need, quiet_s, start) -> dict:
        """watch()'s wait, under the lock."""
        while True:
            now = time.monotonic()
            if self._server is None and self._error and now < self._retry_at:
                raise ConnectorError(self._error)
            answered = [self._answered_at[k] for k in keys if k in self._answered_at]
            if len(answered) == len(keys):
                reals = [self._real_at[k] for k in keys if k in self._real_at]
                if len(reals) == len(keys) or now - max([0.0, *answered, *reals]) >= quiet_s:
                    break
                if need and all(k in self._real_at for k in need):
                    break
            if now - start >= self._max_s:
                if not answered and keys:
                    raise ConnectorError("thinkorswim didn't answer: is it open and logged in?")
                break
            self._cv.wait(0.1)
        self._groups[group] = (keys, time.monotonic())
        return {k: self._values.get(k) for k in keys}

    def release(self, group):
        with self._cv:
            self._groups.pop(group, None)

    def _close(self):
        """Stop the thread and let go of TOS (tests; the app's lasts)."""
        with self._cv:
            self._closing = True
            thread = self._thread
        if thread is not None:
            thread.join(5)

    # -- the RTD thread -----------------------------------------------------------

    def _on_update(self):
        self._update = True

    def _on_disconnect(self):
        self._lost = True

    def _run(self):
        try:
            self._start()
        except Exception as e:  # noqa: BLE001 -- no comtypes, not Windows
            with self._cv:
                self._error = f"TOS RTD needs Windows and comtypes: {e}"
                self._retry_at = float("inf")
                self._thread = None
                self._cv.notify_all()
            return
        while True:
            self._pump(PUMP_S)
            with self._cv:
                if self._closing:
                    self._drop("")
                    self._thread = None
                    return
                try:
                    self._step(time.monotonic())
                except Exception as e:  # noqa: BLE001 -- COM errors: TOS closed or restarted
                    self._drop(f"thinkorswim's RTD connection was lost ({type(e).__name__}: {e})")
                self._cv.notify_all()

    def _step(self, now):
        for name, (_, used) in list(self._groups.items()):
            # A group someone is still waiting on isn't idle, however long
            # TOS takes: dropping it would unsubscribe the topics it waits for.
            if name not in self._waiting and now - used > self._idle_s:
                del self._groups[name]
        want = set().union(*(keys for keys, _ in self._groups.values()))
        if self._server is None:
            if want and now >= self._retry_at:
                self._connect(now)
            return
        if self._lost:
            self._drop("thinkorswim closed its RTD connection")
            return
        for key in [k for k in self._ids if k not in want]:
            tid = self._ids.pop(key)
            self._keys.pop(tid, None)
            self._values.pop(key, None)
            self._answered_at.pop(key, None)
            self._real_at.pop(key, None)
            self._asked_at.pop(key, None)
            self._server.disconnect(tid)
        for key in want - self._ids.keys():
            tid, self._next_id = self._next_id, self._next_id + 1
            self._ids[key], self._keys[tid] = tid, key
            self._asked_at[key] = now
            self._server.connect(tid, *key)
        if self._update or now - self._last_refresh >= self._poll_s:
            self._update = False
            self._last_refresh = now
            data = self._server.refresh()
            if data:
                self._last_data = now
            for tid, value in data:
                key = self._keys.get(tid)
                if key is not None:
                    self._values[key] = value
                    self._answered_at.setdefault(key, now)
                    if _real(value):
                        self._real_at.setdefault(key, now)
        if now - self._last_heartbeat >= HEARTBEAT_S:
            self._last_heartbeat = now
            if self._server.heartbeat() != 1:
                self._drop("thinkorswim's RTD server stopped answering its heartbeat")
                return
        waiting = [t for k, t in self._asked_at.items() if k not in self._answered_at]
        if waiting and now - max(min(waiting), self._last_data) > self._stall_s:
            self._drop("thinkorswim stopped sending updates")

    def _connect(self, now):
        try:
            self._server = self._open_server(self._on_update, self._on_disconnect)
        except Exception as e:  # noqa: BLE001
            self._error = str(e) if isinstance(e, ConnectorError) else \
                f"can't reach thinkorswim's RTD server ({type(e).__name__}: {e})"
            self._retry_at = now + self._retry_s
            log.warning("TOS RTD: %s", self._error)
            return
        self._error, self._lost, self._update = "", False, False
        self._last_heartbeat = self._last_refresh = self._last_data = now
        log.info("TOS RTD: connected")

    def _drop(self, why: str):
        """Forget the server and every subscription; the next step
        reconnects and subscribes what the groups still want."""
        if why:
            log.warning("TOS RTD: %s", why)
        server, self._server = self._server, None
        if server is not None:
            try:
                server.terminate()
            except Exception:  # noqa: BLE001 -- already gone
                pass
        self._ids.clear()
        self._keys.clear()
        self._values.clear()
        self._answered_at.clear()
        self._real_at.clear()
        self._asked_at.clear()
        self._error, self._retry_at = why, time.monotonic() + self._retry_s


_shared = None
_shared_lock = threading.Lock()


def _shared_client() -> _RtdClient:
    """One RTD connection for the whole app, whichever connection objects
    use it (the Test button builds its own)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = _RtdClient()
        return _shared


# -- the connector -------------------------------------------------------------------

class TosRtdConnector(Connector, Quotes, OptionChains):
    name = "tos_rtd"
    title = "TOS RTD"
    futures_capabilities = frozenset({"quotes", "option_chains"})
    platforms = ("win32",)
    platforms_label = "Windows only"
    notes = ("Reads thinkorswim running on this PC, 100 strikes an expiration unless set otherwise "
             "below: asking for many more makes thinkorswim fall behind.",)
    website = "https://www.schwab.com/trading/thinkorswim"
    fields = (
        Field("strikes", "Strikes per expiration, nearest the price", default=DEFAULT_STRIKES),
    )

    def __init__(self, settings: dict, client: _RtdClient | None = None):
        try:
            self._strikes = int(settings.get("strikes") or DEFAULT_STRIKES)
        except ValueError:
            raise ValueError("TOS RTD strikes must be a whole number, like 100") from None
        if not 10 <= self._strikes <= 500:
            raise ValueError("TOS RTD strikes must be between 10 and 500")
        self._client = client
        self._lock = threading.Lock()
        self._listed: dict = {}    # symbol -> (day, when, {expiration: {root: series}})
        self._contracts: dict = {}  # (symbol, expiration) -> (when, [(root, strike)])

    def _rtd(self) -> _RtdClient:
        return self._client or _shared_client()

    def _group(self, *what):
        return (id(self), *what)

    def _probe_quiet(self) -> float:
        """PROBE_QUIET_S, or a test client's own (shorter) quiet."""
        return PROBE_QUIET_S if self._client is None else self._client._quiet_s

    def check(self) -> str:
        q = self.quote("SPY")
        return f"SPY last {q['last'] if q['last'] is not None else q['prevclose']}, from thinkorswim"

    # -- quotes ---------------------------------------------------------------

    def quote(self, symbol: str) -> dict:
        tos = tos_underlying(symbol)
        v = self._rtd().watch(self._group("quote", tos), [(f, tos) for f in QUOTE_FIELDS])
        last, prev = _num(v[("LAST", tos)]), _num(v[("CLOSE", tos)])
        if last is None and prev is None:
            raise ConnectorError(f"no thinkorswim quote for {symbol}")
        return {"last": last, "close": None, "prevclose": prev}

    def _spot(self, symbol: str) -> float:
        q = self.quote(symbol)
        return q["last"] or q["prevclose"]

    # -- option chains ----------------------------------------------------------

    def option_terms(self, symbol: str) -> dict:
        spec = FUTURES_OPTIONS.get(symbol)
        if spec:
            return {"multiplier": spec.multiplier, "futures": True}
        return super().option_terms(symbol)

    def _roots(self, symbol: str) -> list[str]:
        if symbol in FUTURES_OPTIONS:
            return list(FUTURES_OPTIONS[symbol].roots)
        return [WEEKLY_ROOTS[symbol], symbol] if symbol in WEEKLY_ROOTS else [symbol]

    def _candidates(self, symbol: str, today: date, spot: float) -> dict:
        """{(field, TOS symbol): [(expiration, root, series)]}: what to ask to
        learn which expirations are listed, and what each answer would prove.
        One symbol can stand for two dates (a Friday's series moved to the
        Thursday: IndexFutureOptions). A series is the (prefix, suffix) its
        contracts' TOS symbols are built from (series_option)."""
        probes: dict = {}
        if symbol in FUTURES_OPTIONS:
            spec = FUTURES_OPTIONS[symbol]
            strikes = [k for k in probe_strikes(spot) if k % spec.step == 0]
            for exp in candidate_expirations(today):
                for root, code in spec.series(date.fromisoformat(exp)):
                    series = (f"./{code}", f":{spec.exchange}")
                    for k in strikes:
                        probes.setdefault(("DESCRIPTION", series_option(series, "C", k)), []).append(
                            (exp, root, series))
            return probes
        if symbol.startswith("/"):
            return {}   # a future whose options aren't known here (yet)
        for root in self._roots(symbol):
            for exp in candidate_expirations(today):
                series = (f".{root}{exp[2:4]}{exp[5:7]}{exp[8:10]}", "")
                for k in probe_strikes(spot):
                    probes.setdefault(("STRIKE", series_option(series, "C", k)), []).append(
                        (exp, root, series))
        return probes

    @staticmethod
    def _proves(field: str, value, expiration: str) -> bool:
        if field != "DESCRIPTION":
            return _real(value)
        # A futures option's description names its own date, which must be
        # the one asked for: an expired series still answers.
        listed = futures_option_date(value)
        return listed is not None and listed.isoformat() == expiration

    def _expirations_by_root(self, symbol: str) -> dict[str, dict]:
        """{expiration: {root: series}}, found by asking for a few round
        strikes on every date an expiration might fall on. For a future,
        from its session's date: after 18:00 ET, tomorrow's."""
        today = date.fromisoformat(session_date_of(now_et(), futures=True)) if is_future(symbol) \
            else now_et().date()
        with self._lock:
            hit = self._listed.get(symbol)
            if hit and hit[0] == today and time.time() - hit[1] < EXPIRATIONS_CACHE_S:
                return hit[2]
            probes = self._candidates(symbol, today, self._spot(symbol))
            group = self._group("expirations", symbol)
            try:
                values = self._rtd().watch(group, probes, quiet_s=self._probe_quiet())
            finally:
                self._rtd().release(group)
            listed: dict[str, dict] = {}
            for key, candidates in probes.items():
                for exp, root, series in candidates:
                    if not self._proves(key[0], values.get(key), exp):
                        continue
                    # One series per root and date: the first candidate that
                    # proved it (an end-of-month before a Friday weekly).
                    listed.setdefault(exp, {}).setdefault(root, series)
            listed = dict(sorted(listed.items()))
            self._listed[symbol] = (today, time.time(), listed)
            return listed

    def option_roots(self, symbol: str) -> list[str]:
        listed = self._expirations_by_root(symbol)
        roots = [r for r in self._roots(symbol) if any(r in rs for rs in listed.values())]
        if not roots:
            raise ConnectorError(f"no thinkorswim options for {symbol}")
        return roots

    def expirations(self, symbol: str) -> list[str]:
        return list(self._expirations_by_root(symbol))

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        listed = self._expirations_by_root(symbol)
        return {root: [e for e, series in listed.items() if root in series]
                for root in self.option_roots(symbol)}

    def _listed_contracts(self, symbol: str, expiration: str, series: dict) -> list[tuple]:
        """[(root, strike)]: each root's `strikes` listed strikes nearest the
        price, found within PROBE_RANGE_PCT and asked for again every
        STRIKES_CACHE_S. Only STRIKE is asked, and let go at once."""
        key = (symbol, expiration)
        hit = self._contracts.get(key)
        if hit and time.time() - hit[0] < STRIKES_CACHE_S:
            return hit[1]
        spot = self._spot(symbol)
        grid = strike_grid(spot, PROBE_RANGE_PCT)
        probes = {("STRIKE", series_option(s, "C", k)): (r, k) for r, s in series.items() for k in grid}
        group = self._group("strikes", symbol, expiration)
        try:
            values = self._rtd().watch(group, probes, quiet_s=self._probe_quiet())
        finally:
            self._rtd().release(group)
        listed = [rk for p, rk in probes.items() if _real(values.get(p))]
        found = []
        for root in series:
            near = sorted((k for r, k in listed if r == root), key=lambda k: abs(k - spot))
            found += [(root, k) for k in near[:self._strikes]]
        found.sort()
        self._contracts[key] = (time.time(), found)
        return found

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        series = self._expirations_by_root(symbol).get(expiration)
        if not series:
            return []
        contracts = self._listed_contracts(symbol, expiration, series)
        if not contracts:
            return []
        syms = {(root, k, right): series_option(series[root], right, k)
                for root, k in contracts for right in "CP"}
        # Every contract here is listed, so once each has a real bid the rest
        # has come with it; what is still "N/A" (volume, last) has none.
        v = self._rtd().watch(self._group("chain", symbol, expiration),
                              [(f, s) for s in syms.values() for f in CHAIN_FIELDS],
                              need=[("BID", s) for s in syms.values()])
        out = []
        for (root, k, right), s in syms.items():
            def num(field):
                return _num(v.get((field, s)))
            out.append({
                "symbol": occ(root, expiration, right, k),
                "root": root,
                "expiration": expiration,
                "strike": float(k),
                "right": "call" if right == "C" else "put",
                "bid": max(num("BID") or 0.0, 0.0),
                "ask": max(num("ASK") or 0.0, 0.0),
                "last": num("LAST"),
                "volume": max(int(num("VOLUME") or 0), 0),
                "open_interest": max(int(num("OPEN_INT") or 0), 0),
                "vendor_gamma": None,   # not asked for: see CHAIN_FIELDS
                "vendor_iv": None,
            })
        return out
