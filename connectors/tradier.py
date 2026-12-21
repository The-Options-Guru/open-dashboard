"""Tradier: quotes, bars and option chains over its REST API, and live time &
sales over its market-events WebSocket.

Quirks worth knowing before editing:
  - Quota exhaustion is HTTP 400 "Quota Violation", not 429. The body carries
    the unix-ms instant the (fixed, wall-clock-aligned, one-minute) window frees
    up; until then every call is refused, so we stop calling.
  - X-Ratelimit-* headers are per backend node and don't add up; don't throttle
    against them.
  - Expirations and chains key off the underlying (SPX); SPX vs SPXW contracts
    are told apart only by each option's root_symbol. includeAllRoots=true is
    needed to list SPXW's daily expirations.
  - session_filter=open on timesales intermittently hangs ~10s then returns an
    empty series for some symbols; we give it 2s and fall back to `all`,
    trimmed to the cash session.

Stream quirks (measured; docs/tape-notes.md 6.5, 6.10, 6.16, and the
2026-09-30 subscription probe):
  - A stream session id comes from POST /markets/events/session and does not
    survive a dropped socket: every connection gets a fresh one.
  - One subscribe message carries every symbol, and a second replaces the
    first. It is refused over 2,000 symbols (close 1007) or 65,536 characters
    (close 1009).
  - Filter ["timesale", "trade"]: `timesale` carries the bid/ask at the print;
    `trade` is needed only because the SPX index never sends a timesale. So
    each option and share print arrives twice, and only the timesale counts.
  - Subscribing replays each symbol's last trade and sends placeholder
    records with an empty price. Placeholders are dropped here; replays are
    left to the caller (StreamSession's contract).
  - Every numeric field is a string; `date` is epoch ms. A frame may hold
    several newline-separated messages ("linebreak": true).
  - A timesale's sale conditions (`flag`, the same codes IBKR and
    tastytrade send, run together: "@F", "@4W", "7V", "@I") come only with
    "advancedDetails": true. "validOnly" (on unless sent false) leaves out
    every print not eligible to set the last price: odd lots, average-price
    and contingent prints. Probed 2026-12-21 on SPY, QQQ and NVDA for 90 s:
    2,081 timesales with it, 5,325 without (3,244 more, 54,622 shares,
    nearly all odd lots), none with a flag before advancedDetails. A `trade`
    still comes only for valid prints (none of 189 flagged, none of 2,702
    odd lots). So a subscription of shares alone (a stock-trades-only run)
    asks for them all; one with options keeps validOnly until what Tradier
    calls invalid in options is looked at. A share print whose conditions
    say it isn't a trade at that moment (core/saleconds.py) moves no price.
"""

import asyncio
import json
import math
import re
import threading
import time
from datetime import datetime, timedelta

import requests

from core import saleconds
from core.sessions import ET, in_extended_session, is_future
from .base import (Bars, Connector, ConnectorError, Field, OptionChains, QuoteBoard, Quotes, StreamSession,
                   TradeStream, board_checked, board_row, board_symbols, recorder_streams)

DEFAULT_BASE_URL = "https://api.tradier.com/v1"
QUOTE_CACHE_S = 10          # spans the page's roots -> refresh double fetch
BOARD_BATCH = 200           # symbols per /markets/quotes call (quote_board)
EXPIRATIONS_CACHE_S = 300   # changes once a day
OPEN_FILTER_TIMEOUT_S = 2.0
FILTER_PIN_S = 30 * 60      # how long to trust "this symbol needs `all`"
MAX_QUOTA_BLOCK_S = 120
# How far back /markets/timesales goes, in calendar days: 20 sessions of
# 1-minute bars, 40 of 5 and 15 (its refusal names the first allowed start,
# 2026-10-24). Daily bars go back years, from /markets/history.
TIMESALES_DAYS = {"1min": 28, "5min": 56, "15min": 56}

