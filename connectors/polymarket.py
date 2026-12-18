"""Polymarket: prediction-market odds on coming events (the Fed's next
decision, CPI, jobs, oil, geopolitics), with no account or key. Provides
event_odds only.

Checked November 2026:
  - Reading is public: the Gamma API (gamma-api.polymarket.com) lists
    events and their markets with prices; the CLOB API's /prices-history
    (clob.polymarket.com) gives one outcome's price over time.
  - Limits are generous (Gamma /events 500 requests per 10s, prices-history
    1,000 per 10s); over them Cloudflare slows requests down rather than
    refusing. A 429 is still handled: nothing is asked for a minute.
  - Terms (polymarket.com/tos, 4.2): the data isn't for capital-markets
    firms or data distributors without their written agreement, and isn't
    to be resold to them. Each member's app reads it straight from
    Polymarket for its member, and nothing is relayed or kept.
  - Trading there is closed to US residents; reading the odds is not.
  - An event holds one market or several (one per outcome of a ladder:
    "25 bps cut", "No change"...). A market's outcomes, their prices and
    its token ids come as JSON *strings* inside the JSON. A Yes/No market
    is one outcome, its Yes price; others (a game's two teams) one per
    outcome. oneDayPriceChange / oneWeekPriceChange are for the first
    outcome, and missing when it hasn't moved.
  - prices-history wants a fidelity (minutes a point) of at least 5 for a
    week; a bad token id answers 400.
  - Events are grouped by tag slug; the ones below are the trading-related
    ones. Most of the site's volume is sports and politics, left out.
"""

import json
import re
import time
from datetime import datetime

import requests

from .base import Connector, ConnectorError, EventOdds, retry_after

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"
EVENT_URL = "https://polymarket.com/event/"
TIMEOUT_S = 15
RATE_LIMIT_BLOCK_S = 60
EVENTS_LIMIT = 40           # per category, busiest first
MAX_OUTCOMES = 30           # per event; a long ladder is cut there
# prices-history: the range asked for, and minutes a point, by days back.
HISTORY = {1: ("1d", 15), 7: ("1w", 60), 30: ("1m", 360)}
YES_NO = ["Yes", "No"]
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,200}$")


class PolymarketConnector(Connector, EventOdds):
    name = "polymarket"
    title = "Polymarket (event odds)"
    website = "https://polymarket.com/tos"
    notes = ("Free, no account or key. Odds from a prediction market on events that move markets: "
             "the Fed's next decision, inflation and jobs reports, Treasury yields, oil. Read straight "
             "from Polymarket for your own use; its terms bar professional firms and data resellers.",
             "Odds are what traders there are paying, not a forecast by the app. Trading on Polymarket "
             "is closed to US residents; reading the odds is not.")
    fields = ()
    categories = (("fed-rates", "Fed and rates"), ("macro-indicators", "Economy: inflation, jobs"),
                  ("treasuries", "Treasury yields"), ("commodities", "Oil and commodities"),
                  ("geopolitics", "Geopolitics"), ("stocks", "Stocks and indexes"),
                  ("earnings", "Earnings beats"), ("crypto", "Crypto"))
    context_categories = tuple(c for c, _ in categories)   # every group the Odds tab has

    def __init__(self, settings: dict):
        self._http = requests.Session()
        self._http.headers.update({"Accept": "application/json"})
        self._blocked_until = 0.0   # epoch s: after a 429, nothing is asked until then

    def check(self) -> str:
        found = self.events(self.categories[0][0])
        return f"{len(found)} open Fed and rates events" + (f", busiest: {found[0]['title']}" if found else "")

    def events(self, category: str) -> list[dict]:
        tag = category if category in dict(self.categories) else self.categories[0][0]
        body = self._get(GAMMA_URL + "/events", {"tag_slug": tag, "active": "true", "closed": "false",
                                                 "order": "volume24hr", "ascending": "false",
                                                 "limit": EVENTS_LIMIT})
        if not isinstance(body, list):
            raise ConnectorError("Polymarket events: not a list")
        out = [e for e in (_event(raw) for raw in body) if e]
        out.sort(key=lambda e: e["volume_24h"], reverse=True)
        return out

    def odds_history(self, outcome_id: str, days: int) -> list[dict]:
        if not outcome_id.isdigit():
            return []
        interval, fidelity = HISTORY.get(days, HISTORY[7])
        body = self._get(CLOB_URL + "/prices-history",
                         {"market": outcome_id, "interval": interval, "fidelity": fidelity})
        points = body.get("history") if isinstance(body, dict) else None
        if not isinstance(points, list):
            raise ConnectorError("Polymarket prices-history: no history list")
        out = []
        for p in points:
            if not isinstance(p, dict):
                continue
            t, chance = _int(p.get("t")), _chance(p.get("p"))
            if t and chance is not None:
                out.append({"t": t, "chance": chance})
        out.sort(key=lambda p: p["t"])
        return out

    # -- HTTP ----------------------------------------------------------------------

    def _get(self, url: str, params: dict):
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"Polymarket skipped: over its rate limit, asking again in {wait:.0f}s")
        try:
            res = self._http.get(url, params=params, timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"Polymarket unreachable: {e}") from None
        if res.status_code == 429:
            self._blocked_until = time.time() + retry_after(res, RATE_LIMIT_BLOCK_S)
            raise ConnectorError("Polymarket rate limit reached (429): pausing for "
                                 f"{self._blocked_until - time.time():.0f}s")
        if res.status_code == 400 and url.endswith("/prices-history"):
            return {"history": []}   # an outcome it has no history for
        if res.status_code != 200:
            raise ConnectorError(f"Polymarket {url.rsplit('/', 1)[-1]} answered {res.status_code}")
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"Polymarket {url.rsplit('/', 1)[-1]}: not JSON") from None


