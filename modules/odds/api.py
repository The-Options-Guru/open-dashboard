"""The Odds tab's routes, at /api/m/odds/.

    events   GET ?category=: the open events in one of the source's
             categories (EventOdds.categories; the first by default),
             busiest first, each with its outcomes' chances and how they
             moved over a day and a week; `categories` lists them all
    history  GET ?id=&days=: one outcome's chance over the last `days`
             (1, 7 or 30, default 7), oldest first

A reply is kept a little while, so a page asking every two minutes, or
several windows, cost one call: odds move all day, but not by the second.
Nothing is stored.
"""

import logging
import re
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected
from core import ai
from server import params

log = logging.getLogger("open-dashboard")

EVENTS_S = 2 * 60
HISTORY_S = 5 * 60
DAYS = (1, 7, 30)
OUTCOME_ID = re.compile(r"^\d{1,100}$")


def make_ai_parts(ctx):
    """What the AI may read of this tab: the busiest events of each group
    the source names for it (EventOdds.context_categories). Not ticked
    unless asked for: about the wider market, not the symbol."""
    connections = ctx.connections
    kept = ai.Kept()

    def odds(ask: ai.Ask) -> str:
        source = connections.serving("event_odds")
        if source is None:
            return ai.context_from_odds(None, "no connection provides them (Polymarket, in Connections).")
        src = connections.get("event_odds")
        labels = dict(src.categories)
        groups, seen, failed = [], set(), 0
        for cat in src.context_categories or (src.categories[0][0],):
            try:
                got = kept.get((source, "odds", cat), EVENTS_S, lambda cat=cat: src.events(cat))
            except ConnectorError as e:   # one group missing still leaves the rest
                log.warning("ai odds %s: %s", cat, e)
                failed += 1
                continue
            # An event can be in more than one group: it's listed under the first.
            events = [e for e in got if e["id"] not in seen]
            seen.update(e["id"] for e in events)
            groups.append((labels.get(cat, cat), events))
        if not groups and failed:
            return ai.context_from_odds(None, detail=ask.detail)
        return ai.context_from_odds(groups, detail=ask.detail)

    return [ai.Part("odds", "Event odds", odds, rules=ai.PART_RULES["odds"], default=False, ask=True, starters=(
        ("Describe the odds",
         "Describe what the prediction markets are pricing: the Fed's next decision, the coming "
         "economic reports and the other events listed."),
        ("What moved",
         "Which outcomes' chances moved most over the last day and over the last week?"),
        ("The Fed's next decision",
         "What chance do the markets give each outcome of the Fed's next decision, and how has that "
         "changed this week?"),
    ),
                    title="The busiest prediction-market events of each group on the Odds tab (the Fed, "
                          "inflation and jobs, Treasury yields, oil, geopolitics, stocks, earnings, "
                          "crypto): each outcome's chance and how it moved over a day and a week.")]


def make_router(ctx):
    router = APIRouter()
    connections = ctx.connections
    cache: dict[tuple, tuple[float, object]] = {}
    lock = threading.Lock()

    def kept(key: tuple, ttl: float, fetch):
        """fetch(), or its reply from the last `ttl` seconds. Keyed by the
        serving connection, so switching connections never serves the old
        one's. A failure isn't kept."""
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

    def source_of() -> str:
        source = connections.serving("event_odds")
        if source is None:
            raise NotConnected("event_odds")   # the app answers 503, naming it
        return source

    @router.get("/events")
    def events(request: Request):
        source = source_of()
        odds = connections.get("event_odds")
        categories = [{"id": c, "label": label} for c, label in odds.categories]
        asked = request.query_params.get("category") or ""
        category = asked if asked in {c["id"] for c in categories} else categories[0]["id"]
        try:
            items = kept((source, "events", category), EVENTS_S, lambda: odds.events(category))
        except ConnectorError as e:
            log.warning("odds %s: %s", category, e)
            return JSONResponse({"error": "odds unavailable (the reason is in the log)",
                                 "category": category, "categories": categories}, 502)
        return {"category": category, "categories": categories, "source": source, "items": items}

    @router.get("/history")
    def history(request: Request):
        source = source_of()
        oid = (request.query_params.get("id") or "").strip()
        if not OUTCOME_ID.match(oid):
            return JSONResponse({"error": "no such outcome"}, 400)
        asked = params.positive_int(request, "days")
        days = asked if asked in DAYS else 7
        try:
            points = kept((source, "history", oid, days), HISTORY_S,
                          lambda: connections.get("event_odds").odds_history(oid, days))
        except ConnectorError as e:
            log.warning("odds history %s: %s", oid, e)
            return JSONResponse({"error": "history unavailable (the reason is in the log)"}, 502)
        return {"id": oid, "days": days, "source": source, "points": points}

    return router
