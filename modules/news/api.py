"""The News tab's routes, at /api/m/news/.

    symbol    GET ?symbol=&days=: the symbol's headlines over the last `days`
              (1, 3, 7 or 30, default 7), newest first; "rated", the
              ticker their sentiment about the symbol is under (SPY for
              SPX, with Massive); and, when
              earnings_calendar is connected, its next report and its last
              quarters against the estimate
    market    GET ?category=: the market's latest headlines in one of the
              news source's categories (listed in the reply)
    earnings  GET ?days=: every company's reports from today (New York's)
              over the next `days` (7 or 14, default 7), soonest first;
              when company_profiles is connected, each row's company
              ("profile": {name, industry, market_cap, currency}, null when
              the source has none, left out until read) and how many are
              still to read ("profiles")
    economic  GET ?days=: the economic reports (CPI, jobs, GDP...) and the
              Fed's meetings from this week's Monday (New York's) to `days`
              ahead (7 or 14, default 7), soonest first, with what the
              latest of each said; and the source's notice, which its terms
              want shown with the numbers

The headlines come from the news capability, the earnings from
earnings_calendar (Finnhub, for now), the economic reports from
economic_calendar (FRED) and the Fed's meetings from core/fomc.py. A reply is kept a little while, so
several windows and switching back and forth cost one call: a free key is
60 calls a minute. Nothing is stored but the company profiles, read in the
background a symbol at a time (server/company_profiles.py).
"""

import logging
import threading
import time
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected
from core import ai, fomc
from core.ai import rated_as
from core.sessions import now_et
from server import company_profiles, params

log = logging.getLogger("open-dashboard")

NEWS_S = 2 * 60
EARNINGS_S = 30 * 60
ECONOMIC_S = 5 * 60     # short: a report reaches the source up to an hour after it's out
DAYS = (1, 3, 7, 30)
CALENDAR_DAYS = (7, 14)
UPCOMING_DAYS = 120     # how far ahead a symbol's next report is looked for


def make_jobs(ctx):
    """The earnings calendar's company profiles, read in the background and
    kept (server/company_profiles.py). It starts itself when first asked."""
    return {"company_profiles": company_profiles.ProfileLoader(ctx.store)} if ctx.store is not None else {}


