"""tastytrade: quotes and option chains over its REST API, and live time & sales
and 5-minute bars (stocks, indices, futures) over its DXLink (dxFeed) WebSocket.

Credentials are the user's own OAuth app: a client secret and a refresh token
(the client id is optional for the token refresh). Everything here is read
only; the account's trading endpoints are never called.

Quirks worth knowing before editing (measured 2026-10-08):
  - Auth: POST /oauth/token (form: grant_type=refresh_token, refresh_token,
    client_secret[, client_id]) gives a Bearer access token for 900 s. The
    DXLink token comes from GET /api-quote-tokens (data.token, data.dxlink-url,
    good ~24 h); the URL is per token, so always use the one returned.
  - Chains: GET /option-chains/{underlying}/nested returns every expiration of
    every root in one call (SPX: items SPXW and SPX), ~2.5 MB for SPX. OCC
    symbols come padded ("SPXW  261008C07555000"); this connector reports them
    compact, as connectors/base.py asks.
  - Prices: GET /market-data/by-type takes at most 100 symbols per request
    (101 is a 400). For options (equity-option=...) it carries bid, ask, last,
    volume (a decimal string), open-interest (an int), gamma and volatility.
    Numbers are mostly strings.
  - DXLink: SETUP, then AUTH, and only after AUTH_STATE AUTHORIZED a
    CHANNEL_REQUEST (sent earlier, it fails "AUTH step missing"). Each side
    must hear from the other within keepaliveTimeout (60 s), so a KEEPALIVE is
    sent every 30 s whatever else is going on, and answered when received. A
    frame is at most 65,536 bytes, so subscriptions go out in chunks.
  - TimeAndSale on options carries bidPrice/askPrice at the print (every one
    of 894 sampled), plus the feed's own aggressorSide and a spreadLeg flag
    (16% of sampled prints). eventFlags was always 0. `type` is NEW,
    CORRECTION or CANCEL; only NEW prints are reported for now. Side by side
    with Tradier for 228 s on four 0DTE chains, the option tapes were the same
    tape: 79,193 of 79,193 fills matched, same ms timestamps, same exchange
    codes, same side by the recorder's quote rule.
  - Shares are different: TimeAndSale on SPY/QQQ came from exchange code "Q"
    only (997 of 997 sampled), and summed to 56% of the consolidated share
    volume Tradier's stream carried over the same minutes; on 2026-11-25
    Nasdaq was ~17% of SPY's shares by IBKR's whole tape
    (docs/feed-measurements.md). They're reported as `stock` events anyway
    since 2026-11-25 (owner's call, reversing the earlier "none"): a known
    partial tape, kept for comparison with IBKR's and Tradier's.
  - validTick is false on many small prints (odd lots); they are still real
    trades with real volume, as Tradier reports them, so they are kept.
  - Nasdaq's opening and closing crosses come twice: a summary print, then
    its pieces summing to it (2026-12-14); the pieces are dropped
    (_cross_piece). Only shares have them.
  - Trade events for an underlying arrive about once a second per symbol
    (conflated); NDX has them, though Tradier's stream sends none.
  - Stream symbols differ from OCC: ".SPXW261008C7555" (no padding, strike
    without trailing zeros, ".5" kept). Converted both ways here.

Bars (measured 2026-10-11, a Sunday evening): a Candle subscription to
"SPY{=5m}" with fromTime sends that history at once, then keeps the latest
bar live; 5 days came back as 803 SPY bars, 254 SPX (volume "NaN": an
index), 804 /ES. A future must be asked for by its contract, "/ESZ26:XCME"
(the "streamer-symbol" of the active month in /instruments/futures): the
continuous "/ES:XCME" sent only 11 bars of the last hour. And with
",tho=true": plain "/ESZ26:XCME{=5m}" stopped at 804 candles (back to
Tuesday evening, its last ones flagged TX_PENDING, nothing more in 10 s),
while "{=5m,tho=true}" sent all 1,104 back to Monday evening. For SPY it's the
other way round: tho=true sent only 157, plain all 1,049. A future's
history nobody has asked for lately gets no answer at all for ~20 s (/NQ:
nothing at 9 s and 20 s, all 1,104 at 23 s), and a subscription made in that
time never gets one; so no answer within CANDLE_FIRST_S is asked again on a
new connection, a few times. eventFlags mark the
history's end (SNAPSHOT_END, or SNAPSHOT_SNIP when it was cut short); a
REMOVE_EVENT is not a bar.

Other bar sizes (measured 2026-10-24, a Saturday): "{=1m}", "{=15m}",
"{=30m}" and "{=1d}" answer the same way. A subscription sends at most
8,000 candles, the newest: SPY's 1-minute bars, extended hours included,
reached back only 9 days, SPX's 25. Daily candles are stamped midnight UTC
of their session date (SPY's 2026-10-23 bar at 2026-10-23T00:00Z, which is
the evening before in Eastern time), so their date is read in UTC.

Futures and their options (measured 2026-10-18, Sunday 18:05 ET, the open):
  - GET /futures-option-chains/{product}/nested ("ES", no slash) lists every
    series of every expiration in one call (~1.9 MB for /ES, 53 series).
    Each expiration names its series ("option-root-symbol" E3A, EW4, ES...),
    settlement-type AM or PM, the future it's priced off ("/ESZ6"; a
    December weekly can be on March's), notional-value and display-factor,
    and per strike both the contract's symbol ("./ESZ6 E3AV6 261019C7715")
    and its stream symbol ("./E3AV26C7715:XCME"). notional-value /
    display-factor is the contract multiplier: /ES 50, /NQ 20, /MES 5,
    /RTY 50, /CL 1000, /GC 100, /ZN 1000, each the future's own.
  - They're reported as connectors/futures_options.py names them: compact
    OCC symbols under root `product` for an AM-settled series (the
    quarterly) and `product`+"W" for the PM-settled rest, so "/ES" lists
    ESW and ES, as through Schwab and TOS. Two PM series on one date (the
    micros' two Fridays) would share a root; the first in the listing is
    kept, as futures_options.py does.
  - /market-data/by-type takes them as future-option=<contract symbol>
    (bid, ask, last, volume, open-interest, gamma, volatility), and a
    future as future=/ESZ6.
  - TimeAndSale on /ESZ26:XCME is the whole tape, unlike shares: over 90 s
    the prints summed to 875 contracts and Trade's dayVolume rose by 875
    (5,589 -> 6,464). Exchange code "G" on every print, bid/ask on every
    one. So a future's prints are reported as `stock` events (its own
    tape), under the app's symbol, "/ES". Its options print with bid/ask
    too (81 prints on 26 contracts in the same 90 s).
  - A future streams as its active month's contract (the continuous
    "/ES:XCME" is thin; see bars above), so "/ES" is subscribed as the
    month that was active when the stream subscribed.
"""

