"""Key levels: the gamma flip, zero gamma and the call/put walls."""

import math

_SQRT_2PI = math.sqrt(2 * math.pi)


def gamma_legs(expirations: list[tuple[list[dict], float, float]], spot: float, r: float,
               futures: bool = False) -> list[tuple]:
    """The contracts a gamma profile reprices, from each expiration's
    compute_gex rows: (rows, forward, years to expiry). Only contracts with
    open interest and a solved IV count. Each leg holds what bs_gamma needs,
    worked out once: (forward / spot, ln K, IV x sqrt(t), (r + IV^2/2) t,
    model-spot factor, gamma scale, signed OI). Calls add, puts subtract,
    the convention compute_gex uses."""
    legs = []
    for rows, forward, t in expirations:
        if t <= 0 or forward <= 0:
            continue
        ratio = forward / spot
        # Black-76 through Black-Scholes, as compute_gex does.
        model = math.exp(-r * t) if futures else 1.0
        scale = math.exp(-2 * r * t) if futures else 1.0
        for row in rows:
            for side, sign in (("call", 1), ("put", -1)):
                iv, oi = row.get(f"{side}IvComputed"), row.get(f"{side}Oi") or 0
                if not iv or iv <= 0 or oi <= 0 or row["strike"] <= 0:
                    continue
                legs.append((ratio, math.log(row["strike"]), iv * math.sqrt(t),
                             (r + iv * iv / 2) * t, model, scale, sign * oi))
    return legs


def net_gex_at(legs: list[tuple], price: float, multiplier: float) -> float:
    """Total net dollar GEX if the underlying were at `price`, each contract
    at its own IV (sticky strike), scaled like compute_gex: per 1% move."""
    total = 0.0
    for ratio, ln_k, vol_t, drift, model, scale, weight in legs:
        fwd = price * ratio
        s = fwd * model
        d1 = (math.log(s) - ln_k + drift) / vol_t
        gamma = math.exp(-0.5 * d1 * d1) / (_SQRT_2PI * s * vol_t) * scale
        total += weight * gamma * fwd * fwd
    return total * multiplier * 0.01


def find_zero_gamma(legs: list[tuple], spot: float, multiplier: float,
                    span: float = 0.10, steps: int = 40) -> float | None:
    """Zero gamma: the underlying price, nearest spot, at which total net
    GEX across the whole chain crosses zero, found by repricing every
    contract's gamma over spot +/- `span`, then bisecting the crossing.

    The level most GEX trackers call the gamma flip: above it the dealers
    the convention assumes are long gamma overall, below it short. Unlike
    find_gamma_flip it answers for the chain as a whole, not where one
    strike's calls and puts balance. None if the total keeps one sign
    across the range.
    """
    if not legs or spot <= 0:
        return None
    lo = spot * (1 - span)
    prices = [lo + (2 * span * spot) * i / steps for i in range(steps + 1)]
    values = [net_gex_at(legs, p, multiplier) for p in prices]
    best = None
    for i in range(steps):
        a, b = values[i], values[i + 1]
        if a == 0:
            candidate = prices[i]
        elif (a < 0) == (b < 0):
            continue
        else:
            x0, x1, f0 = prices[i], prices[i + 1], a
            for _ in range(20):   # 0.5% of spot / 2^20: far under a cent
                mid = (x0 + x1) / 2
                fm = net_gex_at(legs, mid, multiplier)
                if (fm < 0) == (f0 < 0):
                    x0, f0 = mid, fm
                else:
                    x1 = mid
            candidate = (x0 + x1) / 2
        if best is None or abs(candidate - spot) < abs(best - spot):
            best = candidate
    return best


def find_gamma_flip(rows: list[dict], spot: float) -> float | None:
    """The strike nearest spot where per-strike net GEX changes sign,
    interpolated between the two strikes.

    Per-strike, not a cumulative sum: a running total on a put-skewed chain
    often never crosses zero at all, and deep-OTM near-zero gamma would fake
    crossings. Picking the crossing nearest spot is enough of a guard on its own.
    """
    best, best_dist = None, float("inf")
    for prev, curr in zip(rows, rows[1:]):
        a, b = prev["gexComputed"], curr["gexComputed"]
        if not ((a <= 0 < b) or (a >= 0 > b)):
            continue
        span = abs(a) + abs(b)
        frac = 0.5 if span == 0 else abs(a) / span
        candidate = prev["strike"] + frac * (curr["strike"] - prev["strike"])
        dist = abs(candidate - spot)
        if dist < best_dist:
            best, best_dist = candidate, dist
    return best


def find_walls(rows: list[dict], spot: float) -> tuple[float | None, float | None]:
    """(call wall, put wall): the largest call-side dollar gamma at or above
    spot, and the largest put-side at or below it.

    The side-of-spot constraint is load-bearing: without it gamma peaking at
    the money puts both walls on the ATM strike, routinely on 0DTE.
    """
    call_wall = put_wall = None
    call_max = put_max = 0.0
    for r in rows:
        if r["strike"] >= spot and r["callGexComputed"] > call_max:
            call_max, call_wall = r["callGexComputed"], r["strike"]
        if r["strike"] <= spot and r["putGexComputed"] > put_max:
            put_max, put_wall = r["putGexComputed"], r["strike"]
    return call_wall, put_wall