def make_ai_parts(ctx):
    """What the AI may read of this tab: the symbol's headlines, its
    earnings, and the economic calendar with the Fed's meetings. Each
    answer is kept as long as the tab keeps its own."""
    connections = ctx.connections
    kept = ai.Kept()

    def news(ask: ai.Ask) -> str:
        source = connections.serving("news")
        if source is None:
            return ai.context_from_news(None, ask.symbol, ai.NEWS_DAYS,
                                        "no connection provides headlines (Finnhub or Massive, in Connections).")
        try:
            items = kept.get((source, "news", ask.symbol), NEWS_S,
                             lambda: connections.get("news").company_news(ask.symbol, ai.NEWS_DAYS))
        except ConnectorError as e:
            log.warning("ai news %s: %s", ask.symbol, e)
            items = None
        return ai.context_from_news(items, ask.symbol, ai.NEWS_DAYS, detail=ask.detail,
                                    rated=rated_as(connections.get("news"), ask.symbol))

    def earnings(ask: ai.Ask) -> str:
        source = connections.serving("earnings_calendar")
        if source is None:
            return ai.context_from_earnings(None, None, ask.symbol,
                                            "no connection provides them (Finnhub, in Connections).")
        cal, today = connections.get("earnings_calendar"), now_et().date()
        try:
            upcoming = kept.get((source, "next", ask.symbol, today), EARNINGS_S,
                                lambda: cal.earnings(today, today + timedelta(days=ai.EARNINGS_AHEAD_DAYS),
                                                     ask.symbol))
            history = kept.get((source, "history", ask.symbol), EARNINGS_S,
                               lambda: cal.earnings_history(ask.symbol))
        except ConnectorError as e:
            log.warning("ai earnings %s: %s", ask.symbol, e)
            upcoming = history = None
        return ai.context_from_earnings(upcoming, history, ask.symbol, detail=ask.detail)

    def economic(ask: ai.Ask) -> str:
        now = now_et()
        today = now.date()
        start = today - timedelta(days=today.weekday())
        end = today + timedelta(days=ask.detail.economic_days - 1)
        meetings = fomc.events(start, end, now)
        source = connections.serving("economic_calendar")
        if source is None:
            return ai.context_from_economic(meetings, now, fred=False)
        cal = connections.get("economic_calendar")
        try:
            rows = kept.get((source, "economic", start, end), ECONOMIC_S,
                            lambda: cal.economic_events(start, end))
        except ConnectorError as e:
            log.warning("ai economic calendar: %s", e)
            return ai.context_from_economic(None, now)
        return ai.context_from_economic(sorted([*rows, *meetings], key=lambda r: (r["date"], r["time"])), now)

    return [
        ai.Part("news", "News", news, rules=ai.PART_RULES["news"], ask=True, starters=(
            ("Headlines this week",
             "Summarize this week's headlines for {symbol}. Which themes come up more than once?"),
            ("Tone of coverage",
             "Is the tone of {symbol}'s recent coverage mostly positive, negative or mixed? Quote the "
             "headlines that show it."),
        ),
                title="The symbol's latest headlines from the News tab (the last 7 days: up to 30 with "
                      "summaries cut short, or 100 with their summaries at Full detail)."),
        ai.Part("earnings", "Earnings", earnings, rules=ai.PART_RULES["earnings"], ask=True, starters=(
            ("Earnings record",
             "How has {symbol} reported against the EPS estimates over the last few quarters, and when "
             "is the next report?"),
        ),
                title="The symbol's next earnings report and its last four quarters against the estimate."),
        ai.Part("economic", "Economic calendar", economic, rules=ai.PART_RULES["economic"], ask=True, starters=(
            ("Economic calendar",
             "Which economic reports and Fed events are on the calendar this week and next, and how did "
             "the ones already out compare with the release before?"),
        ),
                title="The economic reports (CPI, jobs, GDP and more) and the Fed's meetings from this "
                      "week's Monday to 7 days ahead (14 at Full detail), as the News tab's economic "
                      "calendar lists them: each one's time, and what the latest said against the one "
                      "before. Needs a FRED connection for the reports; the Fed's meetings come without one."),
    ]


