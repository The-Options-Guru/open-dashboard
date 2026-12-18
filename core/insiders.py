"""Insider trades summed the way the Insiders tab (modules/insiders/) shows
them, for that tab and for what the AI tab sends (core/ai/insiders.py)."""

# The trades that are the insiders' own choice: buying (P) and selling (S)
# the stock itself on the open market. Grants, exercises, tax withholding
# and gifts are the rest.
MARKET = ("P", "S")
# A price filed at more than this many times the stock's price now, or under
# 1/this of it, is taken for a mistake in the filing: a filer now and then
# types the order's total (shares x an exercise price) or a typo in the
# per-share box. Such a trade is still listed, marked, but adds no value.
# Against today's price, not the day's: a stock seldom moves 5 times in the
# few months the Insiders tab shows, though a reverse split can.
MISFILED_TIMES = 5


def is_market(t: dict) -> bool:
    return t["code"] in MARKET and not t["derivative"]


def misfiled(price: float | None, now: float | None) -> bool:
    """Whether a filed price looks like a mistake against the stock's
    price now; False when either is unknown."""
    if not price or not now or price <= 0 or now <= 0:
        return False
    return not now / MISFILED_TIMES <= price <= now * MISFILED_TIMES


def checked(trades: list[dict], now: float | None) -> list[dict]:
    """The trades, each open-market one marked `misfiled` when its price
    looks misfiled against `now`, the stock's price (None: not checked)."""
    return [t | {"misfiled": is_market(t) and misfiled(t["price"], now)} for t in trades]


def value(t: dict) -> float:
    """Shares x price; 0 for a trade with no price (only a footnote) or one
    whose price looks misfiled."""
    return t["shares"] * t["price"] if t["price"] and not t.get("misfiled") else 0.0


def totals(trades: list[dict]) -> dict:
    """Open-market buying and selling: {buy, sell}, each {value, shares,
    insiders, planned, misfiled}. `planned` is the value done under a
    10b5-1 plan. A trade with no price, or one whose price looks misfiled
    (counted in `misfiled`), adds its shares but no value."""
    out = {}
    for side, code in (("buy", "P"), ("sell", "S")):
        rows = [t for t in trades if t["code"] == code and is_market(t)]
        out[side] = {"value": sum(map(value, rows)),
                     "shares": sum(t["shares"] for t in rows),
                     "insiders": len({t["insider"] for t in rows}),
                     "planned": sum(value(t) for t in rows if t["planned"]),
                     "misfiled": sum(1 for t in rows if t.get("misfiled"))}
    return out


def filing_rows(trades: list[dict]) -> list[dict]:
    """One filing's open-market trades as at most two rows, its buying and
    its selling: an insider selling in many lots at several prices files
    them as one Form 4. Shares and value summed, `price` the average of the
    lots with a price, `owned_after` the last lot's."""
    out = []
    for code in MARKET:
        rows = [t for t in trades if t["code"] == code and is_market(t)]
        if not rows:
            continue
        total = sum(map(value, rows))
        priced = sum(t["shares"] for t in rows if t["price"])
        first = rows[0]
        out.append({k: first.get(k) for k in ("filed", "insider", "role", "code", "url", "symbol", "company")} | {
            "date": max(t["date"] for t in rows),
            "shares": sum(t["shares"] for t in rows),
            "value": total,
            "price": total / priced if priced else None,
            "owned_after": rows[-1]["owned_after"],
            "planned": any(t["planned"] for t in rows),
            "amendment": first["amendment"],
            "direct": all(t["direct"] for t in rows),
        })
    return out
