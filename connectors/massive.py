"""Massive (massive.com, formerly Polygon.io): headlines, with the user's own
API key. Provides news only.

Massive has bars, option chains and futures too, but a free (Basic) key
gets only end-of-day bars, which another connection already serves better,
so only its news is offered here.

Checked against a free key (November 2026):
  - 5 calls a minute. Over that it answers 429, and nothing more is asked
    for RATE_LIMIT_BLOCK_S (or its Retry-After); a bad key answers 401, a
    plan without an endpoint 403 (NOT_AUTHORIZED).
  - The key goes in an Authorization: Bearer header, not the apiKey
    parameter, so it never ends up in a logged address.
  - /v2/reference/news is free: up to 1000 headlines a call, newest first
    with order=desc, by ticker or for the whole market. History reaches
    back two years or more (AAPL from November 2024 came back). Publishers
    are fewer than Finnhub's: Benzinga, The Motley Fool, Zacks,
    Investing.com, GlobeNewswire.
  - Each headline carries "insights": a sentiment per ticker it mentions
    (positive, neutral, negative) with the reasoning, passed on as the
    headline's "sentiment". Massive's own model writes them, not the
    publisher. Seen ones were all three tones; any other is left out.
  - News is by stock ticker; indices have none, so the app's index
    symbols, and futures on them, get the ETF that tracks the index.
  - published_utc is ISO 8601 UTC ("2026-11-07T14:07:01Z").
"""

import re
import time
from datetime import datetime, timedelta, timezone

import requests

from .base import Connector, ConnectorError, Field, News, retry_after

BASE_URL = "https://api.massive.com"
TIMEOUT_S = 15
RATE_LIMIT_BLOCK_S = 60     # after a 429, ask nothing for this long (or its Retry-After, up to 5 min)
LIMIT = 1000                # headlines a call, the most it gives
MARKET_LIMIT = 100          # the market feed: the latest, not a day's worth
# The app's index symbols, and futures on them, as the ETF that tracks them.
INDICES = {"SPX": "SPY", "XSP": "SPY", "NDX": "QQQ", "NDXP": "QQQ", "RUT": "IWM", "MRUT": "IWM",
           "DJX": "DIA", "OEX": "OEF", "XEO": "OEF",
           "/ES": "SPY", "/MES": "SPY", "/NQ": "QQQ", "/MNQ": "QQQ", "/RTY": "IWM",
           "/M2K": "IWM", "/YM": "DIA", "/MYM": "DIA"}
TICKER = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
TONES = ("positive", "neutral", "negative")
WHY_CHARS = 600


class MassiveConnector(Connector, News):
    name = "massive"
    title = "Massive (news)"
    website = "https://massive.com/terms"
    notes = ("Headlines, reaching back two years. The free key allows 5 calls a minute; if it's reached, "
             "this connection stops asking for a minute. Index symbols get the news of the ETF that "
             "tracks them (SPX: SPY).",)
    fields = (
        Field("api_key", "API key", secret=True, env="MASSIVE_API_KEY"),
    )
    categories = (("general", "Latest headlines"),)

    def __init__(self, settings: dict):
        key = (settings.get("api_key") or "").strip()
        if not key:
            raise ValueError("Massive API key is empty")
        self._http = requests.Session()
        self._blocked_until = 0.0   # epoch s: after a 429, nothing is asked until then
        self._http.headers.update({"Authorization": f"Bearer {key}"})

    def check(self) -> str:
        items = self.market_news("general")
        return f"{len(items)} latest headlines" + (f", newest from {items[0]['source']}" if items else "")

    def company_news(self, symbol: str, days: int) -> list[dict]:
        ticker = _ticker(symbol)
        if ticker is None:
            return []
        since = datetime.now(timezone.utc) - timedelta(days=max(1, days))
        return _headlines(self._get("/v2/reference/news", {
            "ticker": ticker, "published_utc.gte": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "order": "desc", "sort": "published_utc", "limit": LIMIT}))

    def rated_as(self, symbol: str) -> str:
        return _ticker(symbol) or super().rated_as(symbol)

    def market_news(self, category: str) -> list[dict]:
        return _headlines(self._get("/v2/reference/news", {"order": "desc", "sort": "published_utc",
                                                           "limit": MARKET_LIMIT}))

    # -- HTTP ----------------------------------------------------------------------

    def _get(self, path: str, params: dict):
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Massive {path} skipped: over the rate limit (5 calls a minute on a free "
                                 f"key), asking again in {wait:.0f}s")
        try:
            res = self._http.get(BASE_URL + path, params=params, timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"Massive unreachable: {e}") from None
        if res.status_code == 401:
            raise ConnectorError("Massive refused the API key (401): check it on the Connections tab")
        if res.status_code == 403:
            raise ConnectorError(f"Massive {path}: not included in this key's plan (403)")
        if res.status_code == 429:
            self._blocked_until = time.time() + retry_after(res, RATE_LIMIT_BLOCK_S)
            raise ConnectorError("Massive rate limit reached (429): the free key allows 5 calls a minute; "
                                 f"pausing for {self._blocked_until - time.time():.0f}s")
        if res.status_code != 200:
            raise ConnectorError(f"Massive {path} answered {res.status_code}")
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"Massive {path}: not JSON") from None


def _ticker(symbol: str) -> str | None:
    """The app's symbol as Massive writes it; None for one it has no news
    for (VIX, other futures)."""
    s = (symbol or "").strip().upper()
    if s in INDICES:
        return INDICES[s]
    if not s or s.startswith("/") or s in ("VIX", "VIXW"):
        return None
    return s.replace("/", ".").replace("-", ".")


def _published(v) -> int | None:
    """Epoch seconds from published_utc."""
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None


def _sentiment(insights) -> dict:
    """{ticker: {"tone", "why"}} from a headline's insights; the first
    rating of a ticker counts."""
    out = {}
    for i in insights if isinstance(insights, list) else []:
        if not isinstance(i, dict):
            continue
        ticker, tone = str(i.get("ticker") or "").strip(), str(i.get("sentiment") or "").strip().lower()
        if TICKER.match(ticker) and tone in TONES and ticker not in out:
            out[ticker] = {"tone": tone, "why": str(i.get("sentiment_reasoning") or "").strip()[:WHY_CHARS]}
    return out


def _headlines(body) -> list[dict]:
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        raise ConnectorError("Massive news: no results list")
    seen, out = set(), []
    for n in results:
        if not isinstance(n, dict):
            continue
        headline, url = str(n.get("title") or "").strip(), str(n.get("article_url") or "").strip()
        published = _published(n.get("published_utc"))
        if not headline or not url.startswith(("https://", "http://")) or not published:
            continue
        nid = str(n.get("id") or url)
        if nid in seen:
            continue
        seen.add(nid)
        publisher = n.get("publisher") if isinstance(n.get("publisher"), dict) else {}
        tickers = n.get("tickers") if isinstance(n.get("tickers"), list) else []
        item = {"id": nid, "published": published, "headline": headline,
                "summary": str(n.get("description") or "").strip(),
                "source": str(publisher.get("name") or "").strip(), "url": url,
                "symbols": [t for t in dict.fromkeys(str(x).strip() for x in tickers) if TICKER.match(t)]}
        sentiment = _sentiment(n.get("insights"))
        if sentiment:
            item["sentiment"] = sentiment
        out.append(item)
    out.sort(key=lambda n: n["published"], reverse=True)
    return out
