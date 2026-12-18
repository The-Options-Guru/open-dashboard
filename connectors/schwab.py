"""Schwab: quotes, bars and option chains over its Market Data API
(the "Market Data Production" product of the user's own developer app).

Credentials are the user's own app: an App Key and App Secret, which don't
expire, and a login made through the browser (BrowserLogin), which does.
Everything here is read only; the Trader API's account and order endpoints
are never called.

Login (OAuth, authorization code):
  - The browser goes to /v1/oauth/authorize?client_id=<app key>&redirect_uri=
    <callback>. After the user approves, Schwab sends it to the callback URL
    registered on the app, with ?code=...; the callback must be https, so it
    can't be this app's own http address. The page that lands on doesn't
    load, and the user pastes its address back instead.
  - The code works for about 30 seconds. POST /v1/oauth/token (Basic auth with
    key:secret; grant_type=authorization_code, code, redirect_uri) trades it
    for an access token (30 minutes) and a refresh token (7 days, fixed: using
    it doesn't extend it). So the user logs in again once a week.
  - The login field keeps {"refresh_token", "issued"} as JSON, so the page can
    count down to the 7 days. Access tokens are kept in memory only; the
    dashboard and the recorder each get their own from the refresh token.

Market data quirks:
  - Indices are "$SPX", "$NDX", ...; this connector takes the app's plain
    "SPX" and adds the "$". Futures are "/ES"; a quote for "/ES" comes back
    keyed by the front month, "/ESZ26". Their price history covers the whole
    futures day (828 /ES bars in 5 days); kept to the cash session here, as
    the tastytrade connector does.
  - /chains lists contracts under callExpDateMap/putExpDateMap keyed
    "2030-01-02:12" (date:days) then by strike. OCC symbols come padded
    ("SPXW  300102C05000000"); reported compact. `volatility` is a percent,
    and undefined greeks are -999. Non-standard (adjusted) contracts are
    left out: their deliverable isn't 100 shares.
  - /expirationchain says which root lists each expiration: optionRoots is
    "SPX, SPXW" on a date both list.
  - /pricehistory candles are epoch ms bar starts; extended hours off. Minute
    bars come in 1, 5, 10, 15 and 30; daily ones need periodType "year".
    A daily candle is dated by its stamp's Eastern date. Neither the daily
    nor the 1, 15 and 30-minute bars have been checked against a live login
    yet (written 2026-10-24, while the login had run out).
  - Rate limit: 120 market data calls a minute (HTTP 429 past it). After a
    429 nothing more is asked for RATE_LIMIT_BLOCK_S (or the Retry-After it
    sends): calling straight back into a limit is what gets an app cut off.
    /quotes
    takes many symbols a call (400 answered whole); a symbol that doesn't
    exist is listed under "errors": {"invalidSymbols": [...]}.

Options on futures (checked live 2026-10-12): /chains refuses "/ES" (400),
and /expirationchain for it lists Eversource's, the stock "ES". But each
contract quotes: "./E2BX26C7900" (CME's series code, as in TOS without
":XCME"; connectors/futures_options.py) with bid, ask, last, volume, open
interest, and under `reference` its multiplier, underlying ("/ESZ26") and
expirationDate, midnight ET of the day it expires. No greeks or IV: GEX
prices them itself (Black-76). So expirations are found by quoting a few
round strikes of every series that might expire on each date, keeping
those whose expirationDate is that date, and strikes by quoting every
strike near the price, as the TOS RTD connector does.
"""

import base64
import json
import math
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from core.sessions import ET, in_extended_session, is_future, now_et, session_date_of
from .base import (Bars, BrowserLogin, Connector, ConnectorError, Field, OptionChains, QuoteBoard, Quotes,
                   board_checked, board_row, board_symbols, retry_after)
from .futures_options import FUTURES_OPTIONS, candidate_expirations, occ, series_option, strike_grid