import asyncio
import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

from core.sessions import ET, in_extended_session, is_future
from .base import (Bars, Connector, ConnectorError, QuotesRefused, Field, OptionChains, QuoteBoard, Quotes, StreamSession,
                   TradeStream, board_checked, board_row, board_symbols, recorder_streams)
from .futures_options import occ as occ_symbol

log = logging.getLogger("open-dashboard")

API_URL = "https://api.tastyworks.com"
MARKET_DATA_BATCH = 100      # the endpoint's cap, exact
MARKET_DATA_WORKERS = 4
# Connections kept open for reuse, and the most requests in flight at once:
# a request beyond them waits for a free connection (pool_block). Without the
# wait urllib3 opened a throwaway connection for each extra and dropped it
# ("Connection pool is full"), and every new connection reloads and parses
# the certificate bundle: with GEX refreshes overlapping on a busy morning
# that was half the app's CPU, a core pinned and requests timing out on an
# older laptop (Mint, 2026-11-09), and the request rate tripped tastytrade's
# 429s. One snapshot refresh is FETCH_WORKERS (core/snapshot.py, 5) chains,
# each priced in MARKET_DATA_WORKERS batches at once: 20, so a refresh runs at
# full width and overlapping ones take turns.
HTTP_POOL_SIZE = 20
# Over its rate limit, tastytrade answers 429 with an nginx HTML page and no
# Retry-After (seen 2026-10-16: a recorder restarted three times in 20
# minutes, each start pricing ~4,000 contracts in ~40 requests). Every request
# then pauses together and tries again a few times before giving up, rather
# than the batches piling more requests onto the limit.
RATE_LIMIT_WAITS_S = (2.0, 5.0, 15.0)
CHAIN_CACHE_S = 300          # strikes change once a day
QUOTE_CACHE_S = 10
BOARD_BATCH = 100           # symbols per /market-data/by-type call (its limit)
# A 403 on /market-data/: the login is good but the account gets no quotes.
# A member's unfunded account, 2026-12-21: its recorder's chain load then
# retried all day ("chain fetch failed ... (403)"), each try pricing every
# contract in batches of 100, until tastytrade answered 400 "too many
# attempts". A refusal is kept REFUSED_HOLD_S and not asked again meanwhile.
REFUSED_HOLD_S = 600
QUOTES_REFUSED = ("tastytrade refuses quotes to this account (403). tastytrade's API prices contracts only for "
                  "funded accounts. For option chains and quotes, add Yahoo Finance (free, delayed) or another "
                  "source on the Connections tab and pick it there")
TOKEN_MARGIN_S = 60          # refresh an access token this long before it expires
# The DXLink token from /api-quote-tokens is good ~24 h; it's kept and reused
# for this long, or until a stream refuses it. Fetching one for every chart
# load and every recorder reconnect made dozens a day (2026-11-09).
QUOTE_TOKEN_KEEP_S = 20 * 3600
# Live symbols per stream. Measured 2026-10-26: 25,000 is the cap (25,001 ->
# "Your subscription size is too big"), and subscribing has a rate limit of
# its own -- about 10,000 at once, then ~150 a second ("Your subscription rate
# is too high"). 8,000 goes out in one burst, well below both.
STREAM_MAX_SYMBOLS = 8_000
# Streams the recorder holds at once: no account cap was found (3 x 10,000,
# opened together, held). Two is 16,000 symbols; a futures run holds its own.
DEFAULT_RECORDER_STREAMS = 2
MAX_RECORDER_STREAMS = 3
SUBSCRIBE_CHUNK = 400        # symbols per FEED_SUBSCRIPTION frame (65,536-byte cap)
KEEPALIVE_S = 30
CHANNEL = 1
FUTURES_CACHE_S = 3600       # the active month changes a few times a year
CANDLE_QUIET_S = 2.0         # history over: nothing new for this long
CANDLE_FIRST_S = 8.0         # no history at all by then: ask again (module docstring)
CANDLE_TRIES, CANDLE_RETRY_S = 4, 3.0
CANDLE_MAX_S = 30.0
REMOVE_EVENT, SNAPSHOT_END, SNAPSHOT_SNIP = 0x2, 0x8, 0x10

_OCC_RE = re.compile(r"^([A-Z]+)\s*(\d{6})([CP])(\d{8})$")
_STREAMER_RE = re.compile(r"^\.([A-Z]+)(\d{6})([CP])(\d+(?:\.\d+)?)$")