STREAM_URL = "wss://ws.tradier.com/v1/markets/events"
# /markets/quotes leaves `last` at the evening's close all night while bid and
# ask keep moving (probe on Mint 2026-12-10 00:47 ET: QQQ last 653.69 from
# 16:15, bid/ask 646.60/646.69). A last this much older than the quote and
# outside it gives way to the midpoint (_live_last).
STALE_LAST_MS = 60_000
MAX_MID_SPREAD = 0.02       # a spread wider than 2% of the price is no price either
# The stream's count cap, exact: 2,000 accepted, 2,001 refused (2026-09-30).
STREAM_MAX_SYMBOLS = 2_000
# Its size cap is 65,536 characters; the margin covers a longer session id or a
# change to the envelope without anyone having to re-probe.
STREAM_MAX_CHARS = 60_000
# Streams the recorder holds at once. An account allows about nine sessions
# (2026-10-26: ten opened together, the tenth refused with close 1007 "too many
# sessions requested"); six leaves room for reconnects. 12,000 symbols in all.
DEFAULT_RECORDER_STREAMS = 6
MAX_RECORDER_STREAMS = 8
# Messages are sized with a stand-in at least as long as a real session id (36).
_SIZING_SESSION_ID = "x" * 64
_OCC_RE = re.compile(r"^[A-Z]+\d{6}[CP]\d{8}$")

_QUOTA_RE = re.compile(r"quota violation", re.I)
_QUOTA_EXPIRES_RE = re.compile(r"expires\s+(\d{10,})", re.I)


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