def make_router(ctx):
    router = APIRouter()
    connections = ctx.connections
    # The app's (make_jobs); a test gets its own.
    profiles = ctx.jobs.get("company_profiles") or (company_profiles.ProfileLoader(ctx.store)
                                                    if ctx.store is not None else None)
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPY")).upper()
    cache: dict[tuple, tuple[float, object]] = {}
    lock = threading.Lock()

    def kept(key: tuple, ttl: float, fetch):
        """fetch(), or its reply from the last `ttl` seconds. Keyed by the
        serving connection, so switching connections never serves the old
        one's."""
        with lock:
            hit = cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = fetch()
        with lock:
            if len(cache) > 300:
                cache.clear()
            cache[key] = (time.time(), value)
        return value

    def source_of(capability: str) -> str:
        source = connections.serving(capability)
        if source is None:
            raise NotConnected(capability)   # the app answers 503, naming it
        return source

    def symbol_earnings(symbol: str) -> dict | None:
        """The next report and the last quarters; None when nothing serves
        them, {"error"} when the source failed (the headlines still show)."""
        source = connections.serving("earnings_calendar")
        if source is None:
            return None
        cal = connections.get("earnings_calendar")
        today = now_et().date()
        try:
            upcoming = kept((source, "next", symbol, today), EARNINGS_S,
                            lambda: cal.earnings(today, today + timedelta(days=UPCOMING_DAYS), symbol))
            history = kept((source, "history", symbol), EARNINGS_S, lambda: cal.earnings_history(symbol))
        except ConnectorError as e:
            log.warning("news earnings %s: %s", symbol, e)
            return {"source": source, "error": "earnings unavailable (the reason is in the log)"}
        return {"source": source, "next": upcoming[0] if upcoming else None, "history": history[:4]}

    def with_profiles(rows: list[dict]) -> tuple[list[dict], dict | None]:
        """The calendar's rows with their companies, and how the reading is
        going; the rows as they are when nothing serves company_profiles."""
        source = connections.serving("company_profiles")
        if source is None or profiles is None:
            return rows, None
        # Those the calendar shows by default (with an estimate) first.
        order = ([r["symbol"] for r in rows if r["eps_estimate"] is not None or r["revenue_estimate"] is not None]
                 + [r["symbol"] for r in rows])
        kept, state = profiles.ask(source, connections.get("company_profiles"), order)
        out = [{**r, "profile": kept[r["symbol"]]} if r["symbol"] in kept else r for r in rows]
        return out, {"source": source, **state}

    @router.get("/symbol")
    def symbol_news(request: Request):
        symbol = params.symbol(request.query_params.get("symbol"), default_symbol)
        asked = params.positive_int(request, "days")
        days = asked if asked in DAYS else 7
        source = source_of("news")
        try:
            items = kept((source, "company", symbol, days), NEWS_S,
                         lambda: connections.get("news").company_news(symbol, days))
        except ConnectorError as e:
            log.warning("news %s: %s", symbol, e)
            return JSONResponse({"error": "news unavailable (the reason is in the log)",
                                 "symbol": symbol, "days": days}, 502)
        return {"symbol": symbol, "days": days, "source": source, "items": items,
                "rated": rated_as(connections.get("news"), symbol), "earnings": symbol_earnings(symbol)}

    @router.get("/market")
    def market_news(request: Request):
        source = source_of("news")
        news = connections.get("news")
        categories = [{"id": c, "label": label} for c, label in news.categories]
        asked = request.query_params.get("category") or ""
        category = asked if asked in {c["id"] for c in categories} else categories[0]["id"]
        try:
            items = kept((source, "market", category), NEWS_S, lambda: news.market_news(category))
        except ConnectorError as e:
            log.warning("news %s: %s", category, e)
            return JSONResponse({"error": "news unavailable (the reason is in the log)",
                                 "category": category, "categories": categories}, 502)
        return {"category": category, "categories": categories, "source": source, "items": items}

    @router.get("/earnings")
    def calendar(request: Request):
        asked = params.positive_int(request, "days")
        days = asked if asked in CALENDAR_DAYS else CALENDAR_DAYS[0]
        source = source_of("earnings_calendar")
        start = now_et().date()
        end = start + timedelta(days=days - 1)
        try:
            rows = kept((source, "calendar", start, days), EARNINGS_S,
                        lambda: connections.get("earnings_calendar").earnings(start, end))
        except ConnectorError as e:
            log.warning("earnings calendar: %s", e)
            return JSONResponse({"error": "earnings unavailable (the reason is in the log)", "days": days}, 502)
        rows, read = with_profiles(rows)
        return {"source": source, "days": days, "from": start.isoformat(), "to": end.isoformat(), "rows": rows,
                "profiles": read}

    @router.get("/economic")
    def economic(request: Request):
        asked = params.positive_int(request, "days")
        days = asked if asked in CALENDAR_DAYS else CALENDAR_DAYS[0]
        source = source_of("economic_calendar")
        cal = connections.get("economic_calendar")
        now = now_et()
        today = now.date()
        start, end = today - timedelta(days=today.weekday()), today + timedelta(days=days - 1)
        try:
            rows = kept((source, "economic", start, days), ECONOMIC_S, lambda: cal.economic_events(start, end))
        except ConnectorError as e:
            log.warning("economic calendar: %s", e)
            return JSONResponse({"error": "economic calendar unavailable (the reason is in the log)",
                                 "days": days}, 502)
        rows = sorted([*rows, *fomc.events(start, end, now)], key=lambda r: (r["date"], r["time"]))
        return {"source": source, "days": days, "from": start.isoformat(), "to": end.isoformat(), "rows": rows,
                "notice": cal.notice, "fomc_listed_to": fomc.last_listed().isoformat(),
                "fomc_missing": end > fomc.last_listed()}

    return router
