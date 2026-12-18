"""Key levels: the gamma flip and the call/put walls."""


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