class TradierConnector(Connector, Quotes, QuoteBoard, Bars, OptionChains, TradeStream):
    name = "tradier"
    title = "Tradier"
    notes = ("Tradier limits how many calls a key makes each minute. If the limit is reached, this "
             "connection stops asking until Tradier's minute resets.",)
    website = "https://tradier.com"
    fields = (
        Field("token", "API access token", secret=True, env="TRADIER_TOKEN"),
        Field("base_url", "API base URL", default=DEFAULT_BASE_URL, env="TRADIER_BASE_URL"),
        Field("recorder_streams", f"Recorder streams, {STREAM_MAX_SYMBOLS:,} contracts each "
              f"(Tradier allows about 9 an account; 1 to {MAX_RECORDER_STREAMS})",
              default=str(DEFAULT_RECORDER_STREAMS)),
    )

    def __init__(self, settings: dict):
        token = settings.get("token")
        if not token:
            raise ValueError("Tradier token is empty: enter your API access token")
        self.recorder_streams = recorder_streams(settings, DEFAULT_RECORDER_STREAMS,
                                                 MAX_RECORDER_STREAMS, "Tradier")
        self._base = (settings.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self._http = requests.Session()
        self._http.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})
        self._blocked_until = 0.0
        self._cache: dict[str, tuple[float, object]] = {}
        self._filter_pin: dict[str, float] = {}  # symbol -> when `all` was chosen
        self._lock = threading.Lock()

    # -- plumbing -----------------------------------------------------------

    def _get(self, path: str, params: dict, timeout: float = 30.0) -> dict:
        return self._request("get", path, params, timeout)

    def _request(self, method: str, path: str, params: dict, timeout: float = 30.0) -> dict:
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Tradier {path} skipped: quota exhausted, resets in {wait:.0f}s")
        try:
            res = getattr(self._http, method)(self._base + path, params=params, timeout=timeout)
        except requests.RequestException as e:
            raise ConnectorError(f"Tradier {path} failed: {e}") from e
        if not res.ok:
            body = res.text
            if res.status_code == 429 or (res.status_code == 400 and _QUOTA_RE.search(body)):
                m = _QUOTA_EXPIRES_RE.search(body)
                reset = int(m.group(1)) / 1000 if m else 0
                sane = time.time() < reset <= time.time() + MAX_QUOTA_BLOCK_S
                self._blocked_until = reset if sane else time.time() + 60
            raise ConnectorError(f"Tradier {path} failed ({res.status_code}): {body[:300]}")
        try:
            return res.json()
        except ValueError as e:
            raise ConnectorError(f"Tradier {path} sent a body that isn't JSON") from e

    def _cached(self, key: str, ttl: float, load):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (time.time(), value)
        return value

    # -- capabilities ---------------------------------------------------------

    def quote(self, symbol: str) -> dict:
        q = self._quote(symbol)
        return {"last": q["last"], "close": q["close"], "prevclose": q["prevclose"]}

    def quote_board(self, symbols: list[str]) -> dict[str, dict]:
        asked, out = board_symbols(symbols, "/"), {}
        names = list(asked)
        for i in range(0, len(names), BOARD_BATCH):
            data = self._get("/markets/quotes", {"symbols": ",".join(names[i:i + BOARD_BATCH]),
                                                 "greeks": "false"})
            for q in _as_list((data.get("quotes") or {}).get("quote")):
                if not isinstance(q, dict):
                    continue
                row = board_row(_live_last(q), _num(q.get("prevclose")))
                if row and q.get("symbol") in asked:
                    out[asked[q["symbol"]]] = row
        return board_checked(out, symbols, "Tradier")

    def option_roots(self, symbol: str) -> list[str]:
        # Tradier lists the roots on the underlying's quote.
        return self._quote(symbol)["roots"]

    def _quote(self, symbol: str) -> dict:
        def load():
            data = self._get("/markets/quotes", {"symbols": symbol, "greeks": "false"})
            q = _as_list((data.get("quotes") or {}).get("quote"))
            if not q:
                raise ConnectorError(f"no quote returned for {symbol}")
            q = q[0]
            roots = [r.strip() for r in (q.get("root_symbols") or symbol).split(",") if r.strip()]
            return {"last": _live_last(q), "close": q.get("close"),
                    "prevclose": q.get("prevclose"), "roots": roots or [symbol]}
        return self._cached(f"quote:{symbol}", QUOTE_CACHE_S, load)

    def expirations(self, symbol: str) -> list[str]:
        def load():
            data = self._get("/markets/options/expirations",
                             {"symbol": symbol, "includeAllRoots": "true", "strikes": "false"})
            return [str(d) for d in _as_list((data.get("expirations") or {}).get("date"))]
        return self._cached(f"expirations:{symbol}", EXPIRATIONS_CACHE_S, load)

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        data = self._get("/markets/options/chains",
                         {"symbol": symbol, "expiration": expiration, "greeks": "true"})
        out = []
        for o in _as_list((data.get("options") or {}).get("option")):
            g = o.get("greeks") or {}
            out.append({
                "symbol": o.get("symbol"),
                "root": o.get("root_symbol"),
                "expiration": o.get("expiration_date") or expiration,
                "strike": float(o["strike"]),
                "right": o.get("option_type"),
                "bid": o.get("bid") or 0,
                "ask": o.get("ask") or 0,
                "last": o.get("last"),
                "volume": o.get("volume") or 0,
                "open_interest": o.get("open_interest") or 0,
                "vendor_gamma": g.get("gamma"),
                "vendor_iv": g.get("mid_iv"),
            })
        return out

    intervals = ("1min", "5min", "15min", "daily")

    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        now = datetime.now(ET)
        if interval == "daily":
            data = self._get("/markets/history", {
                "symbol": symbol, "interval": "daily",
                "start": (now - timedelta(days=days)).strftime("%Y-%m-%d"),
                "end": now.strftime("%Y-%m-%d")})
            return [{"t": d["date"] + "T00:00:00", "o": d["open"], "h": d["high"], "l": d["low"],
                     "c": d["close"], "v": d.get("volume") or 0}
                    for d in _as_list((data.get("history") or {}).get("day"))
                    if None not in (d.get("open"), d.get("high"), d.get("low"), d.get("close"))]
        days = min(days, TIMESALES_DAYS[interval])
        params = {
            "symbol": symbol, "interval": interval,
            "start": (now - timedelta(days=days)).strftime("%Y-%m-%d 00:00"),
            "end": now.strftime("%Y-%m-%d %H:%M"),
        }

        if extended:   # `all` is 04:00-20:00 and, since 2026-12-06, overnight too
            raw = [b for b in self._timesales({**params, "session_filter": "all"}, 30.0)
                   if in_extended_session(datetime.fromisoformat(b["time"][:19]), is_future(symbol))]
            return [{"t": b["time"], "o": b["open"], "h": b["high"], "l": b["low"],
                     "c": b["close"], "v": b.get("volume") or 0} for b in raw]

        raw = []
        pinned = time.time() - self._filter_pin.get(symbol, 0) < FILTER_PIN_S
        if not pinned:
            try:
                raw = self._timesales({**params, "session_filter": "open"}, OPEN_FILTER_TIMEOUT_S)
            except ConnectorError:
                raw = []  # the known hang; fall through to `all`
        if not raw:
            # `all` includes extended hours, so trim to the cash session. Note it
            # drops SPX's 16:00-16:20 bars that `open` returns, which is why the
            # pin expires instead of sticking.
            if not pinned:
                self._filter_pin[symbol] = time.time()
            raw = [b for b in self._timesales({**params, "session_filter": "all"}, 30.0)
                   if "09:30" <= b["time"][11:16] <= "16:00"]

        return [{"t": b["time"], "o": b["open"], "h": b["high"], "l": b["low"],
                 "c": b["close"], "v": b.get("volume") or 0} for b in raw]

    def _timesales(self, params: dict, timeout: float) -> list[dict]:
        data = self._get("/markets/timesales", params, timeout=timeout)
        return _as_list((data.get("series") or {}).get("data"))

    def stream_fits(self, symbols: list[str]) -> bool:
        return (len(symbols) <= STREAM_MAX_SYMBOLS
                and len(_subscribe_message(symbols, _SIZING_SESSION_ID)) <= STREAM_MAX_CHARS)

    async def open_stream(self) -> StreamSession:
        import websockets  # only the recorder needs it

        body = await asyncio.to_thread(self._request, "post", "/markets/events/session", {})
        session_id = ((body or {}).get("stream") or {}).get("sessionid")
        if not session_id:
            raise ConnectorError(f"Tradier stream: no session id in {json.dumps(body)[:200]}")
        try:
            # Pings off: whether the stream answers them was never established,
            # and a missed pong would drop a healthy connection. The caller
            # watches for silence instead.
            ws = await websockets.connect(STREAM_URL, ping_interval=None, max_size=None,
                                          open_timeout=20)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            raise ConnectorError(f"Tradier stream: connect failed: {e}") from e
        return _TradierStream(ws, session_id)


