"""Build one GEX snapshot: fetch chains through the connectors, compute, trim.

The payload is stored whole and served in two parts: without_volume() to
modules/gex/web/dashboard.js, volume_view() to modules/flow/web/volume.js. Totals,
walls and the gamma flip are computed from the FULL chain before the
strike-window trim; moving them after the trim would silently understate every
aggregate.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from connectors.base import OptionChains, Quotes
from .gex import compute_gex, estimate_effective_spot, merge_across_expirations, years_to_expiry
from .levels import find_gamma_flip, find_walls, find_zero_gamma, gamma_legs
from .moves import atm_terms, expected_moves

# How many expirations every refresh fetches. The heatmap shows the term
# structure regardless of the "All expirations" toggle, so this is always fetched.
MAX_EXPIRATIONS = 10
ALL_EXPIRATIONS = "ALL"

# Strikes nearest spot kept in the payload. The UI's widest concrete setting is
# 80 strikes and the heatmap caps at 60 rows; 160 still covers ~98.6% of total
# absolute gamma on SPX 0DTE at under half the size of the full chain.
STORED_STRIKE_WINDOW = 160

# The vendor's own greeks are hidden in the UI; their totals are still kept.
INCLUDE_VENDOR_GREEKS = False
VENDOR_STRIKE_FIELDS = ("callIvVendor", "putIvVendor", "callGammaVendor", "putGammaVendor",
                        "gexVendor", "gexVendorAbs")
VENDOR_POINT_FIELDS = ("gexVendor", "gexVendorAbs")

FETCH_WORKERS = 5

# DEX, vanna and charm in the heatmap's points, net and total.
EXPOSURE_POINT_FIELDS = ("dex", "dexAbs", "vanna", "vannaAbs", "charm", "charmAbs")

# Contracts traded, and gamma weighted by it (flow GEX). The Flow tab shows
# these; the GEX tab is served the snapshot without them (without_volume),
# apart from the totals, which its tiles show beside the open-interest ones.
VOLUME_STRIKE_FIELDS = ("callVolume", "putVolume", "callGexVolume", "putGexVolume")
VOLUME_POINT_FIELDS = ("callVolume", "putVolume")
VOLUME_TOTAL_FIELDS = ("totalGexVolume", "totalGexVolumeAbs")
# DEX, vanna and charm by volume are kept as totals only (exposuresVolume):
# no chart draws them by strike, so the stored rows go without.
VOLUME_EXPOSURE_FIELDS = tuple(f"{side}{x}Volume" for side in ("call", "put") for x in ("Dex", "Vanna", "Charm"))


class RefreshError(Exception):
    """A refresh that can't succeed, with a reason fit to show the user.
    `structural` failures (wrong root/expiration) won't fix themselves today;
    the others are worth retrying soon."""

    def __init__(self, reason: str, structural: bool = True):
        super().__init__(reason)
        self.reason = reason
        self.structural = structural


def nearest_strikes(rows: list[dict], spot: float, n: int) -> list[dict]:
    """The n strikes closest to spot, in ascending strike order."""
    if len(rows) <= n:
        return rows
    near = sorted(rows, key=lambda r: abs(r["strike"] - spot))[:n]
    return sorted(near, key=lambda r: r["strike"])


def _omit(row: dict, fields) -> dict:
    return row if INCLUDE_VENDOR_GREEKS else {k: v for k, v in row.items() if k not in fields}


def _sum_or_none(values: list) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def build_snapshot(chains: OptionChains, quotes: Quotes, symbol: str, root: str,
                   expiration: str, now: datetime, risk_free_rate: float,
                   only_expiration: bool = False, on_chain=None) -> dict:
    """Fetch, compute and return one snapshot payload. Raises RefreshError.
    `chains` and `quotes` may be different connections.

    `only_expiration` fetches the one expiration asked for instead of the
    nearest MAX_EXPIRATIONS: a background reading (server/gex_watch.py)
    needs its levels and totals, not the heatmap, and costs one chain call
    instead of ten. Its byExpiration holds that expiration only.

    `on_chain(expiration, contracts)` is handed each expiration's contracts
    of the root as fetched (server/chain_oi.py keeps their open interest)."""
    is_all = expiration == ALL_EXPIRATIONS
    # Recorded and fake vendors don't subclass OptionChains: theirs are a stock's.
    terms = (chains.option_terms(symbol) if hasattr(chains, "option_terms")
             else OptionChains.option_terms(chains, symbol))
    if terms["futures"] and isinstance(chains, Quotes):
        quotes = chains   # a future is quoted where its options are, not by a stock feed

    # The nearest expirations of this root, not of the symbol: SPX's or an
    # E-mini's morning-settled quarterly is months past the dailies.
    if hasattr(chains, "root_expirations"):
        expirations = chains.root_expirations(symbol).get(root) or []
    else:   # recorded and fake vendors (see option_terms above)
        expirations = chains.expirations(symbol)
    quote = quotes.quote(symbol)
    quote_spot = quote.get("last") or quote.get("close") or quote.get("prevclose")
    if not quote_spot:
        raise RefreshError("no spot price in quote response", structural=False)
    if not is_all and expiration not in expirations:
        raise RefreshError(f"no {symbol} expiration on {expiration}")

    # A slow source (Connector.max_expirations) reads fewer; the one asked
    # for is always among them.
    limit = min(MAX_EXPIRATIONS, getattr(chains, "max_expirations", None) or MAX_EXPIRATIONS)
    nearest = sorted(expirations)[:limit]
    if only_expiration and not is_all:
        targets = [expiration]
    elif is_all or expiration in nearest or limit == MAX_EXPIRATIONS:
        targets = nearest
    else:
        targets = nearest[:limit - 1] + [expiration]
    if not targets:
        raise RefreshError(f"no {symbol} expirations available")

    def one(exp: str):
        # Chains are keyed off the underlying; roots sharing an expiration
        # (SPX monthly vs SPXW) are told apart per contract.
        chain = [c for c in chains.chain(symbol, exp) if c["root"] == root]
        if not chain:
            return None
        if on_chain is not None:
            on_chain(exp, chain)
        spot = estimate_effective_spot(chain, quote_spot)
        rows = compute_gex(chain, spot, exp, risk_free_rate, now, terms["multiplier"], terms["futures"])
        return {"expiration": exp, "spot": spot, "rows": rows,
                "atm": atm_terms(exp, chain, rows, spot, now)}

    with ThreadPoolExecutor(max_workers=getattr(chains, "fetch_workers", None) or FETCH_WORKERS) as pool:
        results = [r for r in pool.map(one, targets) if r is not None]
    if not results:
        raise RefreshError(f"no {root} contracts for any of {len(targets)} nearest expirations")

    if is_all:
        rows = merge_across_expirations([r["rows"] for r in results])
        # The nearest expiration's parity spot stands in for "the" spot.
        spot = results[0]["spot"]
        included = [r["expiration"] for r in results]
    else:
        match = next((r for r in results if r["expiration"] == expiration), None)
        if match is None:
            raise RefreshError(f"no {root} contracts for {expiration}")
        rows, spot, included = match["rows"], match["spot"], [expiration]

    by_expiration = [{
        "expiration": r["expiration"],
        "points": [{
            "strike": x["strike"], "gex": x["gexComputed"], "gexVendor": x["gexVendor"],
            "gexAbs": x["gexComputedAbs"], "gexVendorAbs": x["gexVendorAbs"],
            "callOi": x["callOi"], "putOi": x["putOi"],
            "callVolume": x["callVolume"], "putVolume": x["putVolume"],
            **{k: x[k] for k in EXPOSURE_POINT_FIELDS},
        } for x in r["rows"]],
    } for r in results]

    # Everything aggregate comes from the complete chain, before the trim.
    call_wall, put_wall = find_walls(rows, spot)
    # Zero gamma reprices each expiration's own contracts, so it reads the
    # per-expiration rows: the merged ones have no per-contract IV.
    chosen = results if is_all else [match]
    legs = gamma_legs([(r["rows"], r["spot"], years_to_expiry(r["expiration"], now)) for r in chosen],
                      spot, risk_free_rate, terms["futures"])
    payload = {
        "asOf": now.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "underlying": symbol,
        "optionRoot": root,
        "expiration": expiration,
        "expirationsIncluded": included,
        "spot": spot,
        "quoteSpot": quote_spot,
        # The last session's close, for the change on the day.
        "prevClose": quote.get("prevclose"),
        "gammaFlip": find_gamma_flip(rows, spot),
        "zeroGamma": find_zero_gamma(legs, spot, terms["multiplier"]),
        "callWall": call_wall,
        "putWall": put_wall,
        # The straddle and IV at the money, and the daily and weekly moves (core/moves.py).
        "moves": expected_moves({r["expiration"]: r["atm"] for r in results},
                                None if is_all else expiration, now),
        "totalGexComputed": sum(r["gexComputed"] for r in rows),
        "totalGexComputedAbs": sum(r["gexComputedAbs"] for r in rows),
        "totalGexVendor": _sum_or_none([r["gexVendor"] for r in rows]),
        "totalGexVendorAbs": _sum_or_none([r["gexVendorAbs"] for r in rows]),
        "totalGexVolume": sum(r["callGexVolume"] - r["putGexVolume"] for r in rows),
        "totalGexVolumeAbs": sum(r["callGexVolume"] + r["putGexVolume"] for r in rows),
        # DEX, vanna and charm by side, net and total (core/gex.py), all strikes.
        "exposures": {x: {"call": sum(r[f"call{x.capitalize()}"] for r in rows),
                          "put": sum(r[f"put{x.capitalize()}"] for r in rows),
                          "net": sum(r[x] for r in rows),
                          "abs": sum(r[f"{x}Abs"] for r in rows)}
                      for x in ("dex", "vanna", "charm")},
        # The same weighted by the session's volume instead of open interest.
        "exposuresVolume": {x: _volume_exposure(rows, x) for x in ("dex", "vanna", "charm")},
        # The busiest strikes of each side, most traded first, whole chain.
        "topVolume": {side: _top_volume(rows, side) for side in ("call", "put")},
        "strikes": [_omit(_drop(r, VOLUME_EXPOSURE_FIELDS), VENDOR_STRIKE_FIELDS)
                    for r in nearest_strikes(rows, spot, STORED_STRIKE_WINDOW)],
        "strikesAvailable": len(rows),
        "strikeWindow": STORED_STRIKE_WINDOW,
        "vendorGreeksIncluded": INCLUDE_VENDOR_GREEKS,
        "byExpiration": [{
            "expiration": e["expiration"],
            "points": [_omit(p, VENDOR_POINT_FIELDS)
                       for p in nearest_strikes(e["points"], spot, STORED_STRIKE_WINDOW)],
        } for e in by_expiration],
    }
    return payload


def _top_volume(rows: list[dict], side: str, count: int = 5) -> list[dict]:
    """The `count` strikes with the most of one side's contracts traded this
    session; only strikes that traded."""
    traded = [r for r in rows if r[f"{side}Volume"] > 0]
    return [{"strike": r["strike"], "volume": r[f"{side}Volume"]}
            for r in sorted(traded, key=lambda r: (-r[f"{side}Volume"], r["strike"]))[:count]]


def _volume_exposure(rows: list[dict], x: str) -> dict:
    """One of `exposures` weighted by volume, signed as compute_gex signs it:
    a put's delta is already negative, so DEX adds the sides; vanna and
    charm are calls minus puts, as GEX."""
    calls = [r[f"call{x.capitalize()}Volume"] for r in rows]
    puts = [r[f"put{x.capitalize()}Volume"] for r in rows]
    call, put = sum(calls), sum(puts)
    return {"call": call, "put": put, "net": call + put if x == "dex" else call - put,
            "abs": sum(map(abs, calls)) + sum(map(abs, puts))}


def without_volume(snapshot: dict) -> dict:
    """The snapshot as the GEX tab gets it: no volume or flow GEX by strike,
    which belong to the Flow tab (volume_view). The totals stay, for the
    tiles."""
    out = dict(snapshot)
    if "strikes" in out:
        out["strikes"] = [_drop(r, VOLUME_STRIKE_FIELDS) for r in out["strikes"]]
    if "byExpiration" in out:
        out["byExpiration"] = [{**e, "points": [_drop(p, VOLUME_POINT_FIELDS) for p in e.get("points", [])]}
                               for e in out["byExpiration"]]
    return out


def volume_view(snapshot: dict) -> dict:
    """The snapshot as the Flow tab gets it: volume and flow GEX by strike and
    by expiration, with spot and the levels its charts mark."""
    out = {k: snapshot.get(k) for k in (
        "asOf", "underlying", "optionRoot", "expiration", "expirationsIncluded", "spot",
        "gammaFlip", "callWall", "putWall", "strikesAvailable", *VOLUME_TOTAL_FIELDS)}
    out["strikes"] = [_keep(r, VOLUME_STRIKE_FIELDS) for r in snapshot.get("strikes", [])]
    out["byExpiration"] = [{"expiration": e["expiration"],
                            "points": [_keep(p, VOLUME_POINT_FIELDS) for p in e.get("points", [])]}
                           for e in snapshot.get("byExpiration", [])]
    return out


def _drop(row: dict, fields) -> dict:
    return {k: v for k, v in row.items() if k not in fields}


def _keep(row: dict, fields) -> dict:
    return {"strike": row["strike"], **{k: row.get(k) for k in fields}}
