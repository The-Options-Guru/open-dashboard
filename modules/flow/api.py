"""The flow tab's routes, at /api/m/flow/: reads of the recorded tape, which
the recorder uploads through /api/tape/* (server/tape.py).

    recorded   the symbol:root pairs the recorder records (settings.toml [recorder]),
               each saying whether every expiration is (`all`), then those
               with stored tape that aren't (`recording` false): a stopped
               symbol, or tape copied in from another machine, stays readable
    sessions   the trading days with tape, each with its front expiration
               and every expiration with tape that day
    minutes    per-minute bought/sold by strike, on one `day` (default: the
               expiration's own, or today for one still to come); `since`
               fetches only newer ones. Expiration ALL: every expiration
               recorded that day, summed strike by strike (server/tape.py)
    flags      large orders, newest first, on one `day` as for minutes; `min`
               filters by premium. With ALL, each names its expiration
    stock      a symbol's own prints (a stock's shares, a future's contracts)
               per minute and price level, from a source holding them
    prints     the same symbol's prints one by one, from this computer's
               recorder tape (server/prints.py): large orders, and with
               `range` (a price) range bars

    option-volume   contracts traded and flow GEX by strike and expiration,
                    from the GEX tab's stored snapshot (core/snapshot.volume_view);
                    404 until one exists. The page asks /api/m/gex/refresh to
                    build or renew it.
    volume-history  the session's per-strike volume readings, written with
                    each snapshot (server/store.py)

Every read is of one source, the connection the tape was recorded from:
`source` in the query picks it, else the one serving trade_stream when it has
tape, else the one with the newest tape. Each answer names the source it read
and lists every source holding tape for the symbol, so the page can offer the
choice. Tape from two sources is never combined.

The two volume reads come from the chains, not the tape: they read what the
connection serving option_chains stored, and need that capability.
"""

import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from connectors import NotConnected
from connectors.base import FUTURES_STREAM, STOCK_STREAM
import math

from core import ai
from core.paths import PATHS
from core.sessions import is_future, now_et, tape_day
from core.snapshot import ALL_EXPIRATIONS, volume_view
from server import book, params, prints, tape


def recorded_by(connections, symbol: str, own: bool = False) -> str | None:
    """The connection whose tape of `symbol` a read prefers: the futures
    recorder's for a future ("/ES", Recorder (futures)); for a stock, with
    `own` (its own prints: order flow, footprint, large prints), Recorder
    (stock trades), else its options' (Recorder (options)). Each can be
    another connection: IBKR's stopped /ES tape was once shown over
    tastytrade's live one (2026-12-10)."""
    if is_future(symbol):
        return connections.serving(FUTURES_STREAM)
    return connections.serving(STOCK_STREAM if own else "trade_stream")


# An earlier session's totals don't change: kept this long, read once. They
# are summed up to the time of day today's tape has reached, in steps of
# EARLIER_STEP_MS, so a day's questions reuse them between steps.
EARLIER_S = 6 * 3600
EARLIER_STEP_MS = 5 * 60_000


