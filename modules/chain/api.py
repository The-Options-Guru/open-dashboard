"""The Chain tab's routes, at /api/m/chain/.

    chain   GET ?symbol=&root=&expiration=: the option chain for one root and
            expiration, calls and puts side by side by strike, with spot,
            and each contract's open interest change since the settlement
            before (server/chain_oi.py; `oiChange` says when each was seen),
            its greeks from its IV (core/gex.contract_greeks), the strikes
            nearest 16 delta each side (`sd16`, about one standard deviation)
            and 2.5 delta (`sd2`, about two)
            and the expected move to expiration (`move`, core/moves.py, as
            the Exposure tab's)
    oi-earlier  GET ?symbol=&root=&expiration=: the earlier figures this copy
            kept, for another computer that shows its recordings
            (server/remote.py); that computer's chain uses them

The example module (docs/writing-a-module.md): small on purpose, and written
to be copied. It asks for capabilities, never a vendor; says plainly when a
capability is missing or the provider fails, instead of raising; and keeps a
short cache so several open windows polling the same chain cost one fetch.
The one thing stored is each chain's open interest, for its change.
"""

import json
import logging
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected
from connectors.base import OptionChains, Quotes
from core import ai
from core.gex import (compute_gex, computed_ivs, contract_greeks, delta_strikes, estimate_effective_spot,
                      years_to_expiry)
from core.moves import atm_terms
from core.sessions import now_et
from core.snapshot import ALL_EXPIRATIONS
from server import chain_oi, params
from server.gex_refresh import snapshot_key
from server.remote import RemoteError

log = logging.getLogger("open-dashboard")

# A chain asked for again within this long is served from memory.
CACHE_S = 10
# The same, for the AI: the page reads the context to show it, then the
# question sends it.
AI_CACHE_S = 15


def _side(c: dict, computed: dict, earlier: dict | None, greeks) -> dict:
    iv = c["vendor_iv"] if c["vendor_iv"] is not None else computed.get((c["strike"], c["right"]))
    return {"bid": c["bid"], "ask": c["ask"], "last": c["last"], "volume": c["volume"],
            "oi": c["open_interest"], "oiChange": chain_oi.change(c, earlier), "iv": iv,
            **(greeks(c, iv) if greeks else {})}


def by_strike(contracts: list[dict], root: str, computed: dict | None = None,
              earlier: dict | None = None, greeks=None) -> list[dict]:
    """One row per strike of `root`, lowest first: {strike, call, put}, with
    None for a side that isn't listed. `computed`: IVs to show where the
    vendor sends none, {(strike, right): iv}. `earlier`: chain_oi.observe's
    figures to set open interest against. `greeks(contract, iv)`: the fields
    to add to each side (delta, gamma, theta, vega)."""
    rows: dict[float, dict] = {}
    for c in contracts:
        if c["root"] != root:
            continue
        row = rows.setdefault(c["strike"], {"strike": c["strike"], "call": None, "put": None})
        row[c["right"]] = _side(c, computed or {}, earlier, greeks)
    return [rows[k] for k in sorted(rows)]


def make_jobs(ctx):
    """Open interest of the next ten expirations of the symbols on the GEX
    tab's background list, for the change, without anyone opening them
    (server/chain_oi.py OIKeeper). None without that list."""
    watch = ctx.jobs.get("gex_watch")
    if watch is None or ctx.store is None:
        return {}
    return {"chain_oi": chain_oi.OIKeeper(watch, ctx.connections, ctx.store)}


def make_ai_parts(ctx):
    """What the AI may read of this tab: the selected expiration's chain,
    around spot. Spot is the Exposure tab's stored one when it has the
    selection (so the two parts agree), else a quote."""
    connections, store = ctx.connections, ctx.store
    risk_free_rate = float(ctx.dashboard.get("risk_free_rate", 0.05))
    kept = ai.Kept()

    def spot_of(ask: ai.Ask, source: str) -> float | None:
        text = store.get_snapshot(source, snapshot_key(ask.symbol, ask.root, ask.expiration))
        spot = json.loads(text).get("spot") if text else None
        if spot is None and connections.serving("quotes", ask.symbol):
            try:
                q = connections.get("quotes", ask.symbol).quote(ask.symbol)
                spot = q["last"] if q["last"] is not None else q["close"]
            except ConnectorError as e:
                log.warning("ai quote %s: %s", ask.symbol, e)
        return spot

    def chain(ask: ai.Ask) -> str:
        source = connections.serving("option_chains", ask.symbol)
        if source is None:
            return "Option chain: no connection provides option chains."
        if ask.expiration == ALL_EXPIRATIONS:
            return ai.context_from_chain(None, ask.root, ask.expiration, None)
        key = (source, ask.symbol, ask.expiration)
        try:
            contracts = kept.get(key, AI_CACHE_S,
                                 lambda: connections.get("option_chains", ask.symbol).chain(ask.symbol, ask.expiration))
        except ConnectorError as e:
            log.warning("ai chain %s: %s", key, e)
            contracts = None
        spot = spot_of(ask, source)
        computed = {}
        if contracts and any(c["vendor_iv"] is None for c in contracts if c["root"] == ask.root):
            chains = connections.get("option_chains", ask.symbol)
            terms = (chains.option_terms(ask.symbol) if hasattr(chains, "option_terms")
                     else OptionChains.option_terms(chains, ask.symbol))
            computed = computed_ivs([c for c in contracts if c["root"] == ask.root], spot,
                                    ask.expiration, risk_free_rate, now_et(), terms["futures"])
        return ai.context_from_chain(contracts, ask.root, ask.expiration, spot, computed, ask.detail)

    return [ai.Part("chain", "Chain", chain, rules=ai.PART_RULES["chain"], ask=True, starters=(
        ("Describe the chain",
         "Describe {symbol}'s option chain for this expiration: where volume and open interest are "
         "concentrated around spot."),
        ("IV across strikes",
         "How does implied volatility change across {symbol}'s strikes for this expiration, and what "
         "does that skew mean?"),
        ("Busiest strikes",
         "Which {symbol} strikes have the most volume against their open interest for this expiration?"),
        ("Bid and ask",
         "How wide is the gap between bid and ask near the money for {symbol}, and where does it widen?"),
    ),
                    title="The selected expiration's option chain around spot: bid, ask, volume, open "
                          "interest and IV by strike.")]


