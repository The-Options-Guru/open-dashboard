"""IBKR: quotes, option chains, bars and time & sales from Interactive
Brokers, through IB Gateway (or Trader Workstation) running and logged in on
this PC.

No keys: the member logs in to IB Gateway with their own IBKR username and
2FA, and this connects to it on 127.0.0.1 (the TWS API). Nothing here can
trade: it connects read-only, IB Gateway's "Read-Only API" setting refuses
orders from any app, and no capability places one. The library is ib_async
(BSD), the maintained successor of ib_insync; it speaks the TWS API's socket
protocol itself, so IBKR's own API package isn't needed.

Built 2026-10-24 from IBKR's API documentation and ib_async's source, with no
IBKR login to measure against: everything below is what the documentation
says, and still needs checking against a real IB Gateway (paper login first).

What IBKR does that others don't:
  - Market data is the member's own IBKR subscriptions. US options need OPRA,
    SPX's index value the CBOE index data. Market data type 4 is asked for:
    live where subscribed, 15-minute delayed where not, and the last values
    ("frozen") while the market is closed. A paper login gets live data only
    when the live account shares it (IBKR's Client Portal, Settings).
  - At most ~100 contracts stream at once ("market data lines"; more with a
    big account or IBKR's quote booster packs). So a chain is read in
    batches: subscribe up to `lines` contracts, wait until each has a bid, an
    ask and its open interest (generic tick 101), or nothing changed for
    SETTLE_QUIET_S, then cancel and do the next. One batch at a time across
    the whole app, so two pages can't go over the limit together. When a
    batch has room for more than one expiration, the next expirations ride
    along in it (_ride_along) and GEX reads that many more (max_expirations).
  - IBKR's other allowances follow `account_lines` (IBKR's table, 2026-11-30):
    tick-by-tick streams about 5 per 100 lines (_tick_by_tick_streams; the
    stock quotes for order flow's side), order books 1 per 100 lines, at
    least 3 (_depth_streams; server/book_job.py).
  - There is no OCC symbol to ask for. reqSecDefOptParams gives each trading
    class (the root: SPX and SPXW) with its expirations, and one
    reqContractDetails per root and expiration lists every strike and right.
    Both are cached.
  - One live session per IBKR username: logging in to the mobile app or TWS
    elsewhere with the same username takes the market data away (error
    10197). Members avoid it with a second username for the API.
  - IB Gateway restarts once a day (or logs out, without "auto restart");
    the connection then drops and the next call reconnects.
  - Options on futures (/ES, /NQ, /RTY, /MES, /MNQ): reqSecDefOptParams on
    each of the two nearest futures lists their trading classes (E2A, EW4,
    ES...). The quarterly class is root `product`, every other one
    `product`+"W", as connectors/futures_options.py names them for the other
    connectors; of two on one date the earlier in its day list is kept.
  - Bars: reqHistoricalData, TRADES, regular hours only, timestamps asked
    for in UTC (formatDate 2) so they don't depend on the timezone IB
    Gateway was logged in with. Long intraday lookbacks go in chunks
    (BAR_CHUNK_DAYS), as IBKR limits how much one request may cover.

Time & sales (the recorder's trade_stream), added 2026-10-26, also unmeasured:
  - IBKR's own tick-by-tick time & sales allows only a few streams per
    account (about 5 per 100 market data lines, by IBKR's table), so options
    don't use it. Instead each recorded contract is an ordinary market
    data line with generic tick 233, RTVolume: every update carries the
    print's price, size and exchange time in milliseconds, and the line's bid
    and ask at that moment are stamped on it. IBKR samples market data (about
    every 100 ms for options, 250 ms for stocks, by its documentation), so
    two prints close together may arrive as one; whether options send
    RTVolume at all is the first thing to check.
  - The lines are split by the member (the fields): `tns_lines` held all day
    by the stream, `recording_lines` for the dashboard's chain batches while
    the recorder streams, `recorder_lines` for the recorder's own chain reads
    (its 15-minute refresh and open interest), all three within
    `account_lines`. Outside recording the dashboard batches by `lines` as
    before. The dashboard knows the recorder is streaming by a file the
    stream touches every HEARTBEAT_S (_heartbeat_path), since the recorder is
    another process and IBKR reports no line count. The stream waits
    STREAM_START_WAIT_S before subscribing, so a batch the dashboard started
    just before is done first.
  - The recorder is another process, and IB Gateway refuses a client ID
    already connected, so it uses the next ones: client ID + 1 for its chain
    reads, + 2 for the stream (+ 3 and + 4 for a futures run). The stream
    has a connection of its own because one connection keeps one ticker per
    contract: a chain read cancelling a contract would cancel the stream's.
  - Underlyings: a stock's RTVolume gives its price at each print, an
    index's (SPX) last price is stamped when it changes. Futures aren't
    streamed.
  - It's a second choice (Connector.second_choice): it serves trade_stream
    only when no other connection offers it, or when picked for it.
"""

import asyncio
import logging
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from core.sessions import ET, in_extended_session, is_future, now_et
from .base import (Bars, Connector, ConnectorError, Field, OptionChains, Quotes, StreamSession,
                   TradeStream)
from .futures_options import FUTURES_OPTIONS, occ

log = logging.getLogger("open-dashboard")

DEFAULT_PORT = "4001"          # IB Gateway, live login
DEFAULT_CLIENT_ID = "47"       # anything another app on the same IB Gateway doesn't use
DEFAULT_STRIKES = "45"         # strikes kept per root and expiration, nearest the price:
                               # 45 x call and put = 90, one batch of DEFAULT_LINES
DEFAULT_LINES = "90"           # contracts streamed at once; IBKR's usual limit is 100
DEFAULT_ACCOUNT_LINES = "100"  # IBKR's market data lines without boosters or big commissions
DEFAULT_TNS_LINES = "80"       # held all day by the recorder's stream (module docstring)
DEFAULT_RECORDING_LINES = "15" # the dashboard's chain batches while the recorder streams
DEFAULT_RECORDER_LINES = "5"   # the recorder's own chain reads
TNS_TICKS = "233"              # RTVolume: each print's price, size and time
# The recorder's client IDs, past the connection's own: (chain reads, stream),
# by which recorder it is (recorder/config.py sets OPEN_DASHBOARD_RECORDER).
RECORDER_CLIENT_OFFSETS = {"stocks": (1, 2), "futures": (3, 4)}
HEARTBEAT_S = 10.0             # the stream touches its file this often...
HEARTBEAT_STALE_S = 30.0       # ...and the dashboard counts it streaming this long after
MARKET_DATA_TYPE = 4           # live where subscribed, else delayed; frozen when closed
OPTION_TICKS = "101"           # open interest
CONNECT_TIMEOUT_S = 6.0
RETRY_S = 5.0                  # after a failed connect, report it this long before trying again
POLL_S = 0.1
SETTLE_QUIET_S = 1.0           # a batch is done when nothing changed for this long...
SETTLE_MAX_S = 6.0             # ...or at the latest after this
STREAM_START_WAIT_S = SETTLE_MAX_S + 1   # a dashboard batch in flight ends within this
OTHER_EVERY_S = 1.0            # quote updates count as stream traffic at most this often
REQUEST_TIMEOUT_S = 30.0
QUOTE_CACHE_S = 2.0
CHAIN_CACHE_S = 10.0           # one chain read serves pages asking within this
LISTING_CACHE_S = 3600         # expirations and trading classes change once a day
CONTRACTS_CACHE_S = 6 * 3600   # an expiration's strikes rarely change within a day
MIN_CLASS_STRIKES = 10         # fewer is a one-off listing (2SPY, B1SPY), left out
# One chain read at a time per IB Gateway, waited for here rather than in
# Gateway: callers side by side (a GEX refresh's five workers, the open
# interest keeper, background readings, the Chain tab) piled their requests
# into Gateway, each timed out while queued there, and the retries kept it at
# 500%+ CPU with its memory full (PC and Mint, 2026-11-24). The wait is
# outside any request's timeout; this long without a turn is an error.
CHAIN_TURN_WAIT_S = 180.0
# GEX expirations: 4 for each expiration one chain batch holds (IbkrConnector.
# max_expirations), up to core/snapshot.py's MAX_EXPIRATIONS.
BASE_EXPIRATIONS = 4
MAX_GEX_EXPIRATIONS = 10
# Tick-by-tick streams a stock recorder leaves free for the futures recorder
# (another process on the same account), when choosing how many stocks get
# tick-by-tick quotes (_IbkrStream._resubscribe): a future's prints and its
# quote.
TBT_RESERVE = 2
_turns: dict = {}
_turns_lock = threading.Lock()


