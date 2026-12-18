"""Cboe delayed quotes: option chains with greeks, open interest and volume,
quotes and bars, about 15 minutes old, with no account or key. For members
without a brokerage data connection, next to Yahoo. Off until the member
adds it on the Connections page themselves: these are the files Cboe's own
website reads, its terms allow personal non-commercial use, and they're
theirs to accept.

Quirks worth knowing before editing (probed 2026-11-10):
  - cdn.cboe.com redirects (307) to cdn-api.cboe.com; that host is asked
    directly. It wants a browser-like User-Agent.
  - Indices are "_SPX", "_NDX", "_RUT", "_VIX", "_XSP"...; stocks and ETFs
    plain, a class share with a dot (BRK.B). An unknown symbol is 403.
  - No CME futures and no options on them: options/ES.json is Eversource,
    the stock. The app's /ES-style symbols are refused here.
  - One file holds an underlying's whole chain, every root and expiration
    (SPX: 31,000 contracts, 14 MB, 0.3 s). It's kept CHAIN_CACHE_S and
    split by expiration, so a GEX refresh over many expirations costs one
    download; one download per symbol at a time.
  - Contract names are compact OCC already (SPXW261110C07500000). Roots
    come exactly: SPXW the dailies, SPX the monthlies, SPXO a few
    Wednesdays (AM-settled, VIX expiration days), NDXP/NDX, RUTW/RUT,
    VIXW/VIX. Adjusted contracts (B1SPY) have a digit in the root and a
    different deliverable, so they're left out.
  - iv is a fraction (0.28) and gamma per share, like the app's; deep in
    the money they're junk (iv 6.28), as from other vendors.
  - Bars: charts/intraday is today's 1-minute bars only (5-minute ones are
    built from them); charts/historical daily bars back decades. So bars are a second choice, after a source
    with history (Yahoo, a broker).
  - Timestamps in a file's "timestamp" are UTC; bar times are New York's.
"""

import re
import threading
import time
from datetime import date, datetime, timedelta

import requests

from core.sessions import ET
from .base import Bars, Connector, ConnectorError, OptionChains, Quotes

BASE_URL = "https://cdn-api.cboe.com/api/global/delayed_quotes"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
TIMEOUT_S = 60
CHAIN_CACHE_S = 60          # the data is 15 minutes old; a minute is plenty fresh
QUOTE_CACHE_S = 10
RATE_LIMIT_BLOCK_S = 60
INDICES = {"SPX", "NDX", "RUT", "VIX", "XSP", "DJX", "OEX", "XEO", "XND", "MRUT", "NDXP"}
OCC = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


def _vendor_symbol(symbol: str) -> str:
    s = (symbol or "").strip().upper()
    if not s or s.startswith("/"):
        raise ConnectorError(f"Cboe has no futures or options on futures ({s or 'no symbol'})")
    if s == "NDXP":
        s = "NDX"
    return "_" + s if s in INDICES else s.replace("/", ".").replace("-", ".")


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


