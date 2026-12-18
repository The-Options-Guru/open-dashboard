"""Expected moves: the at-the-money straddle and IV of an expiration, and the
move they price in until it expires.

Two measures, shown side by side:

    IV move        spot x ATM IV x sqrt(years to expiry): one standard
                   deviation, about 68% of outcomes, by the model
    straddle move  the ATM straddle's price: the break-evens of buying it,
                   what the market charges for the move

The daily move is the nearest expiration still trading (today's 0DTE, or the
next one after the close); the weekly, this week's Friday expiration (the
Thursday when Friday is a holiday), next week's once it has expired. The
next weekly, the one after it: on the week's last day it's the week ahead's,
fixed at that day's close (server/open_moves.py).
"""

import math
from datetime import date, datetime, timedelta

from .gex import ET, mid_price, years_to_expiry


def atm_terms(expiration: str, contracts: list[dict], rows: list[dict], spot: float,
              now: datetime) -> dict | None:
    """The expiration's straddle at the strike nearest spot that has a mid on
    both sides, with its IV (the mean of the two sides' solved IVs, from
    compute_gex's `rows`) and the moves. None when no strike has both mids
    or the expiration has passed."""
    t = years_to_expiry(expiration, now)
    if t <= 0:
        return None
    mids: dict[float, dict] = {}
    for c in contracts:
        mid = mid_price(c["bid"], c["ask"], c["last"])
        if mid is not None:
            mids.setdefault(c["strike"], {})[c["right"]] = mid
    paired = [k for k, m in mids.items() if "call" in m and "put" in m]
    if not paired:
        return None
    strike = min(paired, key=lambda k: (abs(k - spot), k))
    call, put = mids[strike]["call"], mids[strike]["put"]
    row = next((r for r in rows if r["strike"] == strike), None)
    ivs = [v for v in ((row or {}).get("callIvComputed"), (row or {}).get("putIvComputed")) if v]
    iv = sum(ivs) / len(ivs) if ivs else None
    return {
        "expiration": expiration,
        "strike": strike,
        "call": call,
        "put": put,
        "straddle": call + put,
        "iv": iv,
        "ivMove": spot * iv * math.sqrt(t) if iv else None,
        "spot": spot,
    }


def weekly_expiration(expirations: list[str], now: datetime) -> str | None:
    """This week's Friday expiration, or the latest before it that week (a
    Friday holiday); next week's when this week's are gone. `expirations`:
    those still trading."""
    live = sorted(expirations)
    today = now.astimezone(ET).date()
    friday = today + timedelta(days=(4 - today.weekday()) % 7)
    for _ in range(2):
        week = [e for e in live if friday - timedelta(days=4) <= date.fromisoformat(e) <= friday]
        if week:
            return week[-1]
        friday += timedelta(days=7)
    return None


def next_weekly_expiration(expirations: list[str], now: datetime) -> str | None:
    """The weekly after this week's (weekly_expiration): next week's Friday,
    or the latest before it that week."""
    this = weekly_expiration(expirations, now)
    if this is None:
        return None
    after = date.fromisoformat(this) + timedelta(days=1)
    later = datetime.combine(after, now.astimezone(ET).timetz())
    return weekly_expiration([e for e in expirations if e > this], later)


def expected_moves(terms: dict[str, dict], selected: str | None, now: datetime) -> dict:
    """{atm, daily, weekly, nextWeekly}, each an atm_terms() or None: `atm` for the
    selected expiration (the nearest when it's None, as for All
    expirations). `terms` are by expiration, for those fetched."""
    live = sorted(e for e, v in terms.items() if v is not None)
    daily = live[0] if live else None
    weekly = weekly_expiration(live, now)
    next_weekly = next_weekly_expiration(live, now)
    return {
        "atm": terms.get(selected) if selected else (terms[daily] if daily else None),
        "daily": terms[daily] if daily else None,
        "weekly": terms[weekly] if weekly else None,
        "nextWeekly": terms[next_weekly] if next_weekly else None,
    }
