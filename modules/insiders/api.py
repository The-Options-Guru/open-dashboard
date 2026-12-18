"""The Insiders tab's routes, at /api/m/insiders/.

    trades  GET ?symbol=&days=: the company's insider transactions over the
            last `days` (30 to 365, default 90), newest filing first, with
            open-market buying and selling totalled (core/insiders.py);
            each open-market trade marked `misfiled` when its price looks
            like a mistake in the filing against the stock's price now
            (`price_now`; `prices_checked` false with no quotes
            connection), and left out of the totals' value
    market  GET ?days=&plans=: every company's open-market buys and sells
            filed over the last `days` business days (2 or 5, default 2),
            the largest first, one row per filing and side; `plans=0`
            leaves out 10b5-1 plan trades. Rows whose price looks misfiled
            are in `misfiled` instead, each with the price `now`;
            `checking` is how many of the largest are still to be checked
    saved   GET: the filings kept on this PC, by kind (server/store.py),
            how many and how much space
    saved/clear  POST: delete them all; they're read from the SEC again
            when next needed. Returns {deleted, ...saved}

The filings come from the insider_trades capability (the SEC, for now).
They change only when someone files, so a reply is kept a few minutes:
several windows, and switching back and forth, cost one fetch. Each
filing read is kept in the app's database (server/store.py InsiderKeep), so
it is never read from the SEC again, after a restart either.

The whole market is read in the background (server/insiders_market.py),
the app's one copy shared with the AI tab, and each reply ranks what has
been read so far.
"""

import logging
import threading
import time

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected
from core import ai
from core.insiders import checked, is_market, totals
from server import insiders_market, params, price_check

log = logging.getLogger("open-dashboard")

CACHE_S = 5 * 60
AI_CACHE_S = 5 * 60         # the same, for what the AI reads
DAYS = (30, 90, 180, 365)
MARKET_TOP = 100            # rows a side


def make_jobs(ctx):
    """The whole market's filings and the price check they're held against:
    one copy of each for the app, which the AI tab reads too, so both see
    the same filings and the SEC is asked once. Each starts itself when
    first asked."""
    return {"insiders_market": insiders_market.MarketScan(), "price_check": price_check.PriceCheck()}


def make_ai_parts(ctx):
    """What the AI may read of this tab: the selected company's filings, as
    the tab totals them, and every company's largest buys and sells as read
    so far (the same scan the tab shows; asking starts the reading)."""
    connections = ctx.connections
    kept = ai.Kept(limit=100)
    own: dict = {}     # a test's, or when this tab's jobs weren't made

    def job(name: str, make):
        return ctx.jobs.get(name) or own.setdefault(name, make())

    def price_now(symbols):
        return job("price_check", price_check.PriceCheck).lookup(connections, symbols)

    def insiders(ask: ai.Ask) -> str:
        source = connections.serving("insider_trades")
        if source is None:
            return "Insider filings: no connection provides them (SEC EDGAR, in Connections)."
        try:
            found = kept.get((source, ask.symbol), AI_CACHE_S,
                             lambda: connections.get("insider_trades").insider_trades(ask.symbol, ai.INSIDER_DAYS))
        except ConnectorError as e:
            log.warning("ai insiders %s: %s", ask.symbol, e)
            found = None
        now = None
        if found and found.get("company"):
            if any(is_market(t) and t["price"] for t in found["trades"]):
                now = (price_now([ask.symbol]) or {}).get(ask.symbol)
            found = {**found, "trades": checked(found["trades"], now)}
        return ai.context_from_insiders(found, ask.symbol, ai.INSIDER_DAYS, ask.plans, ask.detail, now)

    def market_insiders(ask: ai.Ask) -> tuple[str, bool]:
        """The whole market's filings as read so far, and whether they're
        still being read."""
        source = connections.serving("insider_trades")
        if source is None:
            return ai.context_from_market_insiders(
                None, "no connection provides them (SEC EDGAR, in Connections)."), False
        scan = job("insiders_market", insiders_market.MarketScan)
        seen = scan.look(source, connections.get("insider_trades"))
        rows, aside, _ = insiders_market.check_prices(seen["rows"], price_now)
        seen = {**seen, "rows": rows, "misfiled": aside}
        return (ai.context_from_market_insiders(seen, plans=ask.plans, detail=ask.detail),
                seen["scanning"] and not seen["error"])

    return [
        # In the tab's ask box the one on screen goes, the company's or the
        # whole market's (web/insiders.js, ai:ask-parts).
        ai.Part("insiders", "Insiders", insiders, rules=ai.PART_RULES["insiders"], ask=True, starters=(
            ("Describe insider activity",
             "Describe the insider activity at {symbol} over the last 90 days: who bought, who sold, "
             "and how much."),
            ("Buying or selling",
             "Has open-market insider activity at {symbol} been mostly buying or mostly selling, and "
             "how much of it was under 10b5-1 plans?"),
            ("Who and when",
             "Which {symbol} insiders made the largest open-market purchases and sales, and when?"),
        ),
                title="The selected company's insider filings over the last 90 days: open-market buying "
                      "and selling totalled, and the trades one by one (without 10b5-1 plan trades when "
                      "the Insiders tab's box says so)."),
        # Last, and not ticked unless asked for: about the whole market, not
        # the symbol, and the first look reads the SEC for minutes.
        ai.Part("market_insiders", "Insiders, whole market", market_insiders, rules=ai.PART_RULES["market_insiders"], default=False, order=900,
                ask=True, starters=(
                    ("Describe the market's insiders",
                     "Describe the largest open-market insider purchases and sales across the market in "
                     "the filings read so far."),
                    ("More than one insider",
                     "At which companies was more than one insider buying or selling, and how much?"),
                ),
                title="Every company's largest open-market insider buys and sells, as the Insiders tab "
                      "lists them (without 10b5-1 plan trades when its box says so). The first look "
                      "reads the SEC's filings for a few minutes; what has been read so far is sent, "
                      "and says so."),
    ]


