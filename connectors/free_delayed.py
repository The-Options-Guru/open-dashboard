"""Yahoo Finance: delayed quotes, bars and option chains, with no account or
key. For members without a brokerage data connection. Off until the member
adds it on the Connections page themselves: Yahoo has no official API, and
its terms are theirs to accept.

Quirks worth knowing before editing (probed 2026-10-17):
  - The option and quote endpoints want a "crumb": visit fc.yahoo.com for the
    A3 cookie (the page itself is a 404), then /v1/test/getcrumb. A stale
    crumb is HTTP 401 "Invalid Crumb"; we fetch a new one and retry once.
    The chart endpoint needs neither.
  - Indices are "^SPX", "^RUT"... Yahoo has no options on futures.
  - Expirations are epoch seconds at 00:00 UTC of the expiration date, and a
    chain is asked for by that number. An unknown date gives an empty result.
  - One chain response holds every root for that date (SPX and SPXW on a
    monthly), told apart only by contractSymbol, which is already compact OCC.
    Nothing lists the roots up front, so root_expirations goes by the rules in
    MULTI_ROOT.
  - No greeks. Its impliedVolatility comes from the last trade and is junk
    on quiet contracts (1e-05), so it isn't passed on: the app solves IV and
    gamma from the bid/ask mid like it does for other sources.
  - Everything is delayed (options 15 minutes). An index's chart carries a
    volume that isn't the index's own; it is reported as 0. Bar prices come
    as float32 and are rounded.
  - Rate limits are HTTP 429 with no reset time; we stop calling for a minute.
"""

import calendar
import threading
import time
from datetime import date, datetime, timedelta, timezone

import requests

from core.sessions import ET, in_extended_session
from .base import (Bars, Connector, ConnectorError, OptionChains, QuoteBoard, Quotes, board_checked, board_row,
                   board_symbols)

BASE_URL = "https://query2.finance.yahoo.com"
COOKIE_URL = "https://fc.yahoo.com"
# Yahoo turns away requests that don't look like a browser.
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
QUOTE_CACHE_S = 10
BOARD_BATCH = 250           # symbols per /v7/finance/quote call (quote_board)
EXPIRATIONS_CACHE_S = 300
RATE_LIMIT_BLOCK_S = 60
# How far back each bar size goes, in calendar days (probed 2026-10-24: a
# 1-minute ask for 30 days is refused, 422; intraday ones stop at 60 days).
# Daily bars are stamped at the session's 09:30 ET open.
MAX_BAR_DAYS = {"1min": 7, "5min": 59, "15min": 59, "30min": 59, "daily": 3650}
YAHOO_INTERVAL = {"1min": "1m", "5min": "5m", "15min": "15m", "30min": "30m", "daily": "1d"}

INDICES = {"SPX", "NDX", "RUT", "VIX", "XSP", "DJX", "OEX", "XEO", "XND", "MRUT"}

# Index options listed under two roots: (the weekly root, which lists every
# expiration, and the standard root, which lists only the monthly).
MULTI_ROOT = {"SPX": ("SPXW", "SPX"), "RUT": ("RUTW", "RUT"), "NDX": ("NDXP", "NDX"),
              "VIX": ("VIXW", "VIX")}


def _vendor_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    if s.startswith("/"):
        raise ConnectorError(f"Yahoo has no options or quotes for futures ({s})")
    return "^" + s if s in INDICES else s


def _third_friday(d: date) -> bool:
    return d.weekday() == 4 and 15 <= d.day <= 21


def _is_monthly(symbol: str, d: date, listed: set[date]) -> bool:
    """Whether the standard root (SPX, not SPXW) lists expiration `d`."""
    if symbol == "VIX":
        # VIX's monthly is the Wednesday 30 days before the next month's third
        # Friday, a day earlier when that Wednesday is a holiday.
        return any(_third_friday(d + timedelta(days=n)) for n in (30, 31) if d.weekday() in (1, 2))
    if _third_friday(d):
        return True
    # A holiday on the third Friday (Good Friday) moves it to the Thursday.
    friday = d + timedelta(days=1)
    return d.weekday() == 3 and _third_friday(friday) and friday not in listed


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