def _chain_turn(host: str, port: int) -> threading.Semaphore:
    with _turns_lock:
        return _turns.setdefault((host, port), threading.Semaphore(1))
FUTURE_CACHE_S = 3600

INDICES = {"SPX": "CBOE", "XSP": "CBOE", "VIX": "CBOE", "NDX": "NASDAQ", "RUT": "RUSSELL",
           "DJX": "CBOE"}
FUTURES_EXCHANGES = {
    "ES": "CME", "MES": "CME", "NQ": "CME", "MNQ": "CME", "RTY": "CME", "M2K": "CME",
    "YM": "CBOT", "MYM": "CBOT", "ZB": "CBOT", "ZN": "CBOT", "ZF": "CBOT", "ZT": "CBOT",
    "CL": "NYMEX", "NG": "NYMEX", "GC": "COMEX", "SI": "COMEX", "VX": "CFE",
}

BAR_SIZES = {"1min": "1 min", "5min": "5 mins", "15min": "15 mins", "30min": "30 mins",
             "daily": "1 day"}
BAR_CHUNK_DAYS = {"1min": 7, "5min": 30, "15min": 60, "30min": 60}

# Error codes that are news, not failure: data farms connecting, "displaying
# delayed data", part of a request not subscribed (the rest still comes).
_INFO_CODES = {10167, 10090, 300}
_NO_SUBSCRIPTION = {354, 10089, 10091, 10168, 10186, 10187}
_LOST = {502, 504, 1100, 1300}


def _is_info(code: int) -> bool:
    return code in _INFO_CODES or 2100 <= code < 2200


def explain(code: int, message: str) -> str:
    """An IBKR error code as something the member can act on."""
    if code in _NO_SUBSCRIPTION:
        return (f"IBKR says this account has no market data subscription for it ({message}). "
                "Subscriptions are in IBKR's Client Portal, Settings, Market Data Subscriptions")
    if code == 10197:
        return ("IBKR sent the market data to another login with this username (the mobile app, "
                "or TWS elsewhere). Log out there, or make a second IBKR username for the API")
    if code == 101:
        return ("IBKR's limit on market data lines was reached: lower this connection's lines "
                "settings, or close what else uses them (a TWS watchlist or chain)")
    if code == 326:
        return "another app is connected to IB Gateway with this client ID: pick another number"
    if code == 200:
        return f"IBKR has no such contract ({message})"
    if code in _LOST:
        return f"IB Gateway lost its connection to IBKR ({message})"
    if code == 162:
        return f"IBKR refused the history request ({message})"
    return f"IBKR error {code}: {message}"


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _ymd(iso: str) -> str:
    return iso.replace("-", "")