# -- the stream -------------------------------------------------------------------

def _subscribe_message(symbols: list[str], session_id: str) -> str:
    """The exact text sent, so stream_fits sizes what is really sent. Sale
    conditions always; every print, odd lots included, when no option is in
    it (module docstring)."""
    msg = {"symbols": symbols, "sessionid": session_id,
           "filter": ["timesale", "trade"], "linebreak": True, "advancedDetails": True}
    if not any(_OCC_RE.match(s) for s in symbols):
        msg["validOnly"] = False
    return json.dumps(msg)


def _live_last(q: dict):
    """A quote's last price, or the bid/ask midpoint when the last trade is
    stale: over STALE_LAST_MS older than the bid or ask and outside them, as
    overnight, when the quote moves but `last` stays at the close. During the
    day the last is fresh and inside the spread, so it stands."""
    last, bid, ask = _num(q.get("last")), _num(q.get("bid")), _num(q.get("ask"))
    if not (last and bid and ask and 0 < bid <= ask) or bid <= last <= ask:
        return last if last is not None else q.get("last")
    mid = (bid + ask) / 2
    if ask - bid > MAX_MID_SPREAD * mid:
        return last
    traded = _num(q.get("trade_date")) or 0
    quoted = max(_num(q.get("bid_date")) or 0, _num(q.get("ask_date")) or 0)
    if quoted - traded < STALE_LAST_MS:
        return last
    return round(mid, 4)


