"""Black-Scholes price, greeks, and an implied-vol solver.

The IV solver is bisection, not Newton-Raphson: near 0DTE, vega collapses
toward zero away from the money, which makes Newton's step blow up or fail to
converge. Bisection is slower per step but always converges for a valid quote.
"""

import math

MIN_SIGMA = 0.001
MAX_SIGMA = 5.0  # 500% annualized vol, well beyond anything SPX 0DTE prints
PRICE_TOLERANCE = 1e-5
MAX_ITERATIONS = 100

_SQRT2 = math.sqrt(2.0)
_SQRT2PI = math.sqrt(2.0 * math.pi)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT2))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / _SQRT2PI


def _d1(spot: float, strike: float, t: float, r: float, sigma: float) -> float:
    return (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t) / (sigma * math.sqrt(t))


def intrinsic(spot: float, strike: float, right: str) -> float:
    return max(spot - strike, 0.0) if right == "call" else max(strike - spot, 0.0)


def bs_price(spot: float, strike: float, t: float, r: float, sigma: float, right: str) -> float:
    if t <= 0 or sigma <= 0:
        return intrinsic(spot, strike, right)
    d1 = _d1(spot, strike, t, r, sigma)
    d2 = d1 - sigma * math.sqrt(t)
    if right == "call":
        return spot * norm_cdf(d1) - strike * math.exp(-r * t) * norm_cdf(d2)
    return strike * math.exp(-r * t) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def bs_gamma(spot: float, strike: float, t: float, r: float, sigma: float) -> float:
    if t <= 0 or sigma <= 0:
        return 0.0
    return norm_pdf(_d1(spot, strike, t, r, sigma)) / (spot * sigma * math.sqrt(t))


def bs_delta(spot: float, strike: float, t: float, r: float, sigma: float, right: str) -> float:
    """dPrice/dSpot: N(d1) for a call, N(d1) - 1 for a put."""
    if t <= 0 or sigma <= 0:
        return 0.0
    n = norm_cdf(_d1(spot, strike, t, r, sigma))
    return n if right == "call" else n - 1.0


def bs_vanna(spot: float, strike: float, t: float, r: float, sigma: float) -> float:
    """dDelta/dSigma, per 1.00 of volatility; a call's and a put's are equal."""
    if t <= 0 or sigma <= 0:
        return 0.0
    d1 = _d1(spot, strike, t, r, sigma)
    return -norm_pdf(d1) * (d1 - sigma * math.sqrt(t)) / sigma


def bs_charm(spot: float, strike: float, t: float, r: float, sigma: float) -> float:
    """Delta's change as time passes, per year (-dDelta/dt, t the time
    left); with no dividend a call's and a put's are equal."""
    if t <= 0 or sigma <= 0:
        return 0.0
    d1 = _d1(spot, strike, t, r, sigma)
    d2 = d1 - sigma * math.sqrt(t)
    return norm_pdf(d1) * (d2 / (2 * t) - r / (sigma * math.sqrt(t)))


def bs_theta(spot: float, strike: float, t: float, r: float, sigma: float, right: str) -> float:
    """dPrice/dt as time passes, per year (negative: the option loses value)."""
    if t <= 0 or sigma <= 0:
        return 0.0
    d1 = _d1(spot, strike, t, r, sigma)
    d2 = d1 - sigma * math.sqrt(t)
    decay = -spot * norm_pdf(d1) * sigma / (2 * math.sqrt(t))
    carry = r * strike * math.exp(-r * t)
    return decay - carry * norm_cdf(d2) if right == "call" else decay + carry * norm_cdf(-d2)


def bs_vega(spot: float, strike: float, t: float, r: float, sigma: float) -> float:
    """dPrice/dSigma, per 1.00 of volatility; a call's and a put's are equal."""
    if t <= 0 or sigma <= 0:
        return 0.0
    return spot * norm_pdf(_d1(spot, strike, t, r, sigma)) * math.sqrt(t)


def implied_volatility(price: float, spot: float, strike: float, t: float, r: float,
                       right: str) -> float | None:
    """Solve for implied vol by bisection.

    Returns None when the quote can't be explained by the model at all (below
    intrinsic, or above the max-vol price): treat that contract as unpriceable
    for this snapshot rather than guess.
    """
    if t <= 0:
        return None
    if price < intrinsic(spot, strike, right) - 1e-6:
        return None

    lo, hi = MIN_SIGMA, MAX_SIGMA
    if price <= bs_price(spot, strike, t, r, lo, right):
        return lo
    if price >= bs_price(spot, strike, t, r, hi, right):
        return None

    for _ in range(MAX_ITERATIONS):
        mid = (lo + hi) / 2
        p = bs_price(spot, strike, t, r, mid, right)
        if abs(p - price) < PRICE_TOLERANCE:
            return mid
        if p > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2