def _iso(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"


def ticker_values(t) -> dict:
    """The fields read off an ib_async Ticker, None where IBKR sent nothing."""
    greeks = getattr(t, "modelGreeks", None)
    call_oi, put_oi = _num(t.callOpenInterest), _num(t.putOpenInterest)
    return {
        "bid": _num(t.bid), "ask": _num(t.ask), "last": _num(t.last), "close": _num(t.close),
        "volume": _num(t.volume), "call_oi": call_oi, "put_oi": put_oi,
        "oi": call_oi if call_oi is not None else put_oi,
        "gamma": _num(greeks.gamma) if greeks else None,
        "iv": _num(greeks.impliedVol) if greeks else None,
        "type": getattr(t, "marketDataType", None),
    }


def _has_data(row: dict) -> bool:
    return any(v is not None for k, v in row.items() if k != "type")


# -- the IB Gateway side ---------------------------------------------------------

class _Loop:
    """One thread running one asyncio loop for every IB Gateway connection.
    ib_async keeps a process-wide event loop (util.getLoop is cached), so all
    of its work has to happen on this one."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop = None

    def _start(self):
        with self._lock:
            if self._loop is not None:
                return self._loop
            ready = threading.Event()

            def run():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                ready.set()
                loop.run_forever()

            threading.Thread(target=run, name="ibkr", daemon=True).start()
            ready.wait()
            asyncio.run_coroutine_threadsafe(self._adopt(), self._loop).result(5)
            return self._loop

    @staticmethod
    async def _adopt():
        from ib_async import util
        util.getLoop.cache_clear()
        util.getLoop()   # caches this loop as ib_async's

    def submit(self, coro):
        """Start `coro` on the ibkr thread; a concurrent future of its result."""
        return asyncio.run_coroutine_threadsafe(coro, self._start())

    def run(self, coro, timeout: float):
        future = self.submit(coro)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise ConnectorError("IB Gateway took too long to answer") from None


_loop = _Loop()


def _make_ib():
    import ib_async
    logging.getLogger("ib_async").setLevel(logging.CRITICAL)   # its errors are reported here
    ib = ib_async.IB()
    ib.RaiseRequestErrors = True
    return ib


class _Gateway:
    """One connection to IB Gateway (host, port, client ID), shared by every
    connection object using it, made on first use and again after it drops.
    Calls are synchronous; the work runs on the ibkr thread. The fake in the
    tests has the same public methods."""

    def __init__(self, host: str, port: int, client_id: int, make_ib=_make_ib, loop=None,
                 quiet_s=SETTLE_QUIET_S, max_s=SETTLE_MAX_S, retry_s=RETRY_S):
        self.host, self.port, self.client_id = host, port, client_id
        self._make_ib, self._loop = make_ib, loop or _loop
        self._quiet_s, self._max_s, self._retry_s = quiet_s, max_s, retry_s
        self._ib = None
        self._error, self._retry_at = "", 0.0
        self._connect_lock = None    # asyncio locks, made on the loop
        self._lines_lock = None

    def _run(self, coro, timeout=REQUEST_TIMEOUT_S):
        return self._loop.run(coro, timeout)

    async def _connected(self):
        if self._connect_lock is None:
            self._connect_lock, self._lines_lock = asyncio.Lock(), asyncio.Lock()
        async with self._connect_lock:
            if self._ib is not None and self._ib.isConnected():
                return self._ib
            if time.monotonic() < self._retry_at:
                raise ConnectorError(self._error)
            from ib_async.ib import StartupFetchNONE
            ib, codes = self._make_ib(), []

            def on_error(req_id, code, message, contract=None):
                codes.append(code)
            ib.errorEvent += on_error
            try:
                await ib.connectAsync(self.host, self.port, clientId=self.client_id,
                                      timeout=CONNECT_TIMEOUT_S, readonly=True,
                                      fetchFields=StartupFetchNONE)
                ib.reqMarketDataType(MARKET_DATA_TYPE)
            except Exception as e:  # noqa: BLE001 -- refused, timed out, dropped
                ib.disconnect()
                where = f"IB Gateway (or TWS) on port {self.port}"
                if 326 in codes:
                    self._error = explain(326, "")
                elif isinstance(e, ConnectionRefusedError):
                    self._error = (f"can't reach {where}: is it running and logged in, with the "
                                   "right port chosen here (4001 live, 4002 paper; TWS 7496, 7497)?")
                else:
                    self._error = (f"{where} didn't let this app connect ({type(e).__name__}): "
                                   "check its API settings (Enable ActiveX and Socket Clients in "
                                   "TWS; 127.0.0.1 a trusted IP) and that it's logged in")
                self._retry_at = time.monotonic() + self._retry_s
                log.warning("IBKR: %s", self._error)
                raise ConnectorError(self._error) from None
            finally:
                ib.errorEvent -= on_error
            self._ib, self._error = ib, ""
            log.info("IBKR: connected to port %s as client %s", self.port, self.client_id)
            return ib

    async def _request(self, make):
        ib = await self._connected()
        from ib_async import RequestError
        try:
            return await asyncio.wait_for(make(ib), REQUEST_TIMEOUT_S - 5)
        except RequestError as e:
            if e.code == 200:
                return []
            raise ConnectorError(explain(e.code, e.message)) from None
        # Before OSError: since Python 3.11 a timeout is an OSError, and was
        # reported as "connection was lost ()" (Mint, 2026-11-24).
        except (asyncio.TimeoutError, TimeoutError):
            raise ConnectorError("IB Gateway didn't answer in time: it may be busy (other programs "
                                 "streaming through it, a full order book) or short of memory") from None
        except (ConnectionError, OSError) as e:
            raise ConnectorError(f"IB Gateway's connection was lost ({e or type(e).__name__})") from None

    def details(self, contract) -> list:
        """reqContractDetails: [] when IBKR has no such contract."""
        return self._run(self._request(lambda ib: ib.reqContractDetailsAsync(contract)))

    def option_params(self, symbol: str, fut_exchange: str, sec_type: str, con_id: int) -> list:
        """reqSecDefOptParams: one OptionChain per exchange and trading class."""
        return self._run(self._request(
            lambda ib: ib.reqSecDefOptParamsAsync(symbol, fut_exchange, sec_type, con_id)))

    def history(self, contract, end, duration: str, bar_size: str, what: str,
                rth: bool = True) -> list:
        """reqHistoricalData, regular hours unless not `rth`, times in UTC."""
        return self._run(self._request(lambda ib: ib.reqHistoricalDataAsync(
            contract, end, duration, bar_size, what, rth, formatDate=2, timeout=0)))

    def snapshot(self, contracts: list, generic: str = "", need=("bid", "ask")) -> list:
        """ticker_values() of each contract, read by subscribing all of them
        at once until settled, then cancelling (the module docstring); None
        for one IBKR refused. Raises ConnectorError when it refused them all."""
        return self._run(self._snapshot(contracts, generic, need),
                         self._max_s + CONNECT_TIMEOUT_S + 10)

    async def _snapshot(self, contracts, generic, need):
        ib = await self._connected()
        loop = asyncio.get_running_loop()
        async with self._lines_lock:
            # IBKR's refusals, by the contract object reqMktData was given
            # (ib_async passes that same object to errorEvent).
            refused: dict[int, tuple] = {}

            def on_error(req_id, code, message, contract=None):
                if contract is not None and not _is_info(code):
                    refused[id(contract)] = (code, message)
            ib.errorEvent += on_error
            try:
                tickers = [ib.reqMktData(c, generic) for c in contracts]
                start = changed = loop.time()
                prev = rows = None
                while True:
                    await asyncio.sleep(POLL_S)
                    if not ib.isConnected():
                        raise ConnectorError("IB Gateway's connection was lost")
                    rows = [ticker_values(t) for t in tickers]
                    now = loop.time()
                    if rows != prev:
                        prev, changed = rows, now
                    waiting = [r for c, r in zip(contracts, rows)
                               if id(c) not in refused and any(r[k] is None for k in need)]
                    if not waiting or now - start >= self._max_s:
                        break
                    if any(_has_data(r) for r in rows) and now - changed >= self._quiet_s:
                        break
            finally:
                for c in contracts:
                    try:
                        ib.cancelMktData(c)
                    except Exception:  # noqa: BLE001 -- already gone with the connection
                        pass
                ib.errorEvent -= on_error
        out = [None if id(c) in refused and not _has_data(r) else r for c, r in zip(contracts, rows)]
        if contracts and refused and all(r is None for r in out):
            code, message = next(iter(refused.values()))
            raise ConnectorError(explain(code, message))
        return out


_gateways: dict = {}
_gateways_lock = threading.Lock()


def _shared_gateway(host: str, port: int, client_id: int) -> _Gateway:
    """One connection per IB Gateway and client ID for the whole app: the
    Test button's connector uses the same one, as IB Gateway refuses a
    second connection with a client ID already in use."""
    with _gateways_lock:
        key = (host, port, client_id)
        if key not in _gateways:
            _gateways[key] = _Gateway(host, port, client_id)
        return _gateways[key]


# -- the connector -----------------------------------------------------------------

def _whole(settings, key, default, lo, hi, what) -> int:
    try:
        n = int(str(settings.get(key) or default).strip())
    except ValueError:
        raise ValueError(f"IBKR {what} must be a whole number") from None
    if not lo <= n <= hi:
        raise ValueError(f"IBKR {what} must be between {lo} and {hi}")
    return n


def _heartbeat_path(host: str, port: int) -> Path:
    """The file the recorder's stream touches while it holds its lines, one
    per IB Gateway (module docstring)."""
    from core.paths import PATHS
    return PATHS.user / "data" / f"ibkr-streaming-{re.sub(r'[^A-Za-z0-9.]', '_', host)}-{port}"


def _streaming(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < HEARTBEAT_STALE_S
    except OSError:
        return False


def _parse_occ(symbol: str) -> tuple[str, str, str, float] | None:
    """"SPXW260930C06700000" -> ("SPXW", "2026-09-30", "C", 6700.0)."""
    m = re.fullmatch(r"([A-Z0-9]+?)(\d{2})(\d{2})(\d{2})([CP])(\d{8})", symbol or "")
    if not m:
        return None
    root, yy, mm, dd, right, strike = m.groups()
    return root, f"20{yy}-{mm}-{dd}", right, int(strike) / 1000


class IbkrConnector(Connector, Quotes, OptionChains, Bars, TradeStream):
    name = "ibkr"
    title = "IBKR (IB Gateway)"
    futures_capabilities = frozenset({"quotes", "option_chains", "bars", "trade_stream"})
    website = "https://www.interactivebrokers.com/en/trading/ibgateway-stable.php"
    notes = (
        "Needs IB Gateway (or Trader Workstation) open and logged in on this computer; there's no key. "
        "In its API settings keep Read-Only API ticked and 127.0.0.1 a trusted IP (in TWS, also "
        "tick Enable ActiveX and Socket Clients). Ports: IB Gateway 4001 live, 4002 paper; "
        "TWS 7496 live, 7497 paper.",
        "Prices come from your own IBKR market data subscriptions: US options need OPRA, SPX "
        "the CBOE index data. Without them they're 15 minutes late, or missing. A paper login "
        "gets live data only when your live account shares it.",
        "IBKR streams about 100 contracts at once (its \"market data lines\"), so chains are read "
        "in batches, one chain at a time, several seconds each: GEX reads the nearest 4 "
        "expirations, not 10, and refreshes more slowly than with other sources.",
        "More market data lines (IBKR's Quote Booster packs, 100 lines each, or a bigger "
        "account) are used when you raise the numbers here: set your account's lines, then "
        "contracts to stream at once. Each 90 contracts at once (with 45 strikes) adds 4 GEX "
        "expirations, up to 10; more lines also allow more order books and more stocks with "
        "a precise buy/sell side.",
        "Give IB Gateway more memory: its standard 768 MB fills up when the app reads chains, and "
        "then it stops answering. In IB Gateway's folder (C:\\Jts\\ibgateway\\<version> on "
        "Windows), open ibgateway.vmoptions in a text editor, change -Xmx768m to -Xmx2048m, save, "
        "and restart IB Gateway. An IB Gateway update may put it back.",
        "Time & sales: the recorder holds its lines all day, so it records only the contracts "
        "nearest the money (80 lines is about 39 strikes, calls and puts, on one chain; record "
        "fewer symbols for more strikes each), and while it records GEX reads chains in smaller "
        "batches. The three recording numbers must fit your account's lines, with nothing else "
        "(a TWS watchlist) using them. The recorder connects with the next client IDs (47 makes "
        "it 48 and 49; the order book recorder 52). Set time & sales lines to 0 to turn it off. Another connection with time "
        "& sales is used first unless you pick this one for it.",
        "Order flow: with IBKR's standard 100 lines it works best with one symbol recorded. "
        "IBKR allows about 5 every-trade streams per 100 lines: each stock or future takes 1 "
        "for its trades, and a stock 1 more for its quotes, which give the precise buy/sell "
        "side. The first stock in your list always gets its quotes, the next ones while "
        "streams are left (one is kept for the futures recorder). A stock without them gets "
        "a slower quote, so its buy/sell side is much less reliable, and once no stream is "
        "left a symbol records its price only. Its volume stays complete either way.",
    )
    fields = (
        Field("port", "Port (IB Gateway 4001 live, 4002 paper; TWS 7496 live, 7497 paper)",
              default=DEFAULT_PORT),
        Field("client_id", "Client ID (any number another app on IB Gateway isn't using)",
              default=DEFAULT_CLIENT_ID),
        Field("strikes", "Strikes per expiration, nearest the price", default=DEFAULT_STRIKES),
        Field("lines", "Contracts to stream at once (IBKR's limit is usually 100)",
              default=DEFAULT_LINES),
        Field("host", "Host (127.0.0.1 unless IB Gateway runs on another computer)", default="127.0.0.1"),
        Field("account_lines", "Your account's market data lines (100, plus 100 per Quote Booster pack)",
              default=DEFAULT_ACCOUNT_LINES),
        Field("tns_lines", "Lines for time & sales, held all day while recording (0 = off)",
              default=DEFAULT_TNS_LINES),
        Field("recording_lines", "Lines for GEX and chains while recording",
              default=DEFAULT_RECORDING_LINES),
        Field("recorder_lines", "Lines for the recorder's own chain reads",
              default=DEFAULT_RECORDER_LINES),
    )
    intervals = ("1min", "5min", "15min", "30min", "daily")
    switches = {"trade_stream": "tns_lines"}
    second_choice = ("trade_stream",)
    # A chain here is ~7 s (contract lookup, then a batch of subscriptions
    # left to settle): a GEX refresh reads 4 expirations, one at a time, not
    # 10 five at once, and the open interest keeper 4 a symbol (measured on
    # the PC 2026-11-24: 20 chains in 168 s, Gateway at ~1 GB). With more
    # lines one batch holds several expirations (chain()), so the reads stay
    # one at a time and as many, and each brings more (max_expirations).
    fetch_workers = 1

    @property
    def max_expirations(self) -> int:
        """BASE_EXPIRATIONS for each expiration one chain batch holds now."""
        return min(MAX_GEX_EXPIRATIONS, BASE_EXPIRATIONS * self._per_batch())

    def _per_batch(self) -> int:
        """Expirations of `strikes` strikes, calls and puts, one batch holds."""
        return max(1, self._batch_lines() // (2 * self._strikes))

    def _depth_streams(self) -> int:
        """Order books IBKR allows at once: one per 100 market data lines,
        at least 3, at most 60 (docs/feed-measurements.md, IBKR's limits)."""
        return min(60, max(3, self._account_lines // 100))

    def _tick_by_tick_streams(self) -> int:
        """Tick-by-tick streams IBKR allows at once: about 5 per 100 market
        data lines (IBKR's table; docs/feed-measurements.md)."""
        return max(1, self._account_lines * 5 // 100)
    # Futures time & sales: the futures' own prints, every one (tick-by-tick
    # AllLast, with the quote for the side), not their options (2026-11-24).
    streams_futures = True
    streams_futures_options = False

    def _book_gateway(self) -> tuple[str, int, int]:
        """(host, port, client ID as set here) for the order book recorder
        (server/book_job.py), which adds its own offset."""
        return self._host, self._port, self._client_id

    def __init__(self, settings: dict, gateway=None, stream_gateway=None):
        port = _whole(settings, "port", DEFAULT_PORT, 1, 65535, "port")
        client_id = _whole(settings, "client_id", DEFAULT_CLIENT_ID, 0, 2**31 - 1, "client ID")
        self._strikes = _whole(settings, "strikes", DEFAULT_STRIKES, 10, 500, "strikes")
        self._lines = _whole(settings, "lines", DEFAULT_LINES, 10, 1000, "lines")
        account = _whole(settings, "account_lines", DEFAULT_ACCOUNT_LINES, 10, 100_000,
                         "account lines")
        self._tns_lines = _whole(settings, "tns_lines", DEFAULT_TNS_LINES, 0, 100_000,
                                 "time & sales lines")
        self._recording_lines = _whole(settings, "recording_lines", DEFAULT_RECORDING_LINES, 1,
                                       100_000, "lines for chains while recording")
        self._recorder_lines = _whole(settings, "recorder_lines", DEFAULT_RECORDER_LINES, 1,
                                      100_000, "lines for the recorder's chain reads")
        total = self._tns_lines + self._recording_lines + self._recorder_lines
        if self._tns_lines and total > account:
            raise ValueError(
                f"IBKR time & sales ({self._tns_lines}), chains while recording "
                f"({self._recording_lines}) and the recorder's chain reads ({self._recorder_lines}) "
                f"add up to {total} lines, over your account's {account}: lower one of them")
        self._account_lines = account
        host = str(settings.get("host") or "127.0.0.1").strip()
        self._host, self._port = host, port
        self._client_id = client_id
        # In a recorder process (recorder/config.py) the next client IDs, so
        # it never collides with the dashboard's connection (module docstring).
        role = os.environ.get("OPEN_DASHBOARD_RECORDER", "")
        self._in_recorder = role in RECORDER_CLIENT_OFFSETS
        chains_offset, stream_offset = RECORDER_CLIENT_OFFSETS.get(role, (0, 2))
        self._stream_client_id = client_id + stream_offset
        self._heartbeat = _heartbeat_path(host, port)
        self._make_stream_gateway = stream_gateway or (
            lambda: _Gateway(host, port, self._stream_client_id))
        self._gateway = gateway or _shared_gateway(host, port, client_id + chains_offset)
        self._lock = threading.Lock()
        self._cache: dict = {}   # key -> (when, value)

    def _cached(self, key, ttl: float, load):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def check(self) -> str:
        q, kind = self._quote("SPY")
        price = q["last"] if q["last"] is not None else q["prevclose"]
        return f"SPY {price}, from IBKR ({kind})"

    # -- contracts -------------------------------------------------------------------

    @staticmethod
    def _contract(**kw):
        from ib_async import Contract
        return Contract(**kw)

    def _future_months(self, symbol: str) -> list:
        """Every listed month of a future ("/ES"), soonest first, as
        ContractDetails."""
        root = symbol[1:]
        if root not in FUTURES_EXCHANGES:
            raise ConnectorError(f"{symbol} isn't a future this app knows on IBKR")

        def load():
            got = self._gateway.details(self._contract(
                secType="FUT", symbol=root, exchange=FUTURES_EXCHANGES[root], currency="USD"))
            today = now_et().strftime("%Y%m%d")
            months = [d for d in got if (d.contract.lastTradeDateOrContractMonth or "")[:8] >= today]
            if not months:
                raise ConnectorError(f"IBKR lists no {symbol} futures")
            return sorted(months, key=lambda d: d.contract.lastTradeDateOrContractMonth)
        return self._cached(("months", symbol), FUTURE_CACHE_S, load)

    def _underlying(self, symbol: str):
        """The contract to quote and chart for the app's symbol: a stock or
        ETF on SMART, an index on its exchange, a future's front month."""
        def load():
            if is_future(symbol):
                return self._future_months(symbol)[0].contract
            if symbol in INDICES:
                want = self._contract(secType="IND", symbol=symbol, exchange=INDICES[symbol],
                                      currency="USD")
            else:
                want = self._contract(secType="STK", symbol=symbol, exchange="SMART", currency="USD")
            got = self._gateway.details(want)
            if not got:
                raise ConnectorError(f"IBKR has no {symbol}")
            return got[0].contract
        return self._cached(("underlying", symbol), FUTURE_CACHE_S, load)

    # -- quotes --------------------------------------------------------------------------

    def _quote(self, symbol: str) -> tuple[dict, str]:
        def load():
            contract = self._underlying(symbol)
            rows = self._gateway.snapshot([contract], "", need=("last", "close"))
            r = rows[0] or {}
            last, prev = r.get("last"), r.get("close")
            if last is None and prev is None:
                raise ConnectorError(f"no IBKR price for {symbol}")
            kind = {1: "live", 2: "frozen", 3: "delayed", 4: "delayed, frozen"}.get(r.get("type"), "live")
            return {"last": last, "close": None, "prevclose": prev}, kind
        return self._cached(("quote", symbol), QUOTE_CACHE_S, load)

    def quote(self, symbol: str) -> dict:
        return dict(self._quote(symbol)[0])

    def _spot(self, symbol: str) -> float:
        q = self.quote(symbol)
        return q["last"] or q["prevclose"]

    # -- option chains -------------------------------------------------------------------

    def _listing(self, symbol: str) -> dict:
        """{"roots": {root: [ISO expirations]}, "classes": {(root, expiration):
        trading class}, "multiplier": float}, from reqSecDefOptParams."""
        def load():
            if is_future(symbol):
                return self._future_listing(symbol)
            u = self._underlying(symbol)
            chains = self._gateway.option_params(symbol, "", u.secType, u.conId)
            smart = [c for c in chains if c.exchange == "SMART"] or list(chains)
            # IBKR lists one-off classes beside the real ones (2SPY: 4
            # strikes, B1SPY: 1, 2QQQ: 9; SPXW has 843, VIXW 50): other
            # vendors don't show them, and they're no chain to read.
            smart = [c for c in smart if len(c.strikes) >= MIN_CLASS_STRIKES] or smart
            roots: dict[str, set] = {}
            for c in smart:
                roots.setdefault(c.tradingClass, set()).update(_iso(e) for e in c.expirations)
            if not roots:
                raise ConnectorError(f"no IBKR options for {symbol}")
            return {"roots": {r: sorted(e) for r, e in roots.items()},
                    "classes": {(r, e): r for r, es in roots.items() for e in es},
                    "multiplier": float(_num(smart[0].multiplier) or 100)}
        return self._cached(("listing", symbol), LISTING_CACHE_S, load)

    def _future_listing(self, symbol: str) -> dict:
        spec = FUTURES_OPTIONS.get(symbol)
        if spec is None:
            raise ConnectorError(f"options on {symbol} aren't known here yet")
        exchange = FUTURES_EXCHANGES[spec.product]
        classes: dict[tuple, str] = {}
        multiplier = spec.multiplier
        for months in self._future_months(symbol)[:2]:
            for c in self._gateway.option_params(spec.product, exchange, "FUT", months.contract.conId):
                for e in c.expirations:
                    iso = _iso(e)
                    root = spec.product if c.tradingClass == spec.quarterly else f"{spec.product}W"
                    held = classes.get((root, iso))
                    if held is None or _class_rank(spec, iso, c.tradingClass) < _class_rank(spec, iso, held):
                        classes[(root, iso)] = c.tradingClass
                multiplier = _num(c.multiplier) or multiplier
        if not classes:
            raise ConnectorError(f"no IBKR options listed on {symbol}")
        roots: dict[str, set] = {}
        for root, iso in classes:
            roots.setdefault(root, set()).add(iso)
        return {"roots": {r: sorted(e) for r, e in roots.items()}, "classes": classes,
                "multiplier": float(multiplier)}

    def option_roots(self, symbol: str) -> list[str]:
        roots = self._listing(symbol)["roots"]
        # The PM-settled / daily root first, as the other connectors list them.
        return sorted(roots, key=lambda r: (not r.endswith("W"), r))

    def expirations(self, symbol: str) -> list[str]:
        return sorted({e for es in self._listing(symbol)["roots"].values() for e in es})

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        return {r: list(es) for r, es in self._listing(symbol)["roots"].items()}

    def option_terms(self, symbol: str) -> dict:
        if is_future(symbol):
            return {"multiplier": self._listing(symbol)["multiplier"], "futures": True}
        return super().option_terms(symbol)

    def _expiration_contracts(self, symbol: str, expiration: str, classes: dict) -> list[tuple]:
        """[(root, strike, right, Contract)] of every contract listed on one
        expiration, one reqContractDetails per root (per date for futures)."""
        def load():
            found = []
            if is_future(symbol):
                spec = FUTURES_OPTIONS[symbol]
                got = self._gateway.details(self._contract(
                    secType="FOP", symbol=spec.product, exchange=FUTURES_EXCHANGES[spec.product],
                    currency="USD", lastTradeDateOrContractMonth=_ymd(expiration)))
                wanted = {cls: root for root, cls in classes.items()}
                for d in got:
                    root = wanted.get(d.contract.tradingClass)
                    if root:
                        found.append((root, float(d.contract.strike), d.contract.right, d.contract))
            else:
                for root in classes:
                    got = self._gateway.details(self._contract(
                        secType="OPT", symbol=symbol, exchange="SMART", currency="USD",
                        lastTradeDateOrContractMonth=_ymd(expiration), tradingClass=root))
                    found += [(root, float(d.contract.strike), d.contract.right, d.contract) for d in got]
            return [f for f in found if f[2] in ("C", "P") and f[1] > 0]
        return self._cached(("contracts", symbol, expiration), CONTRACTS_CACHE_S, load)

    def _near(self, contracts: list[tuple], spot: float) -> list[tuple]:
        """Each root's `strikes` listed strikes nearest the price, both rights."""
        keep = set()
        for root in {c[0] for c in contracts}:
            strikes = sorted({c[1] for c in contracts if c[0] == root}, key=lambda k: abs(k - spot))
            keep |= {(root, k) for k in strikes[:self._strikes]}
        return sorted((c for c in contracts if (c[0], c[1]) in keep), key=lambda c: (c[0], c[1], c[2]))

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        listing = self._listing(symbol)
        classes = {root: cls for (root, exp), cls in listing["classes"].items() if exp == expiration}
        if not classes:
            return []

        key = ("chain", symbol, expiration)

        def load():
            turn = _chain_turn(self._host, self._port)
            if not turn.acquire(timeout=CHAIN_TURN_WAIT_S):
                raise ConnectorError("IBKR is still reading other option chains; try again in a moment")
            try:
                # Read while this one waited: no second request to Gateway.
                with self._lock:
                    hit = self._cache.get(key)
                if hit and time.monotonic() - hit[0] < CHAIN_CACHE_S:
                    return hit[1]
                return read()
            finally:
                turn.release()

        def read():
            contracts = self._expiration_contracts(symbol, expiration, classes)
            if not contracts:
                return []
            spot = self._spot(symbol)
            parts = [(expiration, self._near(contracts, spot))]
            size = self._batch_lines()
            parts += self._ride_along(listing, symbol, expiration, spot, size - len(parts[0][1]))
            flat = [c for _exp, near in parts for c in near]
            values = []
            for i in range(0, len(flat), size):
                batch = flat[i:i + size]
                values += self._gateway.snapshot([c[3] for c in batch], OPTION_TICKS,
                                                 need=("bid", "ask", "oi"))
            out, at, start = [], time.monotonic(), 0
            for exp, near in parts:
                out.append(self._chain_rows(exp, near, values[start:start + len(near)]))
                start += len(near)
            with self._lock:
                for (exp, _near), rows in zip(parts[1:], out[1:]):
                    self._cache[("chain", symbol, exp)] = (at, rows)
            return out[0]
        return [dict(o) for o in self._cached(key, CHAIN_CACHE_S, load)]

    def _ride_along(self, listing, symbol: str, expiration: str, spot: float,
                    room: int) -> list[tuple]:
        """[(expiration, contracts)] of the expirations after `expiration`
        that fit in the batch's `room` beside it, unless read in the last
        CHAIN_CACHE_S. With more market data lines than one expiration takes,
        a chain read brings the next ones in the same batch, so a GEX refresh
        reading them one at a time finds them already read: no more requests
        in Gateway at once, no longer a wait (max_expirations)."""
        out = []
        if room < 2 * self._strikes:
            return out
        for exp in sorted({e for (_root, e) in listing["classes"] if e > expiration}):
            with self._lock:
                hit = self._cache.get(("chain", symbol, exp))
            if hit and time.monotonic() - hit[0] < CHAIN_CACHE_S:
                continue
            classes = {r: c for (r, e), c in listing["classes"].items() if e == exp}
            near = self._near(self._expiration_contracts(symbol, exp, classes), spot)
            if len(near) > room:
                break
            if near:
                out.append((exp, near))
                room -= len(near)
            if room < 2 * self._strikes:
                break
        return out

    @staticmethod
    def _chain_rows(expiration: str, contracts: list[tuple], values: list) -> list[dict]:
        """chain()'s rows for one expiration's contracts and their snapshot values."""
        out = []
        for (root, strike, right, _), v in zip(contracts, values):
            v = v or {}
            oi = v.get("call_oi") if right == "C" else v.get("put_oi")
            if oi is None:
                oi = v.get("oi")
            out.append({
                "symbol": occ(root, expiration, right, strike),
                "root": root,
                "expiration": expiration,
                "strike": strike,
                "right": "call" if right == "C" else "put",
                "bid": max(v.get("bid") or 0.0, 0.0),
                "ask": max(v.get("ask") or 0.0, 0.0),
                "last": v.get("last") if (v.get("last") or 0) > 0 else None,
                "volume": max(int(v.get("volume") or 0), 0),
                "open_interest": max(int(oi or 0), 0),
                "vendor_gamma": v.get("gamma"),
                "vendor_iv": v.get("iv"),
            })
        return out

    def _batch_lines(self) -> int:
        """How many contracts a chain batch may hold now (module docstring)."""
        if self._in_recorder:
            return self._recorder_lines
        if self._tns_lines and _streaming(self._heartbeat):
            return self._recording_lines
        return self._lines

    # -- time & sales -------------------------------------------------------------------

    def stream_fits(self, symbols: list[str]) -> bool:
        return len(symbols) <= self._tns_lines

    async def open_stream(self) -> StreamSession:
        if not self._tns_lines:
            raise ConnectorError("time & sales is off on this IBKR connection "
                                 "(its time & sales lines are 0)")
        stream = _IbkrStream(self, self._make_stream_gateway(), self._heartbeat)
        try:
            await stream._on_ibkr(stream._open())
        except BaseException:
            await stream.close()
            raise
        return stream

    def _stream_contracts(self, options: list[str], underlyings: list[str]) -> tuple[dict, dict]:
        """({OCC: Contract}, {app symbol: Contract}) for what the recorder
        subscribes to, from the listings chain() reads (cached), so no
        lines. Blocking: called off the ibkr thread."""
        unders = {}
        for u in underlyings:
            try:
                unders[u] = self._underlying(u)   # a future's front month
            except ConnectorError as e:
                log.warning("IBKR time & sales: no %s to stream (%s)", u, e)
        wanted: dict[tuple, set] = {}
        for o in options:
            parsed = _parse_occ(o)
            if parsed:
                wanted.setdefault(parsed[:2], set()).add(o)
        found = {}
        for (root, expiration), occs in wanted.items():
            for u in unders:
                try:
                    listing = self._listing(u)
                except ConnectorError:
                    continue
                if (root, expiration) not in listing["classes"]:
                    continue
                classes = {r: c for (r, e), c in listing["classes"].items() if e == expiration}
                for r, strike, right, contract in self._expiration_contracts(u, expiration, classes):
                    symbol = occ(r, expiration, right, strike)
                    if symbol in occs:
                        found[symbol] = contract
                break
        return found, unders

    # -- bars ------------------------------------------------------------------------------

    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        contract = self._underlying(symbol)
        what = "TRADES"
        daily = interval == "daily"
        if daily:
            duration = f"{math.ceil(days / 365)} Y" if days > 365 else f"{max(days, 1)} D"
            raw = self._gateway.history(contract, "", duration, BAR_SIZES[interval], what)
        else:
            raw, end = [], ""
            since = datetime.now(timezone.utc) - timedelta(days=days)
            chunk = BAR_CHUNK_DAYS[interval]
            left = days
            while left > 0:
                got = self._gateway.history(contract, end, f"{min(chunk, left)} D",
                                            BAR_SIZES[interval], what, rth=not extended)
                if not got:
                    break
                raw = list(got) + raw
                end = min(_utc(b.date) for b in got)
                left -= chunk
                if end <= since:
                    break
        out, seen = [], set()
        for b in raw:
            o, h, lo, c = (_num(x) for x in (b.open, b.high, b.low, b.close))
            if None in (o, h, lo, c) or o <= 0:
                continue
            if daily:
                d = b.date if isinstance(b.date, date) and not isinstance(b.date, datetime) \
                    else _utc(b.date).astimezone(ET).date()
                if d.weekday() > 4:
                    continue
                t = d.strftime("%Y-%m-%dT00:00:00")
            else:
                when = _utc(b.date).astimezone(ET)
                minute = when.hour * 60 + when.minute
                if not (in_extended_session(when, is_future(symbol)) if extended else
                        when.weekday() <= 4 and 9 * 60 + 30 <= minute < 16 * 60):
                    continue   # regular session only unless extended, as connectors/base.py asks
                t = when.strftime("%Y-%m-%dT%H:%M:%S")
            if t in seen:
                continue
            seen.add(t)
            out.append({"t": t, "o": o, "h": max(h, o, c), "l": min(lo, o, c), "c": c,
                        "v": max(_num(b.volume) or 0, 0)})
        if not out:
            raise ConnectorError(f"no IBKR bars for {symbol}")
        out.sort(key=lambda b: b["t"])
        return out


def _utc(when) -> datetime:
    """A bar's time as an aware UTC datetime (formatDate 2 gives UTC)."""
    if isinstance(when, datetime):
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    return datetime(when.year, when.month, when.day, tzinfo=timezone.utc)


def _class_rank(spec, iso: str, trading_class: str) -> int:
    """Where a futures option's trading class comes in its date's series list
    (connectors/futures_options.py): of two on one date, the earlier is kept.
    IBKR's classes are CME's codes without the month ("E2A" for "E2AV26")."""
    codes = [code[:-3] for _, code in spec.series(date.fromisoformat(iso))]
    return codes.index(trading_class) if trading_class in codes else len(codes)


# -- the time & sales stream --------------------------------------------------------

def _price(v) -> float | None:
    f = _num(v)
    return f if f is not None and f > 0 else None


def special_conditions(tick) -> str | None:
    """A TickByTickAllLast's sale conditions, raw (the specialConditions
    string), or None when it has none. recorder/ibkr_live.py keeps a copy."""
    v = getattr(tick, "specialConditions", None)
    return v if isinstance(v, str) and v else None


# Stream kinds that also hold a tick-by-tick AllLast subscription: every
# print of the future or stock itself.
PRINT_KINDS = ("future", "stock")
TBT_FULL = 10190   # "Max number of tick-by-tick requests has been reached"


def _future_events(symbol: str, ticker, with_tick: bool = True, quote: list | None = None) -> list[dict]:
    """A future's or a stock's tick-by-tick prints on `ticker` as the
    recorder's events: a `stock` event each (its own prints, as
    connectors/base.py has them), stamped with a quote for the side, and
    unless not `with_tick` a `tick` with the last price, which is what moves
    the recorder's spot (a stock's come from RTVolume instead).

    The quote is the ticker's market data line (sampled, ~0.5 s behind the
    print: right side ~35% of the time, docs/feed-measurements.md), unless
    `quote` is given: a [bid, ask] kept across packets from the contract's
    tick-by-tick BidAsk on the same connection. Each print then takes the
    last quote that arrived before it, in IBKR's own order (80.6% of QQQ's
    round-lot exchange prints inside it, 2026-11-25). For /ES the line left
    19% of contracts between the bid and ask and gave a side against the
    price's move 38% of the time; tick-by-tick, none and 13%, as tastytrade's
    feed (2026-12-06)."""
    out, last = [], None
    line_bid, line_ask = _price(getattr(ticker, "bid", None)), _price(getattr(ticker, "ask", None))
    for tk in getattr(ticker, "tickByTicks", None) or ():
        name = type(tk).__name__
        if name == "TickByTickBidAsk":
            b, a = _price(getattr(tk, "bidPrice", None)), _price(getattr(tk, "askPrice", None))
            if quote is not None and b is not None and a is not None and a >= b:
                quote[:] = [b, a]
            continue
        if name != "TickByTickAllLast":
            continue
        bid, ask = (quote[0], quote[1]) if quote and quote[0] is not None else (line_bid, line_ask)
        price, size = _price(tk.price), _price(tk.size)
        when = getattr(tk, "time", None)
        if price is None or size is None or when is None:
            continue
        ts = int(when.timestamp() * 1000) if hasattr(when, "timestamp") else int(when)
        ev = {"kind": "stock", "symbol": symbol, "ts_ms": ts, "price": price,
              "size": max(int(round(size)), 1), "bid": bid, "ask": ask,
              "exch": getattr(tk, "exchange", None) or None}
        cond = special_conditions(tk)
        if cond:
            ev["cond"] = cond
        out.append(ev)
        last = (ts, price)
    if last and with_tick:
        out.append({"kind": "tick", "symbol": symbol, "ts_ms": last[0], "price": last[1]})
    return out


class _IbkrStream(StreamSession):
    """The recorder's stream (module docstring): its own IB Gateway connection,
    one market data line per contract with RTVolume (a future: its quote,
    and every print tick-by-tick), each print handed to the recorder's loop
    through a queue. IB work runs on the ibkr thread;
    subscribe, recv and close are called on the recorder's loop."""

    def __init__(self, conn: IbkrConnector, gateway: _Gateway, heartbeat: Path):
        self._conn, self._gw, self._heartbeat = conn, gateway, heartbeat
        self._out = asyncio.get_running_loop()     # the recorder's
        self._queue: asyncio.Queue = asyncio.Queue()
        self._ib = None
        self._subs: dict[str, tuple] = {}     # key (OCC or app symbol) -> (Contract, Ticker)
        self._names: dict[int, tuple] = {}    # id(ticker) -> (kind, key): option, tick or index
        self._seen: dict[int, object] = {}    # id(ticker) -> its last RTVolume or index price
        self._quotes: dict[int, list] = {}    # id(ticker) -> [bid, ask] from its tick-by-tick BidAsk
        self._refused = 0
        self._lost = ""
        self._beat_at = 0.0
        self._other_at = 0.0
        self._started = False
        self._closed = False

    async def _on_ibkr(self, coro):
        return await asyncio.wrap_future(self._gw._loop.submit(coro))

    def _put(self, events: list) -> None:
        try:
            self._out.call_soon_threadsafe(self._queue.put_nowait, events)
        except RuntimeError:
            pass   # the recorder's loop is gone

    def _beat(self) -> None:
        self._beat_at = time.monotonic()
        try:
            self._heartbeat.parent.mkdir(parents=True, exist_ok=True)
            self._heartbeat.write_text(f"{time.time():.0f}\n", encoding="utf-8")
        except OSError as e:
            log.warning("IBKR time & sales: can't write %s (%s)", self._heartbeat, e)

    # On the ibkr thread ------------------------------------------------------------------

    async def _open(self):
        ib = await self._gw._connected()
        self._ib = ib
        wrapper = ib.wrapper
        original = wrapper.tickString

        def tick_string(req_id, tick_type, value):
            original(req_id, tick_type, value)
            if tick_type == 48:   # RTVolume
                self._on_print(wrapper.reqId2Ticker.get(req_id), value)
        wrapper.tickString = tick_string    # ib_async looks it up on each message
        ib.pendingTickersEvent += self._on_tickers
        ib.errorEvent += self._on_error
        ib.disconnectedEvent += self._on_disconnected

    def _on_print(self, ticker, value: str) -> None:
        name = self._names.get(id(ticker)) if ticker is not None else None
        if name is None or name[0] == "index":
            return
        parts = (value or "").split(";")
        if len(parts) < 3 or self._seen.get(id(ticker)) == value:
            return   # malformed, or the same print again (its total volume unchanged)
        self._seen[id(ticker)] = value
        price, size, ts = _price(parts[0]), _price(parts[1]), _price(parts[2])
        if price is None or size is None or ts is None:
            return
        kind, key = name
        if kind in ("tick", "stock"):
            # A stock's own prints come tick-by-tick (_on_tickers); RTVolume
            # is only its price here.
            self._put([{"kind": "tick", "symbol": key, "ts_ms": int(ts), "price": price}])
        elif kind == "option":
            self._put([{"kind": "option", "symbol": key, "ts_ms": int(ts), "price": price,
                        "size": max(int(size), 1), "bid": _price(ticker.bid),
                        "ask": _price(ticker.ask), "exch": None}])

    def _on_tickers(self, tickers) -> None:
        events = []
        for t in tickers:
            name = self._names.get(id(t))
            if name and name[0] in PRINT_KINDS:
                # Read here, on every packet: ib_async empties tickByTicks
                # at the next one (recorder/ibkr_live.py, 2026-11-24). A
                # stock's price comes from its RTVolume, not these.
                events += _future_events(name[1], t, with_tick=name[0] == "future",
                                         quote=self._quotes.get(id(t)))
            elif name and name[0] == "index":
                last = _price(t.last)
                if last is not None and self._seen.get(id(t)) != last:
                    self._seen[id(t)] = last
                    events.append({"kind": "tick", "symbol": name[1],
                                   "ts_ms": int(time.time() * 1000), "price": last})
        now = time.monotonic()
        if not events and now - self._other_at >= OTHER_EVERY_S:
            events = [{"kind": "other"}]   # quotes moving: the stream is alive
        if events:
            self._other_at = now
            self._put(events)

    def _on_error(self, req_id, code, message, contract=None) -> None:
        if _is_info(code):
            return
        if code in _LOST or code == 10197:
            self._lost = explain(code, message)
            self._put([])
        elif code == TBT_FULL:
            log.warning("IBKR time & sales: no tick-by-tick slot left for %s (IBKR allows about "
                        "5 per 100 market data lines): either its own prints aren't recorded, only its price, or "
                        "they're recorded with the slower quote for their side",
                        getattr(contract, "symbol", None) or "a symbol")
        elif contract is not None:
            self._refused += 1
            if self._refused <= 3:
                log.warning("IBKR time & sales: %s", explain(code, message))

    def _on_disconnected(self) -> None:
        self._lost = self._lost or "IB Gateway's connection was lost"
        self._put([])

    async def _resubscribe(self, contracts: dict, unders: dict) -> int:
        ib = self._ib
        want = {o: ("option", c, TNS_TICKS) for o, c in contracts.items()}
        for u, c in unders.items():
            if c.secType in ("FUT", "CONTFUT"):
                # Every print (tick-by-tick), and a quote line for its side.
                want[u] = ("future", c, "")
            elif c.secType == "STK":
                # Every share print (tick-by-tick, for order flow), and RTVolume
                # on the same line for its price: when IBKR has no tick-by-tick
                # slot left (a few per account) the price still moves.
                want[u] = ("stock", c, TNS_TICKS)
            else:
                index = c.secType == "IND"
                want[u] = ("index" if index else "tick", c, "" if index else TNS_TICKS)
        for key in [k for k in self._subs if k not in want]:
            contract, ticker = self._subs.pop(key)
            kind = self._names.pop(id(ticker), (None,))[0]
            self._seen.pop(id(ticker), None)
            quoted = self._quotes.pop(id(ticker), None) is not None
            try:
                ib.cancelMktData(contract)
                if kind in PRINT_KINDS:
                    ib.cancelTickByTickData(contract, "AllLast")
                if quoted:
                    ib.cancelTickByTickData(contract, "BidAsk")
            except Exception:  # noqa: BLE001 -- gone with the connection
                pass
        self._refused = 0
        for key, (kind, contract, ticks) in want.items():
            if key in self._subs:
                continue
            ticker = ib.reqMktData(contract, ticks)
            if kind in PRINT_KINDS:
                ticker = ib.reqTickByTickData(contract, "AllLast", 0, False) or ticker
            self._subs[key] = (contract, ticker)
            self._names[id(ticker)] = (kind, key)
        # Quotes, tick by tick, on this same connection, for the prints' side
        # (_future_events). Asked for after every print stream, so a slot goes
        # to prints first. Every future (the futures recorder holds only
        # them, and TBT_RESERVE is kept for it); then as many stocks, in list
        # order, as the account's tick-by-tick streams leave room for,
        # keeping TBT_RESERVE free for the futures recorder, and always the
        # first (docs/feed-measurements.md). A refused one keeps its line's
        # quote.
        futures = [k for k, (kind, _c, _t) in want.items() if kind == "future"]
        stocks = [k for k, (kind, _c, _t) in want.items() if kind == "stock"]
        prints = sum(1 for kind, _c, _t in want.values() if kind in PRINT_KINDS)
        room = self._conn._tick_by_tick_streams() - prints - len(futures) - TBT_RESERVE
        chosen = futures + (stocks[:max(1, room)] if stocks else [])
        for key in futures + stocks:
            contract, ticker = self._subs[key]
            if id(ticker) in self._quotes and key not in chosen:
                self._quotes.pop(id(ticker))
                try:
                    ib.cancelTickByTickData(contract, "BidAsk")
                except Exception:  # noqa: BLE001 -- gone with the connection
                    pass
        for key in chosen:
            contract, ticker = self._subs[key]
            if id(ticker) in self._quotes:
                continue
            quoted = ib.reqTickByTickData(contract, "BidAsk", 0, False)
            if quoted is not ticker:   # one Ticker per contract in ib_async; guard anyway
                self._names[id(quoted)] = (self._names[id(ticker)][0], key)
            self._quotes[id(ticker)] = [None, None]
        return len(self._subs)

    async def _shutdown(self):
        ib = self._ib
        if ib is None:
            return
        for contract, ticker in self._subs.values():
            try:
                ib.cancelMktData(contract)
                if self._names.get(id(ticker), (None,))[0] in PRINT_KINDS:
                    ib.cancelTickByTickData(contract, "AllLast")
                if id(ticker) in self._quotes:
                    ib.cancelTickByTickData(contract, "BidAsk")
            except Exception:  # noqa: BLE001
                pass
        self._subs.clear()
        self._quotes.clear()
        try:
            ib.pendingTickersEvent -= self._on_tickers
            ib.errorEvent -= self._on_error
            ib.disconnectedEvent -= self._on_disconnected
        except Exception:  # noqa: BLE001
            pass
        ib.disconnect()

    # On the recorder's loop ----------------------------------------------------------------

    async def subscribe(self, options: list[str], underlyings: list[str]) -> None:
        contracts, unders = await asyncio.to_thread(self._conn._stream_contracts, options, underlyings)
        if len(contracts) < len(set(options)):
            log.warning("IBKR time & sales: IBKR lists %d of the %d contracts asked for",
                        len(contracts), len(set(options)))
        if not self._started:
            # Tell the dashboard first, so its chain batch in flight ends
            # before these lines are taken (module docstring).
            self._started = True
            self._beat()
            await asyncio.sleep(STREAM_START_WAIT_S)
        await self._on_ibkr(self._resubscribe(contracts, unders))

    async def recv(self) -> list[dict]:
        while True:
            if self._lost:
                raise ConnectorError(f"IBKR time & sales: {self._lost}")
            if self._started and time.monotonic() - self._beat_at >= HEARTBEAT_S:
                self._beat()
            try:
                events = await asyncio.wait_for(self._queue.get(), HEARTBEAT_S)
            except asyncio.TimeoutError:
                continue
            if self._lost:
                raise ConnectorError(f"IBKR time & sales: {self._lost}")
            return events

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._heartbeat.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            await asyncio.wait_for(self._on_ibkr(self._shutdown()), 10)
        except Exception:  # noqa: BLE001 -- closing what's already gone
            pass