def _num(s):
    if s is None or s == "":
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _print(msg: dict, kind: str) -> dict | None:
    """A timesale as a print event, or None if it isn't a real print."""
    price, size, ts = _num(msg.get("last")), _num(msg.get("size")), _num(msg.get("date"))
    if price is None or size is None or ts is None:
        return None
    if not math.isfinite(price) or price <= 0 or size <= 0 or ts <= 0:
        return None
    if msg.get("cancel") is True or msg.get("correction") is True:
        return None     # undoes or replaces an earlier print: not one more
    ev = {"kind": kind, "symbol": msg["symbol"], "ts_ms": int(ts), "price": price,
          "size": int(size), "bid": _num(msg.get("bid")), "ask": _num(msg.get("ask")),
          "exch": msg.get("exch") or None}
    # The timesale's sale-condition flag, raw, when it carries one.
    if isinstance(msg.get("flag"), str) and msg["flag"]:
        ev["cond"] = msg["flag"]
    return ev


def _tick(msg: dict) -> dict | None:
    """An underlying's trade or timesale as a price tick. No size check: the
    SPX index arrives as `trade` with size "0" (probed 2026-09-26)."""
    price = _num(msg.get("last"))
    if price is None:
        price = _num(msg.get("price"))
    ts = _num(msg.get("date"))
    if price is None or ts is None or not math.isfinite(price) or price <= 0 or ts <= 0:
        return None
    return {"kind": "tick", "symbol": msg["symbol"], "ts_ms": int(ts), "price": price}


def _events(msg, underlyings: frozenset) -> list[dict]:
    """One stream message -> its events, in StreamSession's shapes."""
    if not isinstance(msg, dict) or not isinstance(msg.get("symbol"), str):
        return [{"kind": "other"}]
    kind = msg.get("type")
    if msg["symbol"] in underlyings:
        tick = _tick(msg) if kind in ("trade", "timesale") else None
        if tick is not None and kind == "timesale" and saleconds.kind(msg.get("flag")) in saleconds.NOT_NOW:
            # An average-price or contingent print, at a price from elsewhere.
            share = _print(msg, "stock")
            return [share] if share else [{"kind": "other"}]
        if tick is None:
            # A placeholder `trade` is noise; anything else is counted.
            return [] if kind == "trade" else [{"kind": "other"}]
        # Only the timesale copy of a share print carries the quote; taking the
        # `trade` copy too would double every share.
        share = _print(msg, "stock") if kind == "timesale" else None
        return [tick, share] if share else [tick]
    if kind == "trade":
        return []  # an option's copy of its own timesale, without the quote
    if kind != "timesale" or not _OCC_RE.match(msg["symbol"]):
        return [{"kind": "other"}]
    p = _print(msg, "option")
    return [p] if p else [{"kind": "other"}]


class _TradierStream(StreamSession):
    def __init__(self, ws, session_id: str):
        self._ws = ws
        self._session_id = session_id
        self._underlyings = frozenset()

    async def subscribe(self, options: list[str], underlyings: list[str]) -> None:
        self._underlyings = frozenset(underlyings)
        symbols = sorted(set(options) | self._underlyings)
        try:
            await self._ws.send(_subscribe_message(symbols, self._session_id))
        except Exception as e:  # noqa: BLE001 -- any send failure is a lost connection
            raise ConnectorError(f"Tradier stream: subscribe failed: {e}") from e

    async def recv(self) -> list[dict]:
        try:
            frame = await self._ws.recv()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 -- closed, reset: the caller reconnects
            raise ConnectorError(f"Tradier stream: {type(e).__name__}: {e}") from e
        events = []
        for line in str(frame).split("\n"):
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                events.append({"kind": "other"})
                continue
            events.extend(_events(msg, self._underlyings))
        return events

    async def close(self) -> None:
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001 -- already gone
            pass
