"""Finnhub (finnhub.io): headlines, the earnings calendar and company
profiles, with the user's own API key. Provides news, earnings_calendar and
company_profiles only.

Finnhub has quotes and a trade stream too, but they aren't offered here:
another connection already serves those, and each capability goes to the
first connection offering it, so adding Finnhub must not take them over.

Checked against a free key (October 2026):
  - 60 calls a minute. Over that it answers 429, and nothing more is asked
    for RATE_LIMIT_BLOCK_S (or its Retry-After); a premium-only endpoint
    answers 403, a bad key 401 ({"error": "Invalid API key."}).
  - Free: company-news, news, calendar/earnings, stock/earnings. Not free:
    press releases, news sentiment, the economic calendar.
  - company-news keeps only the latest ~250 headlines of a symbol, so a
    busy one's reach back a few days whatever the window asked; nothing
    older than about a year comes back at all.
  - Indices are Yahoo-style (^GSPC, ^NDX). Plain SPX is a ticker of its
    own, so the app's index symbols are mapped, and the E-mini futures to
    their index. Class shares are written with a dot (BRK.B).
  - An unknown news category answers with the general feed.
  - calendar/earnings stops at 1,500 rows a call, which a month in
    earnings season goes over, so a range is asked a week at a time, split
    further when a piece comes back full. With a symbol it lists only
    reports to come; the past quarters are in stock/earnings.
  - A company-news link is Finnhub's redirect to the article.
  - stock/profile2 is free, one symbol a call: name, finnhubIndustry ("N/A"
    for funds and shells), marketCapitalization in millions of `currency`.
    A sample of a week's earnings symbols, OTC ones too, all had one
    (2026-10-20). An unknown ticker answers {}.
"""

import re
import time
from datetime import date, datetime, timedelta

import requests

from .base import CompanyProfiles, Connector, ConnectorError, EarningsCalendar, Field, News, retry_after

BASE_URL = "https://finnhub.io/api/v1"
TIMEOUT_S = 15
RATE_LIMIT_BLOCK_S = 60     # after a 429, ask nothing for this long (or its Retry-After, up to 5 min)
CALENDAR_CAP = 1500     # rows calendar/earnings returns at most
CALENDAR_STEP = 7       # days asked for at once
# The app's index symbols, and futures on them, as Finnhub writes them.
INDICES = {"SPX": "^GSPC", "XSP": "^GSPC", "NDX": "^NDX", "NDXP": "^NDX",
           "RUT": "^RUT", "MRUT": "^RUT", "VIX": "^VIX", "DJX": "^DJI", "OEX": "^OEX", "XEO": "^OEX",
           "/ES": "^GSPC", "/MES": "^GSPC", "/NQ": "^NDX", "/MNQ": "^NDX", "/RTY": "^RUT",
           "/M2K": "^RUT", "/YM": "^DJI", "/MYM": "^DJI"}
TICKER = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
HOURS = {"bmo": 0, "dmh": 1, "amc": 2, "": 3}