def occ_compact(symbol: str) -> str:
    """'SPXW  261008C07555000' -> 'SPXW261008C07555000'."""
    return symbol.replace(" ", "")


def occ_to_streamer(occ: str) -> str | None:
    """'SPXW261008C07555000' -> '.SPXW261008C7555'; '...C00512500' -> '...C512.5'."""
    m = _OCC_RE.match(occ)
    if not m:
        return None
    strike = int(m[4]) / 1000
    text = f"{strike:.3f}".rstrip("0").rstrip(".")
    return f".{m[1]}{m[2]}{m[3]}{text}"


def streamer_to_occ(sym: str) -> str | None:
    """'.SPXW261008C7555' -> 'SPXW261008C07555000'."""
    m = _STREAMER_RE.match(sym)
    if not m:
        return None
    return f"{m[1]}{m[2]}{m[3]}{round(float(m[4]) * 1000):08d}"


def _unpriced(row: dict) -> dict:
    """A chain row with no quote: its open interest unknown, not zero."""
    return {**row, "open_interest": None}


def _num(v):
    """A finite float from a number or numeric string, else None ("NaN" too)."""
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class TastytradeConnector(Connector, Quotes, QuoteBoard, Bars, OptionChains, TradeStream):
    name = "tastytrade"
    title = "tastytrade"
    futures_capabilities = frozenset({"quotes", "option_chains", "bars"})
    notes = ("tastytrade limits how fast an app may ask. If it refuses, every request here waits and "
             "tries again a few times, rather than adding to the pile.",)
    streams_futures = True
    website = "https://tastytrade.com"
    fields = (
        Field("client_id", "OAuth client id", secret=True, env="TASTYTRADE_CLIENT_ID"),
        Field("client_secret", "OAuth client secret", secret=True, env="TASTYTRADE_CLIENT_SECRET"),
        Field("refresh_token", "Refresh token", secret=True, env="TASTYTRADE_REFRESH_TOKEN"),
        Field("base_url", "API base URL", default=API_URL),
        Field("recorder_streams", f"Recorder streams, {STREAM_MAX_SYMBOLS:,} contracts each "
              f"(1 to {MAX_RECORDER_STREAMS})", default=str(DEFAULT_RECORDER_STREAMS)),
    )

    def __init__(self, settings: dict):
        if not settings.get("client_secret") or not settings.get("refresh_token"):
            raise ValueError("tastytrade needs your OAuth client secret and refresh token")
        self.recorder_streams = recorder_streams(settings, DEFAULT_RECORDER_STREAMS,
                                                 MAX_RECORDER_STREAMS, "tastytrade")
        self._client_id = settings.get("client_id") or ""
        self._client_secret = settings["client_secret"]
        self._refresh_token = settings["refresh_token"]
        self._base = (settings.get("base_url") or API_URL).rstrip("/")
        self._http = requests.Session()
        self._http.mount("https://", requests.adapters.HTTPAdapter(
            pool_maxsize=HTTP_POOL_SIZE, pool_block=True))
        self._http.headers.update({"Accept": "application/json"})
        self._token = None
        self._token_expires = 0.0
        self._token_lock = threading.Lock()
        self._cache: dict[str, tuple[float, object]] = {}
        self._cache_lock = threading.Lock()
        self._limited_until = 0.0    # epoch s: requests wait until then (a 429)
        self._refused = None         # (until epoch s, message): quotes refused (a 403), not asked again
        # {compact OCC symbol: stream symbol} of every futures option a
        # chain() has reported: their stream symbols can't be worked out
        # from the OCC form (the series code is in them), so the stream
        # looks them up here.
        self._fop_streams: dict[str, str] = {}
        self._quote_token: tuple[str, str, float] | None = None   # (token, dxlink url, fetched at)

    # -- plumbing -----------------------------------------------------------

    def _access_token(self, force=False) -> str:
        with self._token_lock:
            if not force and self._token and time.time() < self._token_expires - TOKEN_MARGIN_S:
                return self._token
            form = {"grant_type": "refresh_token", "refresh_token": self._refresh_token,
                    "client_secret": self._client_secret}
            if self._client_id:
                form["client_id"] = self._client_id
            try:
                res = self._http.post(self._base + "/oauth/token", data=form, timeout=20)
            except requests.RequestException as e:
                raise ConnectorError(f"tastytrade login failed: {e}") from e
            if not res.ok:
                # Never echo the body's details into a message that might
                # carry a credential; the status says enough.
                raise ConnectorError(f"tastytrade login refused ({res.status_code})")
            body = self._json(res, "/oauth/token")
            if not body.get("access_token"):
                raise ConnectorError("tastytrade login: no access token in the response")
            self._token = body["access_token"]
            self._token_expires = time.time() + float(body.get("expires_in") or 900)
            return self._token

    def _wait_out_limit(self) -> None:
        """Sleep until a rate limit another request hit has passed."""
        while True:
            with self._cache_lock:
                left = self._limited_until - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 1.0))

    def _streamer(self) -> tuple[str, str]:
        """(DXLink token, its URL): the kept pair, or a fresh one from
        /api-quote-tokens once it's QUOTE_TOKEN_KEEP_S old or was dropped.
        The URL is per token, so the two are always kept together."""
        with self._cache_lock:
            kept = self._quote_token
        if kept and time.time() - kept[2] < QUOTE_TOKEN_KEEP_S:
            return kept[0], kept[1]
        data = self._get("/api-quote-tokens").get("data") or {}
        token, url = data.get("token"), data.get("dxlink-url")
        if not token or not url:
            raise ConnectorError("tastytrade: no streamer token or URL in /api-quote-tokens")
        with self._cache_lock:
            self._quote_token = (token, url, time.time())
        log.info("tastytrade streaming token fetched (kept up to %d h)", QUOTE_TOKEN_KEEP_S // 3600)
        return token, url

    def _drop_streamer(self) -> None:
        """Forget the kept DXLink token: a stream couldn't use it (expired,
        revoked, or its URL gone), so the next one fetches afresh."""
        with self._cache_lock:
            self._quote_token = None

    def _get(self, path: str, params=None, timeout: float = 30.0) -> dict:
        if path.startswith("/market-data/"):
            with self._cache_lock:
                refused = self._refused
            if refused and time.time() < refused[0]:
                raise QuotesRefused(refused[1])
        relogged = force = False
        waits = list(RATE_LIMIT_WAITS_S)
        while True:
            self._wait_out_limit()
            headers = {"Authorization": f"Bearer {self._access_token(force=force)}"}
            force = False
            try:
                res = self._http.get(self._base + path, params=params, headers=headers, timeout=timeout)
            except requests.RequestException as e:
                raise ConnectorError(f"tastytrade {path} failed: {e}") from e
            if res.status_code == 401 and not relogged:
                relogged = force = True
                continue  # token expired early or was revoked: log in again once
            if res.status_code == 401:
                raise ConnectorError(f"tastytrade {path}: unauthorized after logging in again")
            if res.status_code == 429:
                if not waits:
                    raise ConnectorError(f"tastytrade {path}: over tastytrade's rate limit (429), "
                                         "too many requests in a short time")
                with self._cache_lock:
                    self._limited_until = max(self._limited_until, time.time() + waits.pop(0))
                continue
            if not res.ok:
                body = res.text
                if "<html" in body[:200].lower():   # an error page: its title says enough
                    m = re.search(r"<title>(.*?)</title>", body, re.I | re.S)
                    body = m.group(1).strip() if m else "an error page"
                if res.status_code == 403 and path.startswith("/market-data/"):
                    message = QUOTES_REFUSED + f" (tastytrade said: {body[:200]})"
                    with self._cache_lock:
                        self._refused = (time.time() + REFUSED_HOLD_S, message)
                    raise QuotesRefused(message)
                raise ConnectorError(f"tastytrade {path} failed ({res.status_code}): {body[:200]}")
            return self._json(res, path)

    @staticmethod
    def _json(res, path):
        try:
            return res.json()
        except ValueError as e:
            raise ConnectorError(f"tastytrade {path} sent a body that isn't JSON") from e

    def _cached(self, key: str, ttl: float, load):
        with self._cache_lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = load()
        with self._cache_lock:
            self._cache[key] = (time.time(), value)
        return value

    def _nested(self, symbol: str) -> list[dict]:
        """The nested chain's items (one per root) for an underlying."""
        def load():
            data = self._get(f"/option-chains/{symbol}/nested")
            return (data.get("data") or {}).get("items") or []
        return self._cached(f"nested:{symbol}", CHAIN_CACHE_S, load)

    def _market_data(self, kind: str, symbols: list[str]) -> dict[str, dict]:
        """{symbol: item} from /market-data/by-type, in batches of 100 run
        side by side. `kind` is the endpoint's parameter: equity-option,
        index, equity."""
        batches = [symbols[i:i + MARKET_DATA_BATCH] for i in range(0, len(symbols), MARKET_DATA_BATCH)]

        def one(batch):
            data = self._get("/market-data/by-type", params={kind: batch})
            return (data.get("data") or {}).get("items") or []

        out = {}
        with ThreadPoolExecutor(max_workers=MARKET_DATA_WORKERS) as pool:
            for items in pool.map(one, batches):
                for it in items:
                    out[it.get("symbol")] = it
        return out

    # -- futures ----------------------------------------------------------------

    def _futures_series(self, symbol: str) -> list[dict]:
        """Every option series listed on a future ("/ES"), as
        {"root", "expiration", "multiplier", "strikes"}, the root named as
        connectors/futures_options.py names it (module docstring). Raises
        ConnectorError for a future with no options."""
        product = symbol[1:]

        def load():
            data = self._get(f"/futures-option-chains/{product}/nested").get("data") or {}
            out = []
            for chain in data.get("option-chains") or []:
                for e in chain.get("expirations") or []:
                    notional, factor = _num(e.get("notional-value")), _num(e.get("display-factor"))
                    if not e.get("expiration-date") or not notional or not factor:
                        continue
                    out.append({
                        "root": product if e.get("settlement-type") == "AM" else product + "W",
                        "expiration": e["expiration-date"],
                        "series": e.get("option-root-symbol") or "",
                        "multiplier": round(notional / factor, 6),
                        "strikes": e.get("strikes") or [],
                    })
            if not out:
                raise ConnectorError(f"no tastytrade options listed on {symbol}")
            # A stable order, so which of two series sharing a root and date
            # is kept never changes between calls.
            out.sort(key=lambda s: (s["expiration"], s["root"], s["series"]))
            return out
        return self._cached(f"futures-options:{product}", CHAIN_CACHE_S, load)

    def _future_chain(self, symbol: str, expiration: str) -> list[dict]:
        contracts, seen = [], set()  # (occ, contract symbol, stream symbol, root, strike, right)
        for s in self._futures_series(symbol):
            if s["expiration"] != expiration:
                continue
            for k in s["strikes"]:
                strike = _num(k.get("strike-price"))
                if strike is None:
                    continue
                for right in ("call", "put"):
                    occ = occ_symbol(s["root"], expiration, right[0].upper(), strike)
                    if k.get(right) and k.get(f"{right}-streamer-symbol") and occ not in seen:
                        seen.add(occ)
                        contracts.append((occ, k[right], k[f"{right}-streamer-symbol"], s["root"],
                                          strike, right))
        if not contracts:
            return []
        with self._cache_lock:
            self._fop_streams.update({c[0]: c[2] for c in contracts})
        try:
            data = self._market_data("future-option", [c[1] for c in contracts])
        except QuotesRefused as e:
            raise QuotesRefused(str(e), [_unpriced(self._chain_row(occ, root, expiration, strike, right, {}))
                                         for occ, _, _, root, strike, right in contracts]) from e
        return [self._chain_row(occ, root, expiration, strike, right, data.get(sym) or {})
                for occ, sym, _, root, strike, right in contracts]

    def _future_stream_symbol(self, symbol: str) -> str:
        """The stream symbol a future ("/ES") is subscribed as: its active
        month's contract ("/ESZ26:XCME")."""
        return self._bar_symbol(symbol)

    def _option_stream_symbol(self, occ: str) -> str | None:
        """The stream symbol of an option chain() reported: a futures
        option's from the chain, anything else from its OCC symbol."""
        with self._cache_lock:
            hit = self._fop_streams.get(occ)
        return hit or occ_to_streamer(occ)

    def _active_future(self, symbol: str) -> str:
        """"/ES" -> "/ESZ6", the active month as /market-data names it."""
        def load():
            data = self._get("/instruments/futures", params={"product-code[]": symbol[1:]})
            items = (data.get("data") or {}).get("items") or []
            active = [i for i in items if i.get("active-month") and i.get("symbol")]
            if not active:
                raise ConnectorError(f"no active tastytrade future for {symbol}")
            return active[0]["symbol"]
        return self._cached(f"future-month:{symbol}", FUTURES_CACHE_S, load)

    # -- capabilities -----------------------------------------------------------

    @staticmethod
    def _prev_close(q: dict, today: str | None = None) -> float | None:
        """The close before today's session. tastytrade's day summary can lag:
        on 2026-12-21 (a Monday, after the open) its summary-date was still
        the Friday, so `prev-close` was Thursday's close and `close` Friday's.
        While the summary is an earlier day than today (ET), its `close` is
        the last close; once it is today's, `prev-close` is."""
        today = today or datetime.now(ET).date().isoformat()
        summary = q.get("summary-date")
        close = _num(q.get("close"))
        if isinstance(summary, str) and summary[:10] < today and close:
            return close
        return _num(q.get("prev-close"))

    def quote_board(self, symbols: list[str]) -> dict[str, dict]:
        asked, out = board_symbols(symbols, "/"), {}
        names = list(asked)
        for i in range(0, len(names), BOARD_BATCH):
            data = self._get("/market-data/by-type", params={"equity": ",".join(names[i:i + BOARD_BATCH])})
            for q in (data.get("data") or {}).get("items") or []:
                if not isinstance(q, dict) or q.get("symbol") not in asked:
                    continue
                # last-mkt is the regular session's last; `last` moves after hours too.
                row = board_row(_num(q.get("last-mkt")) or _num(q.get("last")), self._prev_close(q))
                if row:
                    out[asked[q["symbol"]]] = row
        return board_checked(out, symbols, "tastytrade")

    def quote(self, symbol: str) -> dict:
        if is_future(symbol):
            month = self._active_future(symbol)

            def load_future():
                items = (self._get("/market-data/by-type", params={"future": month}).get("data") or {}).get("items") or []
                q = next((i for i in items if i.get("symbol") == month), None)
                if q is None:
                    raise ConnectorError(f"no tastytrade quote for {symbol} ({month})")
                return {"last": _num(q.get("last")) or _num(q.get("mark")), "close": _num(q.get("close")),
                        "prevclose": _num(q.get("prev-close"))}
            return self._cached(f"quote:{month}", QUOTE_CACHE_S, load_future)

        def load():
            # One request asks for the symbol as an index and as an equity;
            # only the right one comes back (SPX is an index, SPY an equity).
            data = self._get("/market-data/by-type", params={"index": symbol, "equity": symbol})
            items = [i for i in (data.get("data") or {}).get("items") or [] if i.get("symbol") == symbol]
            if not items:
                raise ConnectorError(f"no tastytrade quote for {symbol}")
            q = items[0]
            return {"last": _num(q.get("last")), "close": _num(q.get("close")),
                    "prevclose": self._prev_close(q)}
        return self._cached(f"quote:{symbol}", QUOTE_CACHE_S, load)

    def option_roots(self, symbol: str) -> list[str]:
        if is_future(symbol):
            # The PM-settled root first: the dailies, which are what's recorded.
            return sorted({s["root"] for s in self._futures_series(symbol)}, key=lambda r: (not r.endswith("W"), r))
        roots = [i.get("root-symbol") for i in self._nested(symbol) if i.get("root-symbol")]
        if not roots:
            raise ConnectorError(f"no tastytrade option chain for {symbol}")
        return roots

    def expirations(self, symbol: str) -> list[str]:
        if is_future(symbol):
            return sorted({s["expiration"] for s in self._futures_series(symbol)})
        return sorted({e["expiration-date"] for i in self._nested(symbol)
                       for e in i.get("expirations") or [] if e.get("expiration-date")})

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        if is_future(symbol):
            out: dict[str, set] = {}
            for s in self._futures_series(symbol):
                out.setdefault(s["root"], set()).add(s["expiration"])
            return {root: sorted(dates) for root, dates in out.items()}
        # The nested chain lists each root's own expirations.
        return {i["root-symbol"]: sorted({e["expiration-date"] for e in i.get("expirations") or []
                                          if e.get("expiration-date")})
                for i in self._nested(symbol) if i.get("root-symbol")}

    def option_terms(self, symbol: str) -> dict:
        if is_future(symbol):
            return {"multiplier": self._futures_series(symbol)[0]["multiplier"], "futures": True}
        return super().option_terms(symbol)

    @staticmethod
    def _chain_row(occ, root, expiration, strike, right, d) -> dict:
        return {
            "symbol": occ_compact(occ),
            "root": root,
            "expiration": expiration,
            "strike": float(strike),
            "right": right,
            "bid": _num(d.get("bid")) or 0,
            "ask": _num(d.get("ask")) or 0,
            "last": _num(d.get("last")),
            "volume": int(_num(d.get("volume")) or 0),
            "open_interest": int(_num(d.get("open-interest")) or 0),
            "vendor_gamma": _num(d.get("gamma")),
            "vendor_iv": _num(d.get("volatility")),
        }

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        if is_future(symbol):
            return self._future_chain(symbol, expiration)
        contracts = []  # (occ, root, strike, right)
        for item in self._nested(symbol):
            root = item.get("root-symbol")
            for e in item.get("expirations") or []:
                if e.get("expiration-date") != expiration:
                    continue
                for s in e.get("strikes") or []:
                    strike = _num(s.get("strike-price"))
                    for right in ("call", "put"):
                        if s.get(right) and strike is not None:
                            contracts.append((s[right], root, strike, right))
        if not contracts:
            return []
        try:
            data = self._market_data("equity-option", [c[0] for c in contracts])
        except QuotesRefused as e:
            raise QuotesRefused(str(e), [_unpriced(self._chain_row(occ, root, expiration, strike, right, {}))
                                         for occ, root, strike, right in contracts]) from e
        return [self._chain_row(occ, root, expiration, strike, right, data.get(occ) or {})
                for occ, root, strike, right in contracts]

    # -- bars -------------------------------------------------------------------------

    def _bar_symbol(self, symbol: str) -> str:
        """The DXLink symbol for bars: a future's active contract
        ("/ES" -> "/ESZ26:XCME"), anything else as it is."""
        if not symbol.startswith("/"):
            return symbol
        def load():
            data = self._get("/instruments/futures", params={"product-code[]": symbol[1:]})
            items = (data.get("data") or {}).get("items") or []
            active = [i for i in items if i.get("active-month") and i.get("streamer-symbol")]
            if not active:
                raise ConnectorError(f"no active tastytrade future for {symbol}")
            return active[0]["streamer-symbol"]
        return self._cached(f"future:{symbol}", FUTURES_CACHE_S, load)

    intervals = ("1min", "5min", "15min", "30min", "daily")

    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        daily = interval == "daily"
        streamer = self._bar_symbol(symbol)
        since_ms = int((time.time() - (days + 1) * 86400) * 1000)
        size = "1d" if daily else interval[:-3] + "m"
        # A future's trading hours only (module docstring), unless extended:
        # then its overnight session too. A stock's candles always include
        # extended hours, trimmed below when not wanted.
        tho = symbol.startswith("/") and not (extended and not daily)
        period = f"{{={size},tho=true}}" if tho else f"{{={size}}}"
        for attempt in range(CANDLE_TRIES):   # no answer at all: again (module docstring)
            if attempt:
                time.sleep(CANDLE_RETRY_S)
            candles = asyncio.run(self._candles(streamer + period, since_ms))
            if candles:
                break
        out = []
        for ms in sorted(candles):
            c = candles[ms]
            if daily:   # midnight UTC of the session date (module docstring)
                t = datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None)
                if t.weekday() > 4:
                    continue
            else:
                t = datetime.fromtimestamp(ms / 1000, ET)
                minute = t.hour * 60 + t.minute
                if not (in_extended_session(t, is_future(symbol)) if extended else
                        t.weekday() <= 4 and 9 * 60 + 30 <= minute < 16 * 60):
                    continue   # regular session only unless extended, as connectors/base.py asks
            o, h, lo, cl = (_num(c.get(k)) for k in ("open", "high", "low", "close"))
            if None in (o, h, lo, cl):
                continue
            out.append({"t": t.strftime("%Y-%m-%dT00:00:00" if daily else "%Y-%m-%dT%H:%M:%S"),
                        "o": o, "h": h, "l": lo, "c": cl, "v": _num(c.get("volume")) or 0})
        if not out:
            raise ConnectorError(f"no tastytrade bars for {symbol}")
        return out

    async def _candles(self, candle_symbol: str, since_ms: int) -> dict[int, dict]:
        """{time ms: Candle event} from `since_ms`, the history DXLink sends on
        subscribing (module docstring)."""
        import websockets
        token, url = await asyncio.to_thread(self._streamer)
        try:
            ws = await websockets.connect(url, ping_interval=None, max_size=None, open_timeout=20)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            self._drop_streamer()
            raise ConnectorError(f"tastytrade bars: connect failed: {e}") from e
        stream = _TastytradeStream(ws)
        candles: dict[int, dict] = {}
        try:
            try:
                await stream._handshake(token, {"Candle": _CANDLE_FIELDS})
            except (ConnectorError, asyncio.TimeoutError):
                self._drop_streamer()
                raise
            await stream._send({"type": "FEED_SUBSCRIPTION", "channel": CHANNEL, "add": [
                {"type": "Candle", "symbol": candle_symbol, "fromTime": since_ms}]})
            start = time.monotonic()
            deadline = start + CANDLE_MAX_S
            last_new = start
            while time.monotonic() < deadline:
                if not candles and time.monotonic() - start > CANDLE_FIRST_S:
                    break
                wait = CANDLE_QUIET_S - (time.monotonic() - last_new)
                if candles and wait <= 0:
                    break
                try:
                    msg = await asyncio.wait_for(stream._recv_json(), max(0.1, wait if candles else 1))
                except asyncio.TimeoutError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "KEEPALIVE":
                    await stream._send({"type": "KEEPALIVE", "channel": 0})
                elif msg.get("type") == "ERROR":
                    raise ConnectorError(f"tastytrade bars: {msg.get('error')}: {msg.get('message')}")
                elif msg.get("type") == "FEED_DATA":
                    done = False
                    for d in msg.get("data") or []:
                        if not isinstance(d, dict) or d.get("eventType") != "Candle":
                            continue
                        flags = int(_num(d.get("eventFlags")) or 0)
                        ts = _num(d.get("time"))
                        if ts is not None and not flags & REMOVE_EVENT:
                            candles[int(ts)] = d
                            last_new = time.monotonic()
                        done = done or bool(flags & (SNAPSHOT_END | SNAPSHOT_SNIP))
                    if done:
                        break
        finally:
            await stream.close()
        return candles

    # -- trade stream -------------------------------------------------------------

    def stream_fits(self, symbols: list[str]) -> bool:
        # Chunked subscribe frames remove the size cap; only the count binds.
        return len(symbols) <= STREAM_MAX_SYMBOLS

    async def open_stream(self) -> StreamSession:
        import websockets  # only the recorder needs it

        # The kept DXLink token, so a reconnect doesn't fetch another
        # (_streamer). One the stream can't use is dropped for the next try.
        token, url = await asyncio.to_thread(self._streamer)
        try:
            ws = await websockets.connect(url, ping_interval=None, max_size=None, open_timeout=20)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            self._drop_streamer()
            raise ConnectorError(f"tastytrade stream: connect failed: {e}") from e
        stream = _TastytradeStream(ws, self)
        try:
            await stream._handshake(token)
        except BaseException as e:
            if isinstance(e, (ConnectorError, asyncio.TimeoutError)):
                self._drop_streamer()
            await stream.close()
            raise
        return stream