class FreeDelayedConnector(Connector, Quotes, QuoteBoard, Bars, OptionChains):
    name = "free_delayed"
    title = "Yahoo Finance (delayed)"
    website = "https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html"
    notes = ("Free, no account or key. Yahoo has no official API: this reads the same pages "
             "its website does, for your own personal use, and it can stop working whenever "
             "Yahoo changes them.",
             "Delayed: option prices are about 15 minutes old. Connect a brokerage for live data.",
             "If Yahoo refuses (too many requests), this connection stops asking for a minute.",
             "No greeks from Yahoo: IV and gamma are worked out here from each option's bid and ask.")
    fields = ()

    def __init__(self, settings: dict):
        self._http = requests.Session()
        self._http.headers["User-Agent"] = USER_AGENT   # no Accept: the crumb is plain text (406)
        self._crumb = ""
        self._blocked_until = 0.0
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    # -- plumbing -----------------------------------------------------------

    def _fetch(self, url: str, params: dict):
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Yahoo skipped: rate limited, retrying in {wait:.0f}s")
        try:
            return self._http.get(url, params=params, timeout=20)
        except requests.RequestException as e:
            raise ConnectorError(f"Yahoo {url} failed: {e}") from e

    def _get(self, path: str, params: dict, crumb: bool = False) -> dict:
        for attempt in (1, 2):
            if crumb:
                params = {**params, "crumb": self._get_crumb(fresh=attempt == 2)}
            res = self._fetch(BASE_URL + path, params)
            if res.status_code == 401 and crumb and attempt == 1:
                continue   # stale crumb
            break
        if res.status_code == 429:
            self._blocked_until = time.time() + RATE_LIMIT_BLOCK_S
        if not res.ok:
            raise ConnectorError(f"Yahoo {path} failed ({res.status_code}): {res.text[:300]}")
        try:
            body = res.json()
        except ValueError as e:
            raise ConnectorError(f"Yahoo {path} sent a body that isn't JSON") from e
        if not isinstance(body, dict):
            raise ConnectorError(f"Yahoo {path} sent an unexpected body")
        return body

    def _get_crumb(self, fresh: bool = False) -> str:
        with self._lock:
            if self._crumb and not fresh:
                return self._crumb
        self._fetch(COOKIE_URL, {})   # sets the cookie; the page is a 404 either way
        res = self._fetch(BASE_URL + "/v1/test/getcrumb", {})
        crumb = res.text.strip() if res.ok else ""
        if res.status_code == 429:
            self._blocked_until = time.time() + RATE_LIMIT_BLOCK_S
        if not crumb or len(crumb) > 64 or "<" in crumb:
            raise ConnectorError(f"Yahoo gave no crumb ({res.status_code}): {res.text[:200]}")
        with self._lock:
            self._crumb = crumb
        return crumb

    def _cached(self, key: str, ttl: float, load):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (time.time(), value)
        return value

    def _options(self, symbol: str, date_param: int | None = None) -> dict | None:
        """One /v7/finance/options result, or None when Yahoo lists nothing."""
        params = {} if date_param is None else {"date": date_param}
        body = self._get(f"/v7/finance/options/{_vendor_symbol(symbol)}", params, crumb=True)
        result = (body.get("optionChain") or {}).get("result")
        if not isinstance(result, list):
            raise ConnectorError(f"Yahoo options for {symbol}: unexpected body")
        return result[0] if result and isinstance(result[0], dict) else None

    # -- capabilities ---------------------------------------------------------

    def quote(self, symbol: str) -> dict:
        vs = _vendor_symbol(symbol)

        def load():
            body = self._get("/v7/finance/quote", {"symbols": vs}, crumb=True)
            result = (body.get("quoteResponse") or {}).get("result") or []
            q = next((r for r in result if isinstance(r, dict) and r.get("symbol") == vs), None)
            if q is None or _num(q.get("regularMarketPrice")) is None:
                raise ConnectorError(f"no Yahoo quote for {symbol}")
            return {"last": _num(q.get("regularMarketPrice")), "close": None,
                    "prevclose": _num(q.get("regularMarketPreviousClose"))}
        return self._cached(f"quote:{vs}", QUOTE_CACHE_S, load)

    board_delayed = True

    def quote_board(self, symbols: list[str]) -> dict[str, dict]:
        asked, out = board_symbols(symbols, "-"), {}
        names = list(asked)
        for i in range(0, len(names), BOARD_BATCH):
            body = self._get("/v7/finance/quote", {"symbols": ",".join(names[i:i + BOARD_BATCH])}, crumb=True)
            for q in (body.get("quoteResponse") or {}).get("result") or []:
                if not isinstance(q, dict) or q.get("symbol") not in asked:
                    continue
                row = board_row(_num(q.get("regularMarketPrice")), _num(q.get("regularMarketPreviousClose")))
                if row:
                    cap = _num(q.get("marketCap"))
                    if cap and cap > 0:
                        row["market_cap"] = cap
                    out[asked[q["symbol"]]] = row
        return board_checked(out, symbols, "Yahoo")

    intervals = ("1min", "5min", "15min", "30min", "daily")

    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        daily = interval == "daily"
        vs = _vendor_symbol(symbol)
        now = int(time.time())
        start = now - min(max(days, 1), MAX_BAR_DAYS[interval]) * 86400
        body = self._get(f"/v8/finance/chart/{vs}", {"interval": YAHOO_INTERVAL[interval], "period1": start,
                                                     "period2": now,
                                                     "includePrePost": "true" if extended and not daily else "false"})
        try:
            result = body["chart"]["result"][0]
            times = result.get("timestamp") or []
            q = result["indicators"]["quote"][0]
            index = result.get("meta", {}).get("instrumentType") == "INDEX"
        except (KeyError, IndexError, TypeError) as e:
            raise ConnectorError(f"Yahoo chart for {symbol}: unexpected body") from e
        out = []
        for i, ts in enumerate(times):
            try:
                o, h, l, c = (_num(q[k][i]) for k in ("open", "high", "low", "close"))
                v = _num(q["volume"][i]) or 0
            except (KeyError, IndexError, TypeError):
                continue
            if None in (o, h, l, c):
                continue   # a bar with nothing traded is all nulls
            o, h, l, c = (round(x, 4) for x in (o, h, l, c))   # sent as float32: 7795.27001953125
            when = datetime.fromtimestamp(ts, ET)
            t = when.strftime("%Y-%m-%dT00:00:00" if daily else "%Y-%m-%dT%H:%M:%S")
            if daily or (in_extended_session(when) if extended else "09:30" <= t[11:16] <= "16:00"):
                out.append({"t": t, "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c,
                            "v": 0 if index else int(v)})
        return out

    def expirations(self, symbol: str) -> list[str]:
        vs = _vendor_symbol(symbol)

        def load():
            result = self._options(symbol)
            dates = (result or {}).get("expirationDates") or []
            out = sorted({datetime.fromtimestamp(d, timezone.utc).date().isoformat()
                          for d in dates if isinstance(d, int)})
            if not out:
                raise ConnectorError(f"Yahoo lists no option expirations for {symbol}")
            return out
        return self._cached(f"expirations:{vs}", EXPIRATIONS_CACHE_S, load)

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        listed = self.expirations(symbol)
        s = symbol.strip().upper()
        if s not in MULTI_ROOT:
            return {s: listed}
        weekly, standard = MULTI_ROOT[s]
        days = {date.fromisoformat(e) for e in listed}
        monthly = [e for e in listed if _is_monthly(s, date.fromisoformat(e), days)]
        out = {weekly: [e for e in listed if s != "VIX" or e not in monthly]}
        if monthly:
            out[standard] = monthly
        return {root: exps for root, exps in out.items() if exps}

    def option_roots(self, symbol: str) -> list[str]:
        return list(self.root_expirations(symbol))

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        try:
            day = date.fromisoformat(expiration)
        except ValueError as e:
            raise ConnectorError(f"not an expiration date: {expiration!r}") from e
        stamp = calendar.timegm(day.timetuple())
        result = self._options(symbol, stamp)
        groups = (result or {}).get("options") or []
        if not groups or groups[0].get("expirationDate") != stamp:
            return []   # Yahoo answers an unlisted date with nothing, or the nearest one
        out = []
        for right, key in (("call", "calls"), ("put", "puts")):
            for o in groups[0].get(key) or []:
                occ = o.get("contractSymbol")
                strike = _num(o.get("strike"))
                if not isinstance(occ, str) or len(occ) < 16 or strike is None:
                    continue
                out.append({
                    "symbol": occ,
                    "root": occ[:-15],
                    "expiration": expiration,
                    "strike": strike,
                    "right": right,
                    "bid": _num(o.get("bid")) or 0.0,
                    "ask": _num(o.get("ask")) or 0.0,
                    "last": _num(o.get("lastPrice")),
                    "volume": int(_num(o.get("volume")) or 0),
                    "open_interest": int(_num(o.get("openInterest")) or 0),
                    "vendor_gamma": None,
                    "vendor_iv": None,
                })
        return out
