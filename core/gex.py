"""Per-strike gamma exposure for one expiration, and merging across expirations.

GEX follows the common retail convention: calls contribute positive dealer
gamma, puts negative, each scaled by open interest and a 1% move in the
underlying (spot^2 * 0.01 * 100 shares/contract, or the option's own
multiplier: 50 for an E-mini S&P). A simplification shared by most public GEX
trackers (real dealer positioning isn't public), not a precise measure of
actual dealer books.

Beside it, in dollars of the underlying's delta (delta x open interest x
multiplier x spot):

    DEX     the open interest's delta, each option's own sign (puts negative)
    vanna   how much that delta moves for one point of IV, signed like GEX
            (call side minus put side)
    charm   how much it moves in a day as time passes, signed like GEX

All the greeks are worked out here from the IV solved off each contract's
mid, never the vendor's: most send no vanna or charm, some no greeks at all.

Options on a future are priced off the future (Black-76). That is
Black-Scholes run at spot F*e^(-rT), with the gamma it gives scaled by
e^(-2rT) to be per point of the future, which is what GEX needs.

Contracts are the vendor-neutral dicts described in connectors/base.py (OptionChains.chain).
"""

import math
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from .blackscholes import (bs_charm, bs_delta, bs_gamma, bs_theta, bs_vanna, bs_vega, implied_volatility,
                           norm_pdf, _d1)

ET = ZoneInfo("America/New_York")
SECONDS_PER_YEAR = 365 * 24 * 60 * 60


def years_to_expiry(expiration: str, now: datetime) -> float:
    """Years until 4:00pm ET on the expiration date, to the second. Never
    day-rounded: on 0DTE the hours are the whole story. Subtracted in UTC:
    two Eastern times subtract on the wall clock, an hour off across a clock
    change."""
    expiry = datetime.combine(datetime.fromisoformat(expiration).date(), time(16), ET)
    seconds = (expiry.astimezone(timezone.utc) - now.astimezone(timezone.utc)).total_seconds()
    return seconds / SECONDS_PER_YEAR if seconds > 0 else 0.0


def mid_price(bid, ask, last):
    if bid and ask and bid > 0 and ask > 0 and ask >= bid:
        return (bid + ask) / 2
    if last and last > 0:
        return last
    return None