# -- the stream -----------------------------------------------------------------

_TAS_FIELDS = ["eventType", "eventSymbol", "time", "price", "size", "bidPrice", "askPrice",
               "exchangeCode", "type", "validTick", "aggressorSide", "spreadLeg",
               "exchangeSaleConditions"]


def _cross_piece(d: dict) -> bool:
    """A piece of Nasdaq's opening or closing cross, sent on top of the cross's
    own summary print, so keeping both counts the cross twice. Measured on NVDA
    2026-12-14: the open came as one "@  Q" print of 1,957,748 shares, then
    "@O X" (round lots) and "@O x" (odd lots) pieces summing to exactly that;
    the close as "@  M" 14,624,737, then "@6 X" / "@6 x" pieces summing to it.
    The summary is kept (IBKR and the consolidated tape count the cross once)."""
    c = d.get("exchangeSaleConditions")
    return isinstance(c, str) and len(c) >= 4 and c[1] in "O6" and c[3] in "Xx"
_TRADE_FIELDS = ["eventType", "eventSymbol", "time", "price"]
_CANDLE_FIELDS = ["eventType", "eventSymbol", "time", "open", "high", "low", "close", "volume",
                  "eventFlags"]


def _print_event(d: dict, kind: str, symbol: str) -> dict | None:
    if d.get("type", "NEW") != "NEW":
        return None  # corrections and cancels: not handled yet
    price, size, ts = _num(d.get("price")), _num(d.get("size")), _num(d.get("time"))
    if price is None or size is None or ts is None or price <= 0 or size <= 0 or ts <= 0:
        return None
    ev = {"kind": kind, "symbol": symbol, "ts_ms": int(ts), "price": price, "size": int(size),
          "bid": _num(d.get("bidPrice")), "ask": _num(d.get("askPrice")),
          "exch": d.get("exchangeCode") or None}
    # Its sale conditions, raw: positions matter, "    " is a regular sale.
    cond = d.get("exchangeSaleConditions")
    if isinstance(cond, str) and cond:
        ev["cond"] = cond
    return ev


