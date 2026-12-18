"""The GEX tab's routes, at /api/m/gex/.

    snapshot        the stored snapshot for a combo
    refresh         rebuild it from the option chains (throttled, see below)
    gex-history     the session's stored readings: spot, flip, walls, net GEX
    gex-sessions    days with 0DTE readings, for the session picker
    watch           GET: the symbols whose readings are kept in the background
                    (server/gex_watch.py), and how many this copy may keep;
                    PUT {combos: [{symbol, root}]}: change them

Snapshots are served without their volume and flow GEX, which are the Flow
tab's (modules/flow/api.py, core/snapshot.volume_view). Refresh is here
either way: the Flow tab asks this route to rebuild a stale snapshot.

Everything stored is labelled with the connection serving option_chains, and
read back for that connection only: switching vendors starts a fresh history
rather than mixing two (server/store.py). Switching back finds the old one.
"""

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from connectors import ConnectorError, NotConnected
from core import ai
from core.paths import PATHS
from core.snapshot import without_volume
from core.sessions import now_et
from server import open_moves, params
from server.gex_refresh import GexRefresher, RefreshFailed, snapshot_key
from server.gex_watch import GexWatch, parse_watch

log = logging.getLogger("open-dashboard")


# The questions the tab's ask box offers (core/ai/parts.py): what the data
# shows and what its terms mean, never what to do about it.
STARTERS = (
    ("Describe exposure",
     "Describe {symbol}'s exposure as it stands: where spot sits against the gamma flip, the call wall "
     "and the put wall, and whether net gamma is positive or negative."),
    ("Key levels",
     "Which strikes carry the most gamma for {symbol}, and what do its gamma flip, call wall and put "
     "wall each mean?"),
    ("Above or below the flip",
     "Is {symbol} above or below its gamma flip, and what does that usually mean for how dealers hedge "
     "and how price tends to move?"),
    ("DEX, vanna and charm",
     "What do {symbol}'s delta, vanna and charm exposure show, in plain terms?"),
)


def make_jobs(ctx):
    """The background readings (server/gex_watch.py): GEX kept for the
    symbols the user chose, one on a free copy and more with premium. The
    Chain tab's open interest follows the same list (modules/chain/api.py)."""
    refresher = GexRefresher(ctx.connections, ctx.store, float(ctx.dashboard.get("risk_free_rate", 0.05)))
    return {"gex_watch": GexWatch(PATHS.gex_watch, refresher, ctx.connections, premium=ctx.premium)}


def make_ai_parts(ctx):
    """What the AI may read of this tab: the stored snapshot's levels and
    exposure, for the connection serving option_chains."""
    def gex(ask: ai.Ask) -> str:
        source = ctx.connections.serving("option_chains", ask.symbol)
        text = (ctx.store.get_snapshot(source, snapshot_key(ask.symbol, ask.root, ask.expiration))
                if source is not None else None)
        return ai.context_from_snapshot(json.loads(text) if text else None, ask.symbol, ask.root,
                                        ask.expiration, ask.detail)

    return [ai.Part("gex", "Exposure", gex, rules=ai.PART_RULES["gex"], ask=True,
                    title="The Exposure tab's levels and GEX, DEX, vanna and charm.",
                    starters=STARTERS)]


def _json(payload: dict) -> Response:
    """Serialised as the store wrote it (json.dumps), which a NaN in a stored
    snapshot survives; FastAPI's own encoder refuses one."""
    return Response(json.dumps(payload, separators=(",", ":")), media_type="application/json")


def make_router(ctx):
    router = APIRouter()
    connections, store = ctx.connections, ctx.store
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPX")).upper()
    default_root = str(ctx.dashboard.get(
        "default_root", "SPXW" if default_symbol == "SPX" else default_symbol)).upper()
    risk_free_rate = float(ctx.dashboard.get("risk_free_rate", 0.05))

    watch = ctx.jobs.get("gex_watch")
    # Shared with the background readings when they run, so the two never
    # fetch one chain twice at once.
    refresher = watch.refresher if watch is not None else GexRefresher(connections, store, risk_free_rate)

    def combo(request: Request) -> dict:
        return params.combo(request, default_symbol, default_root)

    def source(symbol: str) -> str:
        """The connection `symbol`'s snapshots come from, which labels what's stored."""
        return refresher.source(symbol)

    def key(p: dict) -> str:
        return snapshot_key(p["symbol"], p["root"], p["expiration"])

    def shown(p: dict, text: str) -> dict:
        """The snapshot as the tab gets it: no volume, and the expected moves
        fixed at the open beside its live ones (server/open_moves.py)."""
        snap = without_volume(json.loads(text))
        snap["openMoves"] = open_moves.opening(store, source(p["symbol"]), p["symbol"], p["root"], now_et())
        return snap

    @router.get("/snapshot")
    def snapshot(request: Request):
        p = combo(request)
        text = store.get_snapshot(source(p["symbol"]), key(p))
        if text is None:
            return JSONResponse({"error": "no snapshot yet for this symbol/root/expiration", **p}, 404)
        return _json(shown(p, text))

    @router.get("/refresh")
    def refresh(request: Request):
        p = combo(request)
        try:
            text = refresher.refresh(p["symbol"], p["root"], p["expiration"])
        except RefreshFailed as e:
            return JSONResponse(e.payload, e.status)
        k = key(p)
        if request.query_params.get("withSnapshot") == "1":
            return _json({"ok": True, "key": k, "snapshot": shown(p, text)})
        return {"ok": True, "key": k}

    @router.get("/gex-history")
    def gex_history(request: Request):
        p = combo(request)
        return {**p, "points": store.gex_points(source(p["symbol"]), p["symbol"], p["root"], p["expiration"],
                                                params.session(request, p["symbol"]))}

    @router.get("/gex-sessions")
    def gex_sessions(request: Request):
        p = combo(request)
        return {"symbol": p["symbol"], "root": p["root"],
                "sessions": store.gex_sessions(source(p["symbol"]), p["symbol"], p["root"])}

    # -- readings kept in the background ------------------------------------------

    @router.get("/watch")
    def get_watch():
        if watch is None:
            return JSONResponse({"error": "background readings aren't available here"}, 404)
        return watch.status()

    @router.put("/watch")
    async def put_watch(request: Request):
        if watch is None:
            return JSONResponse({"error": "background readings aren't available here"}, 404)
        try:
            body = await request.json()
            rows = body.get("combos") if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise ValueError("combos must be a list")
            if not all(isinstance(r, dict) for r in rows):
                raise ValueError("each entry needs a symbol and a root")
            combos = parse_watch([f"{r.get('symbol', '')}:{r.get('root', '')}" for r in rows])
            if watch.limit() is not None and len(combos) > watch.limit():
                raise ValueError(watch.limit_message())
        except (ValueError, TypeError) as e:
            return JSONResponse({"error": str(e)}, 400)
        new = [c for c in combos if c not in watch.combos]
        if new:
            # A typo'd root would record nothing: check it against the chains.
            try:
                for c in new:
                    chains = connections.get("option_chains", c.symbol)
                    roots = await run_in_threadpool(chains.option_roots, c.symbol)
                    if c.root not in roots:
                        listed = ", ".join(roots) if roots else "none"
                        return JSONResponse(
                            {"error": f"{c.symbol} has no option root {c.root} (listed: {listed})"}, 400)
            except NotConnected:
                return JSONResponse({"error": "no connection provides option chains"}, 503)
            except ConnectorError as e:
                return JSONResponse({"error": f"couldn't check with the data provider: {e}"}, 502)
        watch.save(combos)
        return watch.status()

    return router