def make_router(ctx):
    router = APIRouter()
    connections, store = ctx.connections, ctx.store
    remote = ctx.remote
    default_symbol = str(ctx.dashboard.get("default_symbol", "SPX")).upper()
    risk_free_rate = float(ctx.dashboard.get("risk_free_rate", 0.05))
    cache: dict[tuple, tuple[float, list]] = {}
    lock = threading.Lock()

    def contracts(source: str, symbol: str, expiration: str) -> list[dict]:
        # Keyed by source too: switching connections never serves the old one's chain.
        key = (source, symbol, expiration)
        with lock:
            hit = cache.get(key)
            if hit and time.time() - hit[0] < CACHE_S:
                return hit[1]
            chain = connections.get("option_chains", symbol).chain(symbol, expiration)
            cache[key] = (time.time(), chain)
            return chain

    @router.get("/oi-earlier")
    def oi_earlier(request: Request):
        """The earlier open interest this copy kept for one expiration, for
        another computer showing this one's recordings (server/remote.py)."""
        p = params.combo(request, default_symbol, default_symbol)
        if store is None or p["expiration"] == "ALL":
            return {"earlier": None}
        return {"earlier": chain_oi.earlier_figures(store, p["symbol"], p["root"], p["expiration"])}

    @router.get("/chain")
    def chain(request: Request):
        p = params.combo(request, default_symbol, default_symbol)
        if p["expiration"] == "ALL":
            return JSONResponse({"error": "pick one expiration", **p}, 400)
        source = connections.serving("option_chains", p["symbol"])
        if source is None:
            raise NotConnected("option_chains")   # the app answers 503, naming it
        try:
            listed = [c for c in contracts(source, p["symbol"], p["expiration"]) if c["root"] == p["root"]]
        except ConnectorError as e:
            log.warning("chain %s: %s", p, e)
            return JSONResponse({"error": "data provider unavailable", **p}, 502)

        # Spot is optional: without a quotes connection the table still works,
        # it just can't mark the money. A future is quoted where its options are.
        chains = connections.get("option_chains", p["symbol"])
        terms = (chains.option_terms(p["symbol"]) if hasattr(chains, "option_terms")
                 else OptionChains.option_terms(chains, p["symbol"]))
        quotes = chains if terms["futures"] and isinstance(chains, Quotes) else (
            connections.get("quotes", p["symbol"]) if connections.serving("quotes", p["symbol"]) else None)
        spot = None
        if quotes is not None:
            try:
                q = quotes.quote(p["symbol"])
                spot = q["last"] if q["last"] is not None else (q["close"] or q["prevclose"])
            except ConnectorError as e:
                log.warning("chain quote %s: %s", p["symbol"], e)
        # The IV column: the vendor's, or solved from the mid where it sends none.
        now = now_et()
        computed = {}
        if any(c["vendor_iv"] is None for c in listed):
            computed = computed_ivs(listed, spot, p["expiration"], risk_free_rate, now, terms["futures"])
        # The greeks and the expected move, from the forward the chain prices
        # off (put-call parity), as the Exposure tab works them out.
        move = None
        forward = None
        if listed:
            fallback = spot or sorted(c["strike"] for c in listed)[len(listed) // 2]
            forward = estimate_effective_spot(listed, fallback)
            try:
                rows = compute_gex(listed, forward, p["expiration"], risk_free_rate, now,
                                   terms["multiplier"], terms["futures"])
                move = atm_terms(p["expiration"], listed, rows, forward, now)
            except Exception:  # noqa: BLE001 -- the chain is worth showing without it
                log.exception("chain expected move %s", p)
        t = years_to_expiry(p["expiration"], now)

        def greeks(c, iv):
            return contract_greeks(forward, c["strike"], t, risk_free_rate, iv, c["right"], terms["futures"])
        earlier = None
        if store is not None:
            try:
                earlier = chain_oi.observe(store, source, p["symbol"], p["root"], p["expiration"], listed)
            except Exception:  # noqa: BLE001 -- the chain is worth showing without it
                log.exception("chain open interest %s", p)
        if remote is not None and remote.active:
            # The computer that records has been open every day, this one may
            # not have: its earlier figures, when it has them.
            try:
                theirs = remote.get_json("/api/m/chain/oi-earlier", {k: p[k] for k in ("symbol", "root",
                                                                                      "expiration")})
                earlier = theirs.get("earlier") or earlier
            except RemoteError as e:
                log.warning("chain open interest from the other computer %s: %s", p, e)
        strikes = by_strike(listed, p["root"], computed, earlier, greeks if forward else None)
        return {**p, "source": source, "spot": spot, "forward": forward,
                "oiChange": earlier and {"fromMs": earlier["prevSeenMs"], "toMs": earlier["curSeenMs"]},
                "strikes": strikes, "sd16": delta_strikes(strikes), "sd2": delta_strikes(strikes, 0.025), "move": move}

    return router