def _events(d, underlyings: dict, options: dict | None = None) -> list[dict]:
    """One FEED_DATA item -> its events, in StreamSession's shapes.
    `underlyings` is {stream symbol: the app's symbol} ("/ESZ26:XCME": "/ES";
    "SPY": "SPY"); `options` {stream symbol: OCC symbol} for those whose OCC
    symbol can't be read off the stream symbol (futures options)."""
    if not isinstance(d, dict):
        return [{"kind": "other"}]
    etype, sym = d.get("eventType"), d.get("eventSymbol")
    if not isinstance(sym, str):
        return [{"kind": "other"}]
    if sym in underlyings:
        app = underlyings[sym]
        if etype == "Trade":
            price, ts = _num(d.get("price")), _num(d.get("time"))
            if price is None or ts is None or price <= 0 or ts <= 0:
                return []
            return [{"kind": "tick", "symbol": app, "ts_ms": int(ts), "price": price}]
        if etype == "TimeAndSale":
            # A future's tape is whole; shares' is Nasdaq only (module docstring).
            if not app.startswith("/") and _cross_piece(d):
                return [{"kind": "other"}]
            p = _print_event(d, "stock", app)
            return [p] if p else [{"kind": "other"}]
        return [{"kind": "other"}]
    if etype != "TimeAndSale":
        return [{"kind": "other"}]
    occ = (options or {}).get(sym) or streamer_to_occ(sym)
    p = _print_event(d, "option", occ) if occ else None
    return [p] if p else [{"kind": "other"}]