def make_router(ctx):
    router = APIRouter()
    connections, store = ctx.connections, ctx.store
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPY")).upper()
    cache: dict[tuple, tuple[float, dict]] = {}
    lock = threading.Lock()
    # The app's (make_jobs), shared with the AI tab; a test gets its own.
    scan = ctx.jobs.get("insiders_market") or insiders_market.MarketScan()
    prices = ctx.jobs.get("price_check") or price_check.PriceCheck()

    def price_now(symbols):
        return prices.lookup(connections, symbols)

    @router.get("/trades")
    def trades(request: Request):
        symbol = params.symbol(request.query_params.get("symbol"), default_symbol)
        asked = params.positive_int(request, "days")
        days = asked if asked in DAYS else 90
        source = connections.serving("insider_trades")
        if source is None:
            raise NotConnected("insider_trades")   # the app answers 503, naming it
        key = (source, symbol, days)
        with lock:
            hit = cache.get(key)
        if hit and time.time() - hit[0] < CACHE_S:
            found = hit[1]
        else:
            try:
                found = connections.get("insider_trades").insider_trades(symbol, days)
            except ConnectorError as e:
                log.warning("insiders %s: %s", symbol, e)
                return JSONResponse({"error": "filings unavailable (the reason is in the log)",
                                     "symbol": symbol, "days": days}, 502)
            with lock:
                if len(cache) > 200:
                    cache.clear()
                cache[key] = (time.time(), found)
        now, quotes = None, connections.serving("quotes") is not None
        if quotes and any(is_market(t) and t["price"] for t in found["trades"]):
            now = (price_now([symbol]) or {}).get(symbol)
        trades = checked(found["trades"], now)
        return {"symbol": symbol, "days": days, "source": source, **found, "trades": trades,
                "price_now": now, "prices_checked": quotes, "totals": totals(trades)}

    @router.get("/market")
    def market(request: Request):
        asked = params.positive_int(request, "days")
        days = asked if asked in insiders_market.DAYS else insiders_market.DAYS[0]
        source = connections.serving("insider_trades")
        if source is None:
            raise NotConnected("insider_trades")
        seen = scan.look(source, connections.get("insider_trades"), days)
        rows, aside, unchecked = insiders_market.check_prices(seen.pop("rows"), price_now)
        plans = request.query_params.get("plans") != "0"
        buys, sells = insiders_market.ranked(rows, plans)
        return {"source": source, **seen, "buys": buys[:MARKET_TOP], "sells": sells[:MARKET_TOP],
                "misfiled": [r for r in aside if plans or not r["planned"]], "checking": unchecked,
                "prices_checked": connections.serving("quotes") is not None}

    @router.get("/saved")
    def saved():
        if store is None:
            return JSONResponse({"error": "no database here"}, 404)
        return store.insider_storage()

    @router.post("/saved/clear")
    async def clear_saved():
        if store is None:
            return JSONResponse({"error": "no database here"}, 404)
        deleted = await run_in_threadpool(store.clear_insider_filings)
        return {"deleted": deleted, **store.insider_storage()}

    return router