API_URL = "https://api.schwabapi.com"
DEFAULT_CALLBACK = "https://127.0.0.1"
REFRESH_TOKEN_LIFE_S = 7 * 24 * 3600
ACCESS_MARGIN_S = 60        # refresh this long before the access token runs out
QUOTE_CACHE_S = 10
RATE_LIMIT_BLOCK_S = 60     # after a 429, ask nothing for this long (or its Retry-After, up to 5 min)
EXPIRATIONS_CACHE_S = 300
QUOTE_BATCH = 400           # symbols per /quotes call
FOP_EXPIRATIONS_CACHE_S = 3600   # which futures option series are listed
FOP_STRIKES_CACHE_S = 30 * 60    # which strikes an expiration lists
FOP_RANGE_PCT = 10.0        # where to look for strikes, either side of the price
FOP_STRIKES = 100           # listed strikes kept per root and expiration, nearest the price
# Cash indices the app names without Schwab's "$".
INDICES = {"SPX", "NDX", "RUT", "VIX", "XSP", "DJX", "OEX", "XEO", "XND", "MRUT", "NDXP"}


def _num(x):
    """A finite number, or None for Schwab's placeholders (-999, NaN, null)."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v != -999 else None


def _int(x) -> int:
    v = _num(x)
    return int(v) if v is not None and v > 0 else 0


def _vendor_symbol(symbol: str) -> str:
    s = symbol.strip().upper()
    return "$" + s if s in INDICES else s


def _futures_spec(symbol: str):
    spec = FUTURES_OPTIONS.get(symbol)
    if spec is None:
        raise ConnectorError(f"options on {symbol} aren't known here "
                             f"(only {', '.join(FUTURES_OPTIONS)})")
    return spec


def _et_date(ms) -> str | None:
    v = _num(ms)
    return datetime.fromtimestamp(v / 1000, ET).date().isoformat() if v else None


def _saved_login(value: str) -> dict:
    try:
        login = json.loads(value or "")
    except ValueError:
        return {}
    ok = isinstance(login, dict) and login.get("refresh_token") and isinstance(login.get("issued"), (int, float))
    return login if ok else {}


class SchwabConnector(Connector, Quotes, QuoteBoard, Bars, OptionChains, BrowserLogin):
    name = "schwab"
    title = "Schwab"
    futures_capabilities = frozenset({"quotes", "option_chains", "bars"})
    website = "https://developer.schwab.com"
    notes = ("Schwab allows 120 market data calls a minute. If it refuses, this connection stops "
             "asking for a minute.",
             "SPX option volume counts the regular session only. Other sources also count "
             "the overnight session (GTH), so Schwab's SPX volume is lower all day and reads "
             "0 before 9:30 ET.",)
    fields = (
        Field("app_key", "App Key", secret=True, env="SCHWAB_APP_KEY"),
        Field("app_secret", "App Secret", secret=True, env="SCHWAB_APP_SECRET"),
        Field("callback_url", "Callback URL (as on your Schwab app)", default=DEFAULT_CALLBACK),
        Field("login", "Schwab login", secret=True, login=True),
    )

    def __init__(self, settings: dict):
        self._key = settings.get("app_key") or ""
        self._secret = settings.get("app_secret") or ""
        if not self._key or not self._secret:
            raise ValueError("Schwab needs your app's App Key and App Secret "
                             "(developer.schwab.com, Dashboard, View Details)")
        self._callback = (settings.get("callback_url") or DEFAULT_CALLBACK).strip()
        self._login = _saved_login(settings.get("login") or "")
        self._http = requests.Session()
        self._blocked_until = 0.0   # epoch s: after a 429, nothing is asked until then
        self._http.headers.update({"Accept": "application/json"})
        self._access = ("", 0.0)     # token, when it runs out
        self._token_lock = threading.Lock()
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._fop_lock = threading.Lock()   # one futures options listing at a time
        self._fop_listed: dict = {}    # symbol -> (session day, when, {expiration: {root: series}})
        self._fop_contracts: dict = {}  # (symbol, expiration) -> (when, [(root, strike)])

    # -- logging in ------------------------------------------------------------

    def login_url(self, state: str) -> str:
        return f"{API_URL}/v1/oauth/authorize?" + urlencode(
            {"response_type": "code", "client_id": self._key, "redirect_uri": self._callback,
             "state": state})

    def finish_login(self, address: str, state: str) -> str:
        query = parse_qs(urlparse(address.strip()).query)
        code = (query.get("code") or [""])[0]
        if not code:
            raise ValueError("That address has no login code in it. After you approve on "
                             "Schwab's site, copy the whole address from the browser's address "
                             f"bar: it starts with {self._callback}")
        back = (query.get("state") or [""])[0]
        if back and state and back != state:
            raise ValueError("That address is from an earlier login: click Log in again")
        try:
            body = self._token({"grant_type": "authorization_code", "code": code,
                                "redirect_uri": self._callback})
        except ConnectorError as e:
            raise ConnectorError(f"{e}. The code in the address only works for about 30 "
                                 "seconds: log in again and paste the address straight away") from e
        self._login = {"refresh_token": body["refresh_token"], "issued": int(time.time())}
        return json.dumps(self._login)

    @classmethod
    def login_expires(cls, value: str) -> float | None:
        login = _saved_login(value)
        return login["issued"] + REFRESH_TOKEN_LIFE_S if login else None

    def _token(self, form: dict) -> dict:
        basic = base64.b64encode(f"{self._key}:{self._secret}".encode()).decode()
        try:
            res = self._http.post(f"{API_URL}/v1/oauth/token", data=form, timeout=30,
                                  headers={"Authorization": f"Basic {basic}"})
        except requests.RequestException as e:
            raise ConnectorError(f"Schwab login failed: {e}") from e
        if not res.ok:
            raise ConnectorError(f"Schwab refused the login ({res.status_code}): {res.text[:300]}")
        try:
            body = res.json()
        except ValueError as e:
            raise ConnectorError("Schwab's login answer isn't JSON") from e
        if not body.get("access_token") or not body.get("refresh_token"):
            raise ConnectorError("Schwab's login answer has no tokens in it")
        self._access = (body["access_token"], time.time() + float(body.get("expires_in") or 1800))
        return body

    def _access_token(self) -> str:
        with self._token_lock:
            token, until = self._access
            if token and time.time() < until - ACCESS_MARGIN_S:
                return token
            if not self._login:
                raise ConnectorError("Not logged in to Schwab yet: use Log in on the Connections tab")
            expires = self._login["issued"] + REFRESH_TOKEN_LIFE_S
            if time.time() >= expires:
                when = datetime.fromtimestamp(expires, ET).strftime("%a %b %d, %I:%M %p")
                raise ConnectorError(f"Your Schwab login ran out on {when} ET (they last 7 days): "
                                     "log in again on the Connections tab")
            try:
                body = self._token({"grant_type": "refresh_token",
                                    "refresh_token": self._login["refresh_token"]})
            except ConnectorError as e:
                raise ConnectorError(f"{e}. Log in again on the Connections tab") from e
            return body["access_token"]

    # -- plumbing --------------------------------------------------------------

    def _get(self, path: str, params: dict) -> dict:
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Schwab {path} skipped: over the rate limit (120 calls a minute), "
                                 f"asking again in {wait:.0f}s")
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self._access_token()}"}
            try:
                res = self._http.get(f"{API_URL}/marketdata/v1{path}", params=params,
                                     headers=headers, timeout=30)
            except requests.RequestException as e:
                raise ConnectorError(f"Schwab {path} failed: {e}") from e
            if res.status_code == 401 and attempt == 1:
                self._access = ("", 0.0)     # revoked early: get a fresh one, once
                continue
            if res.status_code == 429:
                self._blocked_until = time.time() + retry_after(res, RATE_LIMIT_BLOCK_S)
                raise ConnectorError(f"Schwab {path}: over the rate limit (120 calls a minute); "
                                     f"pausing for {self._blocked_until - time.time():.0f}s")
            if not res.ok:
                raise ConnectorError(f"Schwab {path} failed ({res.status_code}): {res.text[:300]}")
            try:
                body = res.json()
            except ValueError as e:
                raise ConnectorError(f"Schwab {path} sent a body that isn't JSON") from e
            if not isinstance(body, dict):
                raise ConnectorError(f"Schwab {path} sent something unexpected")
            return body
        raise ConnectorError(f"Schwab {path}: the login was refused (401)")

    def _cached(self, key: str, ttl: float, load):
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = load()
        with self._lock:
            self._cache[key] = (time.time(), value)
        return value

    # -- capabilities ------------------------------------------------------------

    def quote(self, symbol: str) -> dict:
        vs = _vendor_symbol(symbol)

        def load():
            data = self._get("/quotes", {"symbols": vs, "fields": "quote,regular",
                                         "indicative": "false"})
            item = data.get(vs)
            if item is None and len(data) == 1:
                item = next(iter(data.values()))   # "/ES" comes back as "/ESZ26"
            q = item.get("quote") if isinstance(item, dict) else None
            if not isinstance(q, dict):
                raise ConnectorError(f"no Schwab quote for {symbol}")
            regular = item.get("regular") or {}
            out = {"last": _num(q.get("lastPrice")),
                   "close": _num(regular.get("regularMarketLastPrice")),
                   "prevclose": _num(q.get("closePrice"))}
            if not any(out.values()):
                raise ConnectorError(f"Schwab's quote for {symbol} has no price")
            return out
        return dict(self._cached(f"quote:{vs}", QUOTE_CACHE_S, load))

    def quote_board(self, symbols: list[str]) -> dict[str, dict]:
        asked, out = board_symbols(symbols, "/"), {}
        for name, item in self._quotes(list(asked), "quote,regular").items():
            q = item.get("quote") if isinstance(item.get("quote"), dict) else {}
            regular = item.get("regular") if isinstance(item.get("regular"), dict) else {}
            # The regular session's last; lastPrice moves after hours too.
            row = board_row(_num(regular.get("regularMarketLastPrice")) or _num(q.get("lastPrice")),
                            _num(q.get("closePrice")))
            if row and name in asked:
                out[asked[name]] = row
        return board_checked(out, symbols, "Schwab")

    def _quotes(self, symbols: list[str], fields: str) -> dict:
        """{symbol: item} for those of `symbols` that exist, in batches."""
        out = {}
        for i in range(0, len(symbols), QUOTE_BATCH):
            data = self._get("/quotes", {"symbols": ",".join(symbols[i:i + QUOTE_BATCH]),
                                         "fields": fields})
            out.update({k: v for k, v in data.items() if k != "errors" and isinstance(v, dict)})
        return out

    def _spot(self, symbol: str) -> float:
        q = self.quote(symbol)
        spot = q["last"] or q["prevclose"]
        if not spot:
            raise ConnectorError(f"no Schwab price for {symbol}")
        return spot

    def option_terms(self, symbol: str) -> dict:
        if symbol in FUTURES_OPTIONS:
            return {"multiplier": FUTURES_OPTIONS[symbol].multiplier, "futures": True}
        return super().option_terms(symbol)

    def _expiration_list(self, symbol: str) -> list[tuple[str, list[str]]]:
        """[(ISO date, [roots])], soonest first."""
        if symbol.startswith("/"):
            return [(exp, list(series)) for exp, series in self._futures_listed(symbol).items()]
        vs = _vendor_symbol(symbol)

        def load():
            data = self._get("/expirationchain", {"symbol": vs})
            out = {}
            for e in data.get("expirationList") or []:
                if not isinstance(e, dict) or not e.get("expirationDate"):
                    continue
                date = str(e["expirationDate"])[:10]
                roots = [r.strip() for r in str(e.get("optionRoots") or symbol).split(",") if r.strip()]
                out.setdefault(date, [])
                out[date] += [r for r in roots if r not in out[date]]
            if not out:
                raise ConnectorError(f"Schwab lists no option expirations for {symbol}")
            return sorted(out.items())
        return self._cached(f"expirations:{vs}", EXPIRATIONS_CACHE_S, load)

    def option_roots(self, symbol: str) -> list[str]:
        roots = []
        for _, rs in self._expiration_list(symbol):
            roots += [r for r in rs if r not in roots]
        return roots

    def expirations(self, symbol: str) -> list[str]:
        return [exp for exp, _ in self._expiration_list(symbol)]

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        by_root: dict[str, list[str]] = {}
        for exp, roots in self._expiration_list(symbol):
            for r in roots:
                by_root.setdefault(r, []).append(exp)
        return by_root

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        if symbol.startswith("/"):
            return self._futures_chain(symbol, expiration)
        data = self._get("/chains", {"symbol": _vendor_symbol(symbol), "contractType": "ALL",
                                     "strategy": "SINGLE", "includeUnderlyingQuote": "false",
                                     "fromDate": expiration, "toDate": expiration})
        out = []
        for side, right in (("callExpDateMap", "call"), ("putExpDateMap", "put")):
            for key, strikes in (data.get(side) or {}).items():
                if key.split(":")[0] != expiration or not isinstance(strikes, dict):
                    continue
                for contracts in strikes.values():
                    for o in contracts or []:
                        row = _contract(o, right, expiration)
                        if row:
                            out.append(row)
        return out

    # -- options on futures (see the module docstring) -----------------------------

    def _futures_listed(self, symbol: str) -> dict[str, dict[str, str]]:
        """{expiration: {root: series prefix}}, e.g. {"2026-10-13": {"ESW":
        "./E2BV26"}}. From the futures session's date: after 18:00 ET,
        tomorrow's."""
        spec = _futures_spec(symbol)
        today = date.fromisoformat(session_date_of(now_et(), futures=True))
        with self._fop_lock:
            hit = self._fop_listed.get(symbol)
            if hit and hit[0] == today and time.time() - hit[1] < FOP_EXPIRATIONS_CACHE_S:
                return hit[2]
            spot = self._spot(symbol)
            # A few round strikes, one of which every series lists: the coarse
            # ones for far quarterlies, the finer for the dailies.
            strikes = sorted({round(spot / m) * m for m in (1000, 500, 100)} - {0})
            probes: dict[str, list] = {}
            for exp in candidate_expirations(today):
                for root, code in spec.series(date.fromisoformat(exp)):
                    for k in strikes:
                        probes.setdefault(series_option((f"./{code}", ""), "C", k), []).append(
                            (exp, root, f"./{code}"))
            answers = self._quotes(list(probes), "reference")
            listed: dict[str, dict[str, str]] = {}
            for sym, candidates in probes.items():
                # An answer proves only the date it names: one code can stand
                # for a Thursday and the Friday after (a holiday).
                ref = (answers.get(sym) or {}).get("reference") or {}
                named = _et_date(ref.get("expirationDate"))
                for exp, root, prefix in candidates:
                    if named == exp:
                        listed.setdefault(exp, {}).setdefault(root, prefix)
            if not listed:
                raise ConnectorError(f"Schwab lists no options on {symbol}")
            listed = dict(sorted(listed.items()))
            self._fop_listed[symbol] = (today, time.time(), listed)
            return listed

    def _futures_contracts(self, symbol: str, expiration: str, series: dict) -> list[tuple]:
        """[(root, strike)]: each root's FOP_STRIKES listed strikes nearest
        the price, within FOP_RANGE_PCT."""
        key = (symbol, expiration)
        hit = self._fop_contracts.get(key)
        if hit and time.time() - hit[0] < FOP_STRIKES_CACHE_S:
            return hit[1]
        spot = self._spot(symbol)
        probes = {series_option((prefix, ""), "C", k): (root, k)
                  for root, prefix in series.items() for k in strike_grid(spot, FOP_RANGE_PCT)}
        answers = self._quotes(list(probes), "reference")
        found = []
        for root in series:
            near = sorted((k for sym, (r, k) in probes.items() if r == root and sym in answers),
                          key=lambda k: abs(k - spot))
            found += [(root, k) for k in near[:FOP_STRIKES]]
        found.sort()
        self._fop_contracts[key] = (time.time(), found)
        return found

    def _futures_chain(self, symbol: str, expiration: str) -> list[dict]:
        series = self._futures_listed(symbol).get(expiration)
        if not series:
            return []
        syms = {series_option((series[root], ""), right, k): (root, k, right)
                for root, k in self._futures_contracts(symbol, expiration, series) for right in "CP"}
        answers = self._quotes(list(syms), "quote")
        out = []
        for sym, (root, k, right) in syms.items():
            q = (answers.get(sym) or {}).get("quote")
            if not isinstance(q, dict):
                continue
            out.append({
                "symbol": occ(root, expiration, right, k),
                "root": root,
                "expiration": expiration,
                "strike": float(k),
                "right": "call" if right == "C" else "put",
                "bid": max(_num(q.get("bidPrice")) or 0.0, 0.0),
                "ask": max(_num(q.get("askPrice")) or 0.0, 0.0),
                "last": _num(q.get("lastPrice")),
                "volume": _int(q.get("totalVolume")),
                "open_interest": _int(q.get("openInterest")),
                "vendor_gamma": None,   # Schwab has none for these
                "vendor_iv": None,
            })
        return out

    # -- bars -----------------------------------------------------------------------

    intervals = ("1min", "5min", "15min", "30min", "daily")

    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        daily = interval == "daily"
        now = datetime.now(ET)
        data = self._get("/pricehistory", {
            "symbol": _vendor_symbol(symbol),
            **({"periodType": "year", "frequencyType": "daily", "frequency": 1} if daily else
               {"periodType": "day", "frequencyType": "minute", "frequency": int(interval[:-3])}),
            "startDate": int((now - timedelta(days=days)).timestamp() * 1000),
            "endDate": int(now.timestamp() * 1000),
            "needExtendedHoursData": "true" if extended and not daily else "false",
        })
        out = []
        for c in data.get("candles") or []:
            t, o, h, l, cl = (_num(c.get(k)) for k in ("datetime", "open", "high", "low", "close"))
            if None in (t, o, h, l, cl):
                continue
            when = datetime.fromtimestamp(t / 1000, ET)
            if daily:
                out.append({"t": when.strftime("%Y-%m-%dT00:00:00"), "o": o, "h": h, "l": l, "c": cl,
                            "v": _int(c.get("volume"))})
                continue
            stamp = when.strftime("%Y-%m-%dT%H:%M:%S")
            if (in_extended_session(when, is_future(symbol)) if extended
                    else "09:30" <= stamp[11:16] < "16:00"):
                out.append({"t": stamp, "o": o, "h": h, "l": l, "c": cl, "v": _int(c.get("volume"))})
        out.sort(key=lambda b: b["t"])
        return out


def _contract(o, right: str, expiration: str) -> dict | None:
    """One /chains contract in base.py's shape, or None to leave it out."""
    if not isinstance(o, dict) or o.get("nonStandard"):
        return None
    symbol = str(o.get("symbol") or "").replace(" ", "")
    strike = _num(o.get("strikePrice"))
    if len(symbol) < 16 or strike is None:
        return None
    iv = _num(o.get("volatility"))
    return {
        "symbol": symbol,
        "root": o.get("optionRoot") or symbol[:-15],
        "expiration": expiration,
        "strike": float(strike),
        "right": right,
        "bid": max(_num(o.get("bid")) or 0.0, 0.0),
        "ask": max(_num(o.get("ask")) or 0.0, 0.0),
        "last": _num(o.get("last")),
        "volume": _int(o.get("totalVolume")),
        "open_interest": _int(o.get("openInterest")),
        "vendor_gamma": _num(o.get("gamma")),
        "vendor_iv": iv / 100 if iv is not None and iv > 0 else None,
    }