class CboeConnector(Connector, Quotes, Bars, OptionChains):
    name = "cboe"
    title = "Cboe (delayed)"
    website = "https://www.cboe.com/terms"
    notes = ("Free, no account or key. Option chains with Cboe's own greeks, open interest and volume for "
             "indices (SPX, NDX, RUT, VIX, XSP), ETFs and stocks. Cboe has no official API for this: it "
             "reads the same files its website does, for your own personal, non-commercial use, and it can "
             "stop working whenever Cboe changes them.",
             "Delayed: prices are about 15 minutes old. Connect a brokerage for live data.",
             "No futures and no options on futures (/ES, /NQ): those need a brokerage connection.",
             "Charts: only today's 1- and 5-minute bars and daily bars, so another connection's bars are used "
             "first when there is one.")
    fields = ()
    intervals = ("1min", "5min", "daily")
    second_choice = ("bars",)

    def __init__(self, settings: dict):
        self._http = requests.Session()
        self._http.headers["User-Agent"] = USER_AGENT
        self._blocked_until = 0.0
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self._loading: dict[str, threading.Lock] = {}   # one download per file at a time

    # -- plumbing -----------------------------------------------------------

    def _get(self, path: str) -> dict:
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Cboe skipped: rate limited, retrying in {wait:.0f}s")
        try:
            res = self._http.get(f"{BASE_URL}/{path}", timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"Cboe {path} failed: {e}") from None
        if res.status_code == 429:
            self._blocked_until = time.time() + RATE_LIMIT_BLOCK_S
            raise ConnectorError("Cboe rate limit reached (429); pausing for a minute")
        if res.status_code in (403, 404):
            raise ConnectorError(f"Cboe has nothing at {path} ({res.status_code}): not a symbol it lists")
        if res.status_code != 200:
            raise ConnectorError(f"Cboe {path} answered {res.status_code}")
        try:
            body = res.json()
        except ValueError:
            raise ConnectorError(f"Cboe {path} sent a body that isn't JSON") from None
        if not isinstance(body, dict) or "data" not in body:
            raise ConnectorError(f"Cboe {path}: unexpected body")
        return body

    def _cached(self, key: str, ttl: float, load):
        with self._lock:
            hit = self._cache.get(key)
            gate = self._loading.setdefault(key, threading.Lock())
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        with gate:
            with self._lock:
                hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]   # loaded by another caller while this one waited
            value = load()
            with self._lock:
                if len(self._cache) > 100:
                    self._cache.clear()
                self._cache[key] = (time.time(), value)
            return value

    def _chains(self, symbol: str) -> dict[str, list[dict]]:
        """Every contract of `symbol`, {expiration: [chain rows]}."""
        vs = _vendor_symbol(symbol)

        def load():
            options = self._get(f"options/{vs}.json")["data"].get("options")
            if not isinstance(options, list):
                raise ConnectorError(f"Cboe options for {symbol}: no options list")
            out: dict[str, list[dict]] = {}
            for o in options:
                if not isinstance(o, dict):
                    continue
                m = OCC.match(str(o.get("option") or ""))
                if not m:
                    continue   # an adjusted contract (B1SPY...), or junk
                root, yy, mm, dd, cp, strike = m.groups()
                expiration = f"20{yy}-{mm}-{dd}"
                out.setdefault(expiration, []).append({
                    "symbol": m.group(0), "root": root, "expiration": expiration,
                    "strike": int(strike) / 1000, "right": "call" if cp == "C" else "put",
                    "bid": _num(o.get("bid")) or 0.0, "ask": _num(o.get("ask")) or 0.0,
                    "last": _num(o.get("last_trade_price")),
                    "volume": int(_num(o.get("volume")) or 0),
                    "open_interest": int(_num(o.get("open_interest")) or 0),
                    "vendor_gamma": _num(o.get("gamma")), "vendor_iv": _num(o.get("iv")),
                })
            if not out:
                raise ConnectorError(f"Cboe lists no options for {symbol}")
            return out
        return self._cached(f"chain:{vs}", CHAIN_CACHE_S, load)

    # -- capabilities ---------------------------------------------------------

    def quote(self, symbol: str) -> dict:
        vs = _vendor_symbol(symbol)

        def load():
            q = self._get(f"quotes/{vs}.json")["data"]
            last = _num(q.get("current_price")) if isinstance(q, dict) else None
            if last is None:
                raise ConnectorError(f"no Cboe quote for {symbol}")
            return {"last": last, "close": None, "prevclose": _num(q.get("prev_day_close"))}
        return self._cached(f"quote:{vs}", QUOTE_CACHE_S, load)

    def bars(self, symbol: str, days: int, interval: str = "5min", extended: bool = False) -> list[dict]:
        self.check_interval(interval)
        vs = _vendor_symbol(symbol)
        out = []
        if interval == "daily":
            first = (datetime.now(ET).date() - timedelta(days=max(days, 1))).isoformat()
            for b in self._get(f"charts/historical/{vs}.json")["data"] or []:
                if not isinstance(b, dict) or str(b.get("date")) < first:
                    continue
                o, h, l, c = (_num(_float(b.get(k))) for k in ("open", "high", "low", "close"))
                if None in (o, h, l, c) or not o:
                    continue   # an index's early years have no open
                out.append({"t": f"{b['date']}T00:00:00", "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c,
                            "v": 0 if vs.startswith("_") else int(_num(_float(b.get("volume"))) or 0)})
            return out
        for b in self._get(f"charts/intraday/{vs}.json")["data"] or []:
            p = b.get("price") if isinstance(b, dict) else None
            if not isinstance(p, dict):
                continue
            o, h, l, c = (_num(p.get(k)) for k in ("open", "high", "low", "close"))
            t = str(b.get("datetime") or "")
            if None in (o, h, l, c) or len(t) < 16:
                continue
            # Its stamp is the minute's end (the first is 09:31); the app's is the start.
            try:
                start = datetime.fromisoformat(t[:19]) - timedelta(minutes=1)
            except ValueError:
                continue
            vol = b.get("volume") if isinstance(b.get("volume"), dict) else {}
            out.append({"t": start.strftime("%Y-%m-%dT%H:%M:%S"),
                        "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c,
                        "v": int(_num(vol.get("stock_volume")) or 0)})
        return out if interval == "1min" else _five_minutes(out)

    def expirations(self, symbol: str) -> list[str]:
        return sorted(self._chains(symbol))

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        out: dict[str, set] = {}
        for expiration, rows in self._chains(symbol).items():
            for r in rows:
                out.setdefault(r["root"], set()).add(expiration)
        # The root listing the most expirations first (SPXW before SPX).
        return {root: sorted(days) for root, days in sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0]))}

    def option_roots(self, symbol: str) -> list[str]:
        return list(self.root_expirations(symbol))

    def chain(self, symbol: str, expiration: str) -> list[dict]:
        try:
            date.fromisoformat(expiration)
        except ValueError:
            raise ConnectorError(f"not an expiration date: {expiration!r}") from None
        return list(self._chains(symbol).get(expiration, []))


def _five_minutes(bars: list[dict]) -> list[dict]:
    """1-minute bars, oldest first, as 5-minute ones (09:30, 09:35...)."""
    out: list[dict] = []
    for b in bars:
        t = b["t"][:14] + f"{int(b['t'][14:16]) // 5 * 5:02d}:00"
        if out and out[-1]["t"] == t:
            last = out[-1]
            last.update(h=max(last["h"], b["h"]), l=min(last["l"], b["l"]), c=b["c"], v=last["v"] + b["v"])
        else:
            out.append({**b, "t": t})
    return out


def _float(v):
    """Cboe writes some numbers as strings ("752.69")."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