class _TastytradeStream(StreamSession):
    def __init__(self, ws, conn=None):
        """`conn`: the connector, which knows a future's and a futures
        option's stream symbols. None for a stream that only reads bars."""
        self._ws = ws
        self._conn = conn
        self._underlyings: dict[str, str] = {}   # {stream symbol: app symbol}
        self._options: dict[str, str] = {}       # {stream symbol: OCC}, futures options only
        self._subscribed: list[dict] = []
        self._last_sent = time.monotonic()
        self._closed = False

    async def _send(self, msg: dict):
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as e:  # noqa: BLE001 -- any send failure is a lost connection
            raise ConnectorError(f"tastytrade stream: send failed: {e}") from e
        self._last_sent = time.monotonic()

    async def _recv_json(self):
        try:
            return json.loads(await self._ws.recv())
        except asyncio.CancelledError:
            raise
        except ValueError:
            return None
        except Exception as e:  # noqa: BLE001 -- closed, reset: the caller reconnects
            raise ConnectorError(f"tastytrade stream: {type(e).__name__}: {e}") from e

    async def _handshake(self, token: str, fields: dict | None = None):
        await self._send({"type": "SETUP", "channel": 0, "keepaliveTimeout": 60,
                          "acceptKeepaliveTimeout": 60, "version": "0.1-open-dashboard"})
        await self._send({"type": "AUTH", "channel": 0, "token": token})
        deadline = time.monotonic() + 20
        state = None
        while time.monotonic() < deadline:
            msg = await asyncio.wait_for(self._recv_json(), max(0.1, deadline - time.monotonic()))
            if not isinstance(msg, dict):
                continue
            t = msg.get("type")
            if t == "KEEPALIVE":
                await self._send({"type": "KEEPALIVE", "channel": 0})
            elif t == "ERROR":
                raise ConnectorError(f"tastytrade stream: {msg.get('error')}: {msg.get('message')}")
            elif t == "AUTH_STATE" and msg.get("state") == "AUTHORIZED" and state is None:
                state = "authorized"
                await self._send({"type": "CHANNEL_REQUEST", "channel": CHANNEL, "service": "FEED",
                                  "parameters": {"contract": "AUTO"}})
            elif t == "CHANNEL_OPENED" and msg.get("channel") == CHANNEL:
                await self._send({"type": "FEED_SETUP", "channel": CHANNEL, "acceptDataFormat": "FULL",
                                  "acceptEventFields": fields or {"TimeAndSale": _TAS_FIELDS,
                                                                  "Trade": _TRADE_FIELDS}})
                return
        raise ConnectorError("tastytrade stream: no authorized channel within 20s")

    async def subscribe(self, options: list[str], underlyings: list[str]) -> None:
        conn = self._conn
        under = {}
        for u in underlyings:
            if is_future(u):
                if conn is None:
                    continue
                try:   # the active month: a REST lookup, cached for an hour
                    under[await asyncio.to_thread(conn._future_stream_symbol, u)] = u
                except ConnectorError:
                    continue   # its options still record; it gets no spot
            else:
                under[u] = u
        self._underlyings = under
        streams = {}
        for o in options:
            s = conn._option_stream_symbol(o) if conn else occ_to_streamer(o)
            if s:
                streams[s] = o
        self._options = {s: o for s, o in streams.items() if streamer_to_occ(s) != o}
        subs = [{"symbol": s, "type": "TimeAndSale"} for s in streams]
        for s, app in sorted(under.items()):
            subs.append({"symbol": s, "type": "Trade"})
            subs.append({"symbol": s, "type": "TimeAndSale"})   # an index's is empty
        # Replace the previous subscription: remove what's gone, add what's new.
        before = {(x["symbol"], x["type"]) for x in self._subscribed}
        after = {(x["symbol"], x["type"]) for x in subs}
        gone = [{"symbol": s, "type": t} for s, t in sorted(before - after)]
        new = [{"symbol": s, "type": t} for s, t in sorted(after - before)]
        for key, items in (("remove", gone), ("add", new)):
            for i in range(0, len(items), SUBSCRIBE_CHUNK):
                await self._send({"type": "FEED_SUBSCRIPTION", "channel": CHANNEL,
                                  key: items[i:i + SUBSCRIBE_CHUNK]})
        self._subscribed = subs

    async def recv(self) -> list[dict]:
        while True:
            if time.monotonic() - self._last_sent >= KEEPALIVE_S:
                await self._send({"type": "KEEPALIVE", "channel": 0})
            # Wait only until our next keepalive is due, so the server never
            # goes longer than KEEPALIVE_S (plus a second) without hearing
            # from us, however the reads and sends happen to line up.
            due = KEEPALIVE_S - (time.monotonic() - self._last_sent)
            try:
                msg = await asyncio.wait_for(self._recv_json(), max(1.0, due))
            except asyncio.TimeoutError:
                continue  # quiet: loop round to send our keepalive
            if not isinstance(msg, dict):
                return [{"kind": "other"}]
            t = msg.get("type")
            if t == "FEED_DATA":
                events = []
                for d in msg.get("data") or []:
                    events.extend(_events(d, self._underlyings, self._options))
                return events
            if t == "KEEPALIVE":
                await self._send({"type": "KEEPALIVE", "channel": 0})
                return []
            if t == "ERROR" or (t == "AUTH_STATE" and msg.get("state") != "AUTHORIZED"):
                raise ConnectorError(f"tastytrade stream: {json.dumps(msg)[:200]}")
            return []  # FEED_CONFIG and other control messages

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001 -- already gone
            pass