def _list(v) -> list:
    """A list Gamma sends as a JSON string ('["Yes", "No"]'), or as a list."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return v if isinstance(v, list) else []


def _float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _chance(v) -> float | None:
    f = _float(v)
    return round(f, 4) if f is not None and 0 <= f <= 1 else None


def _int(v) -> int | None:
    f = _float(v)
    return int(f) if f is not None and f > 0 else None


def _epoch(v) -> int | None:
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None


def _change(v) -> float | None:
    f = _float(v)
    return round(f, 4) if f is not None and -1 <= f <= 1 else None


def _outcomes(m: dict, several: bool) -> list[dict]:
    """A market's rows: a Yes/No market is one (its Yes chance), labelled
    with its part of the event when the event has several; any other, one
    per outcome."""
    if m.get("closed") or m.get("active") is False:
        return []
    names, prices, tokens = _list(m.get("outcomes")), _list(m.get("outcomePrices")), _list(m.get("clobTokenIds"))
    if not names or len(names) != len(prices):
        return []
    group = " ".join(str(m.get("groupItemTitle") or "").split())
    question = " ".join(str(m.get("question") or "").split())
    day, week = _change(m.get("oneDayPriceChange")), _change(m.get("oneWeekPriceChange"))
    if [str(n) for n in names] == YES_NO:
        chance = _chance(prices[0])
        if chance is None:
            return []
        label = (group or question) if several else "Yes"
        return [{"id": str(tokens[0]) if tokens else "", "label": label, "chance": chance,
                 "day_change": day, "week_change": week}]
    rows = []
    for i, (name, price) in enumerate(zip(names, prices)):
        chance = _chance(price)
        if chance is None:
            continue
        # The changes are the first outcome's; with two, the other's is its mirror.
        flip = 1 if i == 0 else -1 if len(names) == 2 else None
        label = " ".join(str(name).split())
        rows.append({"id": str(tokens[i]) if i < len(tokens) else "",
                     "label": f"{group}: {label}" if several and group else label, "chance": chance,
                     "day_change": None if flip is None or day is None else round(day * flip, 4),
                     "week_change": None if flip is None or week is None else round(week * flip, 4)})
    return rows


def _event(e) -> dict | None:
    if not isinstance(e, dict) or e.get("closed"):
        return None
    title, slug = " ".join(str(e.get("title") or "").split()), str(e.get("slug") or "").strip()
    markets = [m for m in e.get("markets") or [] if isinstance(m, dict)]
    if not title or not SLUG.match(slug) or not markets:
        return None
    several = len(markets) > 1
    outcomes = [o for m in markets for o in _outcomes(m, several)][:MAX_OUTCOMES]
    if not outcomes:
        return None
    return {"id": str(e.get("id") or slug), "title": title, "url": EVENT_URL + slug,
            "ends": _epoch(e.get("endDate")), "volume_24h": _float(e.get("volume24hr")) or 0.0,
            "volume": _float(e.get("volume")) or 0.0, "outcomes": outcomes}