def make_ai_parts(ctx, tape_folder=None):
    """What the AI may read of this tab, each from the source the tab
    itself picks (tape.choose_source): the selected expiration's tape, every
    expiration recorded that day side by side (today, or the selected
    expiration's own day once it has passed), and the open interest change
    between the last two settlements the recorder saved. The two tape parts
    carry the last few recorded sessions' totals beside today's, each up to
    the same time of day, so the model can tell a usual day from an unusual
    one."""
    store, connections = ctx.store, ctx.connections
    kept = ai.Kept()

    def source_of(ask: ai.Ask) -> str | None:
        return tape.choose_source(store, ask.symbol, ask.root, None, recorded_by(connections, ask.symbol))[0]

    def earlier_days(source: str, ask: ai.Ask, day: str, last_ms: int) -> tuple[list[dict], int, str | None]:
        """(the sessions before `day`, newest first; how far into a day
        today's tape runs, in ms, rounded up to EARLIER_STEP_MS so a
        question a minute later reads the same; `day`'s own front
        expiration)."""
        sessions = tape.read_sessions(store, source, ask.symbol, ask.root)
        span = last_ms + 60_000 - tape.expiration_day_start_ms(day, is_future(ask.symbol))
        span = -(-span // EARLIER_STEP_MS) * EARLIER_STEP_MS
        front = next((s["expiration"] for s in sessions if s["day"] == day), None)
        return [s for s in sessions if s["day"] < day][:ask.detail.flow_sessions], span, front

    def flow(ask: ai.Ask) -> str:
        if ask.expiration == ALL_EXPIRATIONS:
            return ai.context_from_flow([], [], ALL_EXPIRATIONS)
        source = source_of(ask)
        if not source:
            return ai.context_from_flow([], [], ask.expiration)
        q = {**ask.combo, "source": source}
        minutes = tape.read_minutes(store, q, 0)
        earlier = []
        if minutes:
            # The day's nearest expiration is set beside the earlier days'
            # nearest (a 0DTE beside 0DTEs); a later one beside its own
            # tape on the days it was recorded.
            day = tape.day_of(q)
            sessions, span, front = earlier_days(source, ask, day, minutes[-1]["minuteMs"])
            for s in sessions:
                exp = s["expiration"] if ask.expiration == (front or ask.expiration) else ask.expiration
                if exp not in {e["expiration"] for e in s["expirations"]}:
                    continue
                end = tape.expiration_day_start_ms(s["day"], is_future(ask.symbol)) + span
                totals = kept.get(
                    (source, "flow", ask.symbol, ask.root, exp, s["day"], span), EARLIER_S,
                    lambda s=s, exp=exp, end=end: ai.flow_totals(
                        [m for m in tape.read_minutes(store, {**q, "expiration": exp, "day": s["day"]}, 0)
                         if m["minuteMs"] < end]))
                earlier.append({"day": s["day"], "expiration": exp, **totals})
        return ai.context_from_flow(minutes, tape.read_flags(store, q, 0, 0), ask.expiration, ask.detail,
                                    earlier)

    def flow_expirations(ask: ai.Ask) -> str:
        source = source_of(ask)
        if not source:
            return ai.context_from_flow_by_expiration(None, ask.detail)
        # The selected expiration's own day when that is past, as the flow
        # part reads it: a question about an earlier session gets that
        # session's expirations, not tonight's.
        q = {**ask.combo, "expiration": ALL_EXPIRATIONS, "source": source, "day": tape.day_of(ask.combo)}
        data = tape.read_by_expiration(store, q, 0, 0)
        earlier = []
        if data.get("lastMs") is not None:
            sessions, span, _ = earlier_days(source, ask, q["day"], data["lastMs"])
            for s in sessions:
                end = tape.expiration_day_start_ms(s["day"], is_future(ask.symbol)) + span
                totals = kept.get(
                    (source, "by_expiration", ask.symbol, ask.root, s["day"], span), EARLIER_S,
                    lambda s=s, end=end: ai.by_expiration_totals(
                        tape.read_by_expiration(store, {**q, "day": s["day"]}, 0, end)))
                earlier.append({"day": s["day"], **totals})
        return ai.context_from_flow_by_expiration({"day": q["day"], **data}, ask.detail, earlier)

    folder = tape_folder or PATHS.tape

    def order_flow(ask: ai.Ask) -> str:
        """The selected symbol's own prints, as the order-flow cards read
        them: today's session, or the latest one with prints when today has
        none yet (a weekend, before the open)."""
        symbol = ask.symbol
        source, _ = tape.choose_stock_source(store, symbol, None, recorded_by(connections, symbol, own=True))
        if not source:
            return ai.context_from_order_flow(symbol, None, None, [])
        day, today = tape_day(now_et(), is_future(symbol)), True
        minutes = tape.read_stock_minutes(store, source, symbol, day, 0)
        prior = tape.read_stock_prior(store, source, symbol, day)
        if not minutes and prior:
            day, today = prior["date"], False
            minutes = tape.read_stock_minutes(store, source, symbol, day, 0)
            prior = tape.read_stock_prior(store, source, symbol, day)
        orders = _shared_prints(folder).read(source, symbol, day) if minutes else None
        return ai.context_from_order_flow(symbol, day, source, minutes, orders, prior, ask.detail, today)

    def order_book(ask: ai.Ask) -> str:
        """The selected symbol's book over the half hour to its newest
        snapshot (server/book.py, as the heatmap reads it)."""
        latest = book.latest_ms(folder, ask.symbol)
        data = (book.read(folder, ask.symbol, latest + 1, ai.BOOK_WINDOW_MS, ai.BOOK_COLUMNS)
                if latest is not None else {"recorder": book.has_book(folder)})
        return ai.context_from_book(ask.symbol, data, latest, int(time.time() * 1000), ask.detail)

    def oi_change(ask: ai.Ask) -> str:
        source = source_of(ask)
        today = tape.day_of({**ask.combo, "expiration": ALL_EXPIRATIONS})
        data = tape.read_oi_change(store, source, ask.symbol, ask.root, today) if source else None
        return ai.context_from_oi_change(data, ask.symbol, ask.root, ask.detail)

    return [
        ai.Part("flow", "Flow", flow, rules=ai.PART_RULES["flow"], ask=True, starters=(
            ("Describe today's flow",
             "Describe today's options flow for {symbol}: where contracts were bought and sold, at which "
             "strikes, and how calls compare with puts."),
            ("Largest orders",
             "What were the largest orders in {symbol} today, and was each one bought or sold?"),
        ),
                recorded=True,
                title="The recorded tape for the selected expiration: contracts bought and sold by "
                      "strike, and the largest orders."),
        ai.Part("flow_expirations", "Flow by expiration", flow_expirations, rules=ai.PART_RULES["flow_expirations"], ask=True, starters=(
            ("By expiration",
             "Which {symbol} expirations saw the most buying and the most selling today, and at which strikes?"),
        ),
                recorded=True,
                title="Every expiration recorded today side by side, as the Flow tab's Tape by expiration "
                      "map shows the whole session: each one's contracts bought and sold, its net and "
                      "its busiest strikes. One line an expiration."),
        ai.Part("oi_change", "Open interest change", oi_change, rules=ai.PART_RULES["oi_change"], ask=True, starters=(
            ("Open interest change",
             "Where did {symbol}'s open interest change most since the settlement before, and does the "
             "tape show those contracts were bought or sold?"),
        ),
                recorded=True,
                title="How each contract's open interest changed between the last two mornings the "
                      "recorder saved it (contracts opened minus closed), beside what the tape saw it "
                      "trade that day, bought or sold. Needs two days of recording."),
        ai.Part("order_flow", "Order flow", order_flow, rules=ai.PART_RULES["order_flow"], ask=True, starters=(
            ("Order flow",
             "Who has been buying or selling {symbol} itself today: the delta through the session, the prices "
             "where it traded most, and the largest orders?"),
        ),
                recorded=True,
                title="The selected symbol's own trades (a stock's shares, a future's contracts), as the "
                      "order-flow cards show them: bought and sold, delta by hour, volume by price and the "
                      "largest orders. An index has none: pick /ES or SPY."),
        ai.Part("order_book", "Order book", order_book, rules=ai.PART_RULES["order_book"], ask=True, starters=(
            ("Order book",
             "Where are the largest resting bids and offers in {symbol}'s order book, and has the book leaned "
             "to one side over the last half hour?"),
        ),
                recorded=True,
                title="The selected symbol's IBKR order book: its newest snapshot level by level, the two "
                      "sides' size over the last half hour, and the largest sizes that rested. Needs an IBKR "
                      "connection; an index has none."),
    ]


_prints_readers: dict = {}


def _shared_prints(folder) -> prints.Prints:
    """One Prints per tape folder for the AI parts: its day states are kept
    between questions, as the route's are."""
    key = str(folder)
    if key not in _prints_readers:
        _prints_readers[key] = prints.Prints(folder)
    return _prints_readers[key]


def _positive_float(request: Request, name: str) -> float:
    try:
        n = float(request.query_params.get(name) or 0)
    except ValueError:
        return 0.0
    return n if math.isfinite(n) and n > 0 else 0.0


def make_router(ctx, tape_folder=None):
    router = APIRouter()
    store = ctx.store
    tape_folder = tape_folder or PATHS.tape
    tape_prints = prints.Prints(tape_folder)
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPX")).upper()
    default_root = str(ctx.dashboard.get(
        "default_root", "SPXW" if default_symbol == "SPX" else default_symbol)).upper()

    def read(request: Request) -> tuple[dict, list[str]]:
        """The combo asked for, with the source to read, and every source."""
        p = params.combo(request, default_symbol, default_root)
        p["day"] = tape.day_of({**p, "day": request.query_params.get("day")})
        p["source"], have = tape.choose_source(
            store, p["symbol"], p["root"], request.query_params.get("source"),
            recorded_by(ctx.connections, p["symbol"]))
        return p, have

    def chains_source(symbol: str) -> str:
        """The connection whose snapshots and readings of `symbol` are read."""
        cid = ctx.connections.serving("option_chains", symbol)
        if cid is None:
            raise NotConnected("option_chains")
        return cid

    @router.get("/recorded")
    def recorded():
        combos, every = ctx.recording.recorded() if ctx.recording else ([], [])
        out = [{"symbol": c.symbol, "root": c.root, "all": c in every, "recording": True} for c in combos]
        listed = {(c["symbol"], c["root"]) for c in out}
        out += [{"symbol": s, "root": r, "all": several, "recording": False}
                for s, r, several in tape.stored(store) if (s, r) not in listed]
        return {"combos": out}

    @router.get("/sessions")
    def sessions(request: Request):
        p, have = read(request)
        return {"symbol": p["symbol"], "root": p["root"], "source": p["source"], "sources": have,
                "sessions": tape.read_sessions(store, p["source"], p["symbol"], p["root"])}

    @router.get("/minutes")
    def minutes(request: Request):
        """`since` (exclusive) lets a polling chart fetch only the new minutes."""
        p, have = read(request)
        return {**p, "sources": have, "columns": tape.FLOW_COLUMNS,
                "minutes": tape.read_minutes(store, p, params.positive_int(request, "since"))}

    @router.get("/by-expiration")
    def by_expiration(request: Request):
        """Each expiration recorded on `day`, its strikes summed over `from`
        to `to` (epoch ms; absent: the whole day)."""
        p, have = read(request)
        return {**p, "sources": have, "columns": tape.FLOW_COLUMNS,
                **tape.read_by_expiration(store, p, params.positive_int(request, "from"),
                                          params.positive_int(request, "to"))}

    @router.get("/flags")
    def flags(request: Request):
        """Large orders, newest first. `min` filters by premium, judging a
        package leg on its package's total so spreads come back whole."""
        p, have = read(request)
        return {**p, "sources": have,
                "flags": tape.read_flags(store, p, params.positive_int(request, "since"),
                                         params.positive_int(request, "min"))}

    @router.get("/stock")
    def stock(request: Request):
        """A symbol's own prints (a stock's shares, a future's contracts)
        per minute and price level, with side. `date` is the tape's trading
        day (default today's; a future's is its session); `since` as for
        minutes. Its source is chosen among those holding its own prints,
        which needn't be the one its options' tape comes from. `prior` is
        the newest earlier day with prints and its volume, when there is
        one; left out of a `since` read, which already has it."""
        symbol = params.symbol(request.query_params.get("symbol"), "SPY")
        date = request.query_params.get("date") or ""
        if not params.DATE_RE.match(date):
            date = tape_day(now_et(), is_future(symbol))
        source, have = tape.choose_stock_source(store, symbol, request.query_params.get("source"),
                                                recorded_by(ctx.connections, symbol, own=True))
        since = params.positive_int(request, "since")
        out = {"symbol": symbol, "date": date, "source": source, "sources": have,
               "columns": tape.STOCK_COLUMNS,
               "minutes": tape.read_stock_minutes(store, source, symbol, date, since)}
        if not since:
            prior = tape.read_stock_prior(store, source, symbol, date)
            if prior:
                out["prior"] = prior
        return out

    @router.get("/stock-earlier")
    def stock_earlier(request: Request):
        """As /stock, for the `days` days with prints before `date` (up to
        9), oldest first: the footprint over several sessions."""
        symbol = params.symbol(request.query_params.get("symbol"), "SPY")
        date = request.query_params.get("date") or ""
        if not params.DATE_RE.match(date):
            date = tape_day(now_et(), is_future(symbol))
        source, have = tape.choose_stock_source(store, symbol, request.query_params.get("source"),
                                                recorded_by(ctx.connections, symbol, own=True))
        return {"symbol": symbol, "date": date, "source": source, "columns": tape.STOCK_COLUMNS,
                **tape.read_stock_earlier(store, source, symbol, date, params.positive_int(request, "days"))}

    @router.get("/prints")
    def prints_read(request: Request):
        """A symbol's own prints one by one (server/prints.py): its large
        orders, at least `min` each (default: the day's auto size), and with
        `range` (a price) its range bars. `since` (ms) returns only bars
        still going then and orders whose outcome may have changed since.
        `available` false when this computer's recorder has no tape for it."""
        symbol = params.symbol(request.query_params.get("symbol"), "SPY")
        date = request.query_params.get("date") or ""
        if not params.DATE_RE.match(date):
            date = tape_day(now_et(), is_future(symbol))
        source, have = tape.choose_stock_source(store, symbol, request.query_params.get("source"),
                                                recorded_by(ctx.connections, symbol, own=True))
        out = tape_prints.read(source, symbol, date, range_size=_positive_float(request, "range") or None,
                               min_size=params.positive_int(request, "min") or None,
                               since=params.positive_int(request, "since"))
        return {**out, "sources": have}

    @router.get("/book")
    def book_read(request: Request):
        """The order book over time (server/book.py): `seconds` (or
        `minutes`) up to `end` (ms, default now), in at most `columns`
        slices, with the symbol's own trades. `recorder` false when this
        computer records no book, so the card stays hidden; `latest` is the
        newest snapshot, for a card whose window has none."""
        symbol = params.symbol(request.query_params.get("symbol"), "/ES")
        window_ms = params.positive_int(request, "seconds") * 1000 or \
            (params.positive_int(request, "minutes") or 30) * 60_000
        window_ms = max(book.MIN_WINDOW_MS, min(window_ms, book.MAX_WINDOW_MS))
        columns = params.positive_int(request, "columns") or 600
        now = int(time.time() * 1000)
        day = request.query_params.get("day") or ""
        before = None
        if params.DATE_RE.match(day) and day != tape_day(now_et(), is_future(symbol)):
            before = prints.day_start_ms(day, is_future(symbol)) + prints.DAY_MS
        latest = book.latest_ms(tape_folder, symbol, before)
        end = params.positive_int(request, "end")
        live = not end and before is None
        if not end:
            # Live: now, unless the book stopped before this window (a
            # night, a weekend): then the last window that has one.
            end = before or now
            if latest and latest < end - window_ms:
                end, live = latest + 60_000, False
        trade_source, _ = tape.choose_stock_source(store, symbol, request.query_params.get("source"),
                                                   recorded_by(ctx.connections, symbol, own=True))
        out = book.read(tape_folder, symbol, end, window_ms, columns, trade_source or None)
        out.update(latest=latest, live=live)
        return out

    @router.get("/option-volume")
    def option_volume(request: Request):
        p = params.combo(request, default_symbol, default_root)
        text = store.get_snapshot(chains_source(p["symbol"]), f"snapshot:{p['symbol']}:{p['root']}:{p['expiration']}")
        if text is None:
            return JSONResponse({"error": "no snapshot yet for this symbol/root/expiration", **p}, 404)
        # json.dumps as the store wrote it: it lets a NaN through, FastAPI's encoder doesn't.
        return Response(json.dumps(volume_view(json.loads(text)), separators=(",", ":")),
                        media_type="application/json")

    @router.get("/volume-history")
    def volume_history(request: Request):
        p = params.combo(request, default_symbol, default_root)
        return {**p, "readings": store.volume_readings(chains_source(p["symbol"]), p["symbol"], p["root"],
                                                       p["expiration"],
                                                       params.session(request, p["symbol"]))}

    return router