class FinnhubConnector(Connector, News, EarningsCalendar, CompanyProfiles):
    name = "finnhub"
    title = "Finnhub (news, earnings)"
    website = "https://finnhub.io/terms-of-service"
    notes = ("Headlines, the earnings calendar and company profiles. The free key allows 60 calls a "
             "minute; if it's reached, this connection stops asking for a minute.",
             "A busy symbol's news reaches back only a few days: Finnhub keeps its latest 250 or so.")
    fields = (
        Field("api_key", "API key", secret=True, env="FINNHUB_API_KEY"),
    )
    categories = (("general", "Top headlines"), ("merger", "Mergers and acquisitions"),
                  ("forex", "Forex"), ("crypto", "Crypto"))
    # Of the free key's 60 a minute, leaving the News tab room.
    profiles_per_minute = 45

    def __init__(self, settings: dict):
        key = (settings.get("api_key") or "").strip()
        if not key:
            raise ValueError("Finnhub API key is empty")
        self._http = requests.Session()
        self._blocked_until = 0.0   # epoch s: after a 429, nothing is asked until then
        self._http.headers.update({"X-Finnhub-Token": key})

    def check(self) -> str:
        n = len(self.market_news("general"))
        week = self.earnings(date.today(), date.today() + timedelta(days=6))
        return f"{n} top headlines; {len(week)} earnings reports in the next 7 days"

    # -- news ----------------------------------------------------------------------

    def company_news(self, symbol: str, days: int) -> list[dict]:
        ticker = _ticker(symbol)
        if ticker is None:
            return []
        today = date.today()
        # Through tomorrow: Finnhub's dates are UTC, ahead of New York's at night.
        body = self._get("/company-news", {"symbol": ticker,
                                           "from": (today - timedelta(days=max(1, days))).isoformat(),
                                           "to": (today + timedelta(days=1)).isoformat()})
        return _headlines(body)

    def market_news(self, category: str) -> list[dict]:
        known = [c for c, _ in self.categories]
        return _headlines(self._get("/news", {"category": category if category in known else known[0]}))

    # -- earnings ------------------------------------------------------------------

    def earnings(self, start: date, end: date, symbol: str | None = None) -> list[dict]:
        if symbol is not None:
            ticker = _ticker(symbol)
            if ticker is None or ticker.startswith("^"):
                return []
            rows = self._calendar(start, end, ticker)
        else:
            rows, day = [], start
            while day <= end:
                last = min(end, day + timedelta(days=CALENDAR_STEP - 1))
                rows += self._calendar(day, last, None)
                day = last + timedelta(days=1)
        seen, out = set(), []
        for r in rows:
            row = _report(r)
            if row and (row["symbol"], row["date"]) not in seen:
                seen.add((row["symbol"], row["date"]))
                out.append(row)
        out.sort(key=lambda r: (r["date"], HOURS.get(r["hour"], 3), r["symbol"]))
        return out

    def earnings_history(self, symbol: str) -> list[dict]:
        ticker = _ticker(symbol)
        if ticker is None or ticker.startswith("^"):
            return []
        body = self._get("/stock/earnings", {"symbol": ticker})
        if not isinstance(body, list):
            raise ConnectorError("Finnhub stock/earnings: not a list")
        out = []
        for r in body:
            if not isinstance(r, dict) or not _iso(r.get("period")):
                continue
            out.append({"period": r["period"], "year": _int(r.get("year")), "quarter": _int(r.get("quarter")),
                        "eps_estimate": _num(r.get("estimate")), "eps_actual": _num(r.get("actual")),
                        "surprise_pct": _num(r.get("surprisePercent"))})
        out.sort(key=lambda r: r["period"], reverse=True)
        return out

    # -- company profiles ----------------------------------------------------------

    def company_profile(self, symbol: str) -> dict | None:
        ticker = _ticker(symbol)
        if ticker is None or ticker.startswith("^"):
            return None
        body = self._get("/stock/profile2", {"symbol": ticker})
        if not isinstance(body, dict):
            raise ConnectorError("Finnhub stock/profile2: not an object")
        name = str(body.get("name") or "").strip()
        if not name:
            return None
        cap = _num(body.get("marketCapitalization"))
        industry = str(body.get("finnhubIndustry") or "").strip()
        return {"name": name, "industry": "" if industry == "N/A" else industry,
                "market_cap": cap * 1e6 if cap else None,
                "currency": str(body.get("currency") or "").strip().upper()}

    def _calendar(self, start: date, end: date, ticker: str | None) -> list[dict]:
        q = {"from": start.isoformat(), "to": end.isoformat()}
        if ticker:
            q["symbol"] = ticker
        body = self._get("/calendar/earnings", q)
        rows = body.get("earningsCalendar") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ConnectorError("Finnhub calendar/earnings: no earningsCalendar")
        if len(rows) >= CALENDAR_CAP and end > start:
            # Cut short: ask for each half.
            mid = start + (end - start) // 2
            return self._calendar(start, mid, ticker) + self._calendar(mid + timedelta(days=1), end, ticker)
        return rows

    # -- HTTP ----------------------------------------------------------------------

    def _get(self, path: str, params: dict):
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Finnhub {path} skipped: over the rate limit (60 calls a minute), "
                                 f"asking again in {wait:.0f}s")
        try:
            res = self._http.get(BASE_URL + path, params=params, timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"Finnhub unreachable: {e}") from None
        if res.status_code == 401:
            raise ConnectorError("Finnhub refused the API key (401): check it on the Connections tab")
        if res.status_code == 403:
            raise ConnectorError(f"Finnhub {path}: not included in this key's plan (403)")
        if res.status_code == 429:
            self._blocked_until = time.time() + retry_after(res, RATE_LIMIT_BLOCK_S)
            raise ConnectorError("Finnhub rate limit reached (429): the free key allows 60 calls a minute; "
                                 f"pausing for {self._blocked_until - time.time():.0f}s")
        if res.status_code != 200:
            raise ConnectorError(f"Finnhub {path} answered {res.status_code}")
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"Finnhub {path}: not JSON") from None


def _ticker(symbol: str) -> str | None:
    """The app's symbol as Finnhub writes it; None for a future it has no
    index for."""
    s = (symbol or "").strip().upper()
    if s in INDICES:
        return INDICES[s]
    if not s or s.startswith("/"):
        return None
    return s.replace("/", ".").replace("-", ".")


def _headlines(body) -> list[dict]:
    if not isinstance(body, list):
        raise ConnectorError("Finnhub news: not a list")
    seen, out = set(), []
    for n in body:
        if not isinstance(n, dict):
            continue
        headline, url = str(n.get("headline") or "").strip(), str(n.get("url") or "").strip()
        published = _int(n.get("datetime"))
        if not headline or not url.startswith(("https://", "http://")) or not published:
            continue
        nid = str(n.get("id") or url)
        if nid in seen:
            continue
        seen.add(nid)
        related = str(n.get("related") or "")
        out.append({"id": nid, "published": published, "headline": headline,
                    "summary": str(n.get("summary") or "").strip(), "source": str(n.get("source") or "").strip(),
                    "url": url,
                    "symbols": [t for t in dict.fromkeys(x.strip() for x in related.split(",")) if TICKER.match(t)]})
    out.sort(key=lambda n: n["published"], reverse=True)
    return out


def _report(r) -> dict | None:
    if not isinstance(r, dict) or not _iso(r.get("date")) or not str(r.get("symbol") or "").strip():
        return None
    hour = str(r.get("hour") or "").lower()
    return {"symbol": str(r["symbol"]).strip(), "date": r["date"], "hour": hour if hour in HOURS else "",
            "quarter": _int(r.get("quarter")), "year": _int(r.get("year")),
            "eps_estimate": _num(r.get("epsEstimate")), "eps_actual": _num(r.get("epsActual")),
            "revenue_estimate": _num(r.get("revenueEstimate")), "revenue_actual": _num(r.get("revenueActual"))}


def _iso(v) -> bool:
    try:
        return isinstance(v, str) and bool(datetime.strptime(v, "%Y-%m-%d"))
    except ValueError:
        return False


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return float(v)


def _int(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return None
    return int(v)