def estimate_effective_spot(contracts: list[dict], fallback_spot: float) -> float:
    """Spot from put-call parity (F ~= K + callMid - putMid), not the quote.

    The cash index quote can sit frozen at yesterday's close pre-market and at
    the open while the chain already trades against the real level; a stale
    spot would skew every IV solve. Parity reads the spot the options market is
    actually pricing off.
    """
    by_strike: dict[float, dict] = {}
    for c in contracts:
        mid = mid_price(c["bid"], c["ask"], c["last"])
        if mid is None:
            continue
        by_strike.setdefault(c["strike"], {})[c["right"]] = mid

    forwards = [k + (p["call"] - p["put"]) for k, p in by_strike.items()
                if "call" in p and "put" in p]
    if not forwards:
        return fallback_spot

    # Drop wildly-off strikes (wide/stale quotes far from the money) before
    # taking the median, which further guards against a few outliers.
    near = [f for f in forwards if abs(f - fallback_spot) < fallback_spot * 0.05]
    pool = sorted(near or forwards)
    return pool[len(pool) // 2]


def computed_ivs(contracts: list[dict], quote_spot: float | None, expiration: str,
                 risk_free_rate: float, now: datetime, futures: bool = False) -> dict:
    """{(strike, right): IV solved from the mid} for one root's contracts, as
    compute_gex solves it: off the parity forward, Black-76 for options on a
    future. For a tab to show where the vendor sends no IV of its own. A
    contract the model can't price, or with no mid, is left out."""
    if not contracts:
        return {}
    fallback = quote_spot or sorted(c["strike"] for c in contracts)[len(contracts) // 2]
    forward = estimate_effective_spot(contracts, fallback)
    t = years_to_expiry(expiration, now)
    spot = forward * math.exp(-risk_free_rate * t) if futures else forward
    out = {}
    for c in contracts:
        mid = mid_price(c["bid"], c["ask"], c["last"])
        if mid is None or t <= 0:
            continue
        iv = implied_volatility(mid, spot, c["strike"], t, risk_free_rate, c["right"])
        if iv is not None:
            out[(c["strike"], c["right"])] = iv
    return out


def _empty_row(strike: float) -> dict:
    return {
        "strike": strike,
        "callOi": 0, "putOi": 0, "callVolume": 0, "putVolume": 0,
        "callIvComputed": None, "putIvComputed": None,
        "callGammaComputed": None, "putGammaComputed": None,
        "callIvVendor": None, "putIvVendor": None,
        "callGammaVendor": None, "putGammaVendor": None,
        "gexComputed": 0.0, "gexVendor": None,
        "gexComputedAbs": 0.0, "gexVendorAbs": None,
        "callGexComputed": 0.0, "putGexComputed": 0.0,
        "callGexVolume": 0.0, "putGexVolume": 0.0,
        "callDelta": None, "putDelta": None,
        **{f"{side}{x}{by}": 0.0 for side in ("call", "put") for x in ("Dex", "Vanna", "Charm")
           for by in ("", "Volume")},
        **{f"{x}{y}": 0.0 for x in ("dex", "vanna", "charm") for y in ("", "Abs")},
    }


def _other_greeks(model_spot: float, strike: float, t: float, r: float, iv: float, side: str,
                  futures: bool) -> tuple[float, float, float]:
    """(delta, vanna, charm per year) per point of the underlying. For a
    future (Black-76) its delta is e^(-rT) N(d1), so all three take that
    discount, and charm a term for the discount shrinking as time passes."""
    delta = bs_delta(model_spot, strike, t, r, iv, side)
    vanna = bs_vanna(model_spot, strike, t, r, iv)
    if not futures:
        return delta, vanna, bs_charm(model_spot, strike, t, r, iv)
    disc = math.exp(-r * t)
    d1 = _d1(model_spot, strike, t, r, iv)
    d2 = d1 - iv * math.sqrt(t)
    charm = disc * (r * delta + norm_pdf(d1) * d2 / (2 * t))
    return disc * delta, disc * vanna, charm


def contract_greeks(forward: float, strike: float, t: float, r: float, iv: float | None, right: str,
                    futures: bool = False) -> dict:
    """One contract's greeks at `iv`, as a broker shows them: delta, gamma
    per point of the underlying, theta per calendar day and vega per point
    of IV, in the option's price. `forward` is what the chain prices off
    (estimate_effective_spot); for options on a future, the future, and
    Black-76 through Black-Scholes as compute_gex does. All None without an
    IV or once it has expired."""
    if iv is None or iv <= 0 or t <= 0 or forward <= 0 or strike <= 0:
        return {"delta": None, "gamma": None, "theta": None, "vega": None}
    model_spot = forward * math.exp(-r * t) if futures else forward
    delta = bs_delta(model_spot, strike, t, r, iv, right)
    gamma = bs_gamma(model_spot, strike, t, r, iv)
    theta = bs_theta(model_spot, strike, t, r, iv, right)
    if futures:
        # Black-76 holds the future still as time passes, where Black-Scholes
        # holds F*e^(-rT) still: theta gains r*S*N(d1) for a call, loses
        # r*S*N(-d1) for a put, which is r*S times Black-Scholes's delta.
        theta += r * model_spot * delta
        disc = math.exp(-r * t)
        delta, gamma = delta * disc, gamma * disc * disc
    return {"delta": delta, "gamma": gamma, "theta": theta / 365,
            "vega": bs_vega(model_spot, strike, t, r, iv) / 100}


def delta_strikes(rows: list[dict], target: float = 0.16) -> dict:
    """{call, put}: the strike whose call delta is nearest `target`, and whose
    put delta is nearest -`target`, from rows of {strike, call, put} with each
    side's "delta"; None for a side with no deltas. At 0.16, about one
    standard deviation out (N(-1)), each side at its own IV, so skew shows."""
    out = {}
    for side, aim in (("call", target), ("put", -target)):
        have = [(abs(r[side]["delta"] - aim), r["strike"]) for r in rows
                if r.get(side) and r[side].get("delta") is not None]
        out[side] = min(have)[1] if have else None
    return out


def compute_gex(contracts: list[dict], spot: float, expiration: str,
                risk_free_rate: float, now: datetime, multiplier: float = 100.0,
                futures: bool = False) -> list[dict]:
    """Per-strike GEX rows for one expiration, ascending by strike.

    Two gamma sources per contract: "computed" (solved live from the bid/ask
    mid) and "vendor" (the data vendor's own greeks, when it sends them).

    Flow GEX (callGexVolume/putGexVolume) is the same gamma weighted by session
    volume instead of open interest, because OI settles once overnight. It
    measures where activity concentrated, not position: volume is turnover.
    DEX, vanna and charm have the same per side (callDexVolume and so on).

    `spot` is the forward the chain prices off (estimate_effective_spot);
    for options on a future (`futures`), the future.
    """
    t = years_to_expiry(expiration, now)
    by_strike: dict[float, dict] = {}
    # Black-76 through Black-Scholes (module docstring).
    model_spot = spot * math.exp(-risk_free_rate * t) if futures else spot
    gamma_scale = math.exp(-2 * risk_free_rate * t) if futures else 1.0
    others = {}   # (strike, side) -> (delta, vanna, charm)

    for c in contracts:
        row = by_strike.setdefault(c["strike"], _empty_row(c["strike"]))
        side = "call" if c["right"] == "call" else "put"
        mid = mid_price(c["bid"], c["ask"], c["last"])
        oi = c.get("open_interest") or 0
        volume = c.get("volume") or 0

        iv = gamma = None
        # A contract nobody holds and nobody traded contributes exactly zero, so
        # skip its solve. Volume is part of the test so live 0DTE contracts
        # (traded today, no settled OI yet) are still solved.
        if mid is not None and t > 0 and (oi > 0 or volume > 0):
            iv = implied_volatility(mid, model_spot, c["strike"], t, risk_free_rate, side)
            if iv is not None:
                gamma = bs_gamma(model_spot, c["strike"], t, risk_free_rate, iv) * gamma_scale
                others[(c["strike"], side)] = _other_greeks(model_spot, c["strike"], t, risk_free_rate,
                                                            iv, side, futures)

        row[f"{side}Oi"] = oi
        row[f"{side}Volume"] = volume
        row[f"{side}IvComputed"] = iv
        row[f"{side}GammaComputed"] = gamma
        row[f"{side}IvVendor"] = c.get("vendor_iv")
        row[f"{side}GammaVendor"] = c.get("vendor_gamma")

    dollar = multiplier * spot * spot * 0.01
    per_delta = multiplier * spot   # a delta of 1 on one contract, in dollars
    rows = sorted(by_strike.values(), key=lambda r: r["strike"])
    for r in rows:
        cg, pg = r["callGammaComputed"], r["putGammaComputed"]
        call_gex = cg * r["callOi"] * dollar if cg is not None else 0.0
        put_gex = pg * r["putOi"] * dollar if pg is not None else 0.0
        r["gexComputed"] = call_gex - put_gex
        r["gexComputedAbs"] = call_gex + put_gex
        r["callGexComputed"] = call_gex
        r["putGexComputed"] = put_gex
        r["callGexVolume"] = cg * r["callVolume"] * dollar if cg is not None else 0.0
        r["putGexVolume"] = pg * r["putVolume"] * dollar if pg is not None else 0.0

        for side in ("call", "put"):
            g = others.get((r["strike"], side))
            if g is None:
                continue
            delta, vanna, charm = g
            r[f"{side}Delta"] = delta
            for by, held in (("", r[f"{side}Oi"]), ("Volume", r[f"{side}Volume"])):
                r[f"{side}Dex{by}"] = delta * held * per_delta
                r[f"{side}Vanna{by}"] = vanna * 0.01 * held * per_delta   # per point of IV
                r[f"{side}Charm{by}"] = charm / 365 * held * per_delta    # per day
        r["dex"] = r["callDex"] + r["putDex"]                  # puts' delta is already negative
        r["dexAbs"] = abs(r["callDex"]) + abs(r["putDex"])
        for x in ("Vanna", "Charm"):
            c_, p_ = r[f"call{x}"], r[f"put{x}"]
            r[x.lower()] = c_ - p_                              # signed like GEX
            r[f"{x.lower()}Abs"] = abs(c_) + abs(p_)

        cv, pv = r["callGammaVendor"], r["putGammaVendor"]
        if cv is not None and pv is not None:
            call_v = cv * r["callOi"] * dollar
            put_v = pv * r["putOi"] * dollar
            r["gexVendor"] = call_v - put_v
            r["gexVendorAbs"] = call_v + put_v
    return rows


_ADDITIVE = ("callOi", "putOi", "callVolume", "putVolume", "gexComputed", "gexComputedAbs",
             "callGexComputed", "putGexComputed", "callGexVolume", "putGexVolume",
             "callDex", "putDex", "dex", "dexAbs", "callVanna", "putVanna", "vanna", "vannaAbs",
             "callCharm", "putCharm", "charm", "charmAbs",
             "callDexVolume", "putDexVolume", "callVannaVolume", "putVannaVolume",
             "callCharmVolume", "putCharmVolume")


def merge_across_expirations(rows_by_expiration: list[list[dict]]) -> list[dict]:
    """Combine expirations for "All expirations" mode. Dollar GEX and OI add
    across expirations at a strike; per-contract gamma/IV don't (different T),
    so those stay None."""
    by_strike: dict[float, dict] = {}
    for rows in rows_by_expiration:
        for r in rows:
            m = by_strike.setdefault(r["strike"], _empty_row(r["strike"]))
            for f in _ADDITIVE:
                m[f] += r[f]
            for f in ("gexVendor", "gexVendorAbs"):
                if r[f] is not None:
                    m[f] = (m[f] or 0) + r[f]
    return sorted(by_strike.values(), key=lambda r: r["strike"])
