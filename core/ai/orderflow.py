"""The order-flow part: a symbol's own prints (a stock's shares, a future's
contracts), as the Flow tab's order-flow cards show them: how much was
bought and sold, the delta between them through the session, where it
traded by price, and the large orders with what price did after each.

The data comes from the tab's own reads (modules/flow/api.py): the
per-minute rows by price level (server/tape.py read_stock_minutes, each
level [price, ask, near_ask, mid, near_bid, bid, none]) and the large
orders (server/prints.py Prints.read). Bought is at or near the ask, sold
at or near the bid, as everywhere on the tab.
"""

import math

from core.sessions import is_future

from .common import STANDARD, Detail, _count, _et, _num

RECENT_MINUTES = 30
BLOCK_MINUTES = 60            # Standard detail's blocks; Full uses its flow_blocks
PRICE_BUCKETS = 40            # the day's range cut into about this many price rows
NICE_STEPS = (0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50, 100)
# What each source's share tape is, measured (docs/feed-measurements.md):
# said once, so the model doesn't take a partial tape for a quiet one.
STOCK_SOURCE_NOTES = {
    "ibkr": "IBKR's tick-by-tick tape: every trade on every venue, off-exchange included",
    "tradier": "Tradier's tape: about nine in ten of the shares and half the trades (it misses some)",
    "tastytrade": "tastytrade's tape: Nasdaq-family trades only (about a sixth of the volume)",
}


def _split(row) -> tuple[float, float, float]:
    """(bought, sold, other) of one price level's row."""
    return row[1] + row[2], row[4] + row[5], row[3] + row[6]


def _signed(n) -> str:
    return ("+" if n > 0 else "") + _count(n)


def _pct(part, whole) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "n/a"


def _price(p) -> str:
    return _num(p, 2)


def _step(lo: float, hi: float) -> float:
    """A round price step that cuts lo..hi into about PRICE_BUCKETS rows."""
    raw = (hi - lo) / PRICE_BUCKETS
    return next((s for s in NICE_STEPS if s >= raw), NICE_STEPS[-1])


def _totals(minutes) -> tuple[float, float, float]:
    b = s = o = 0
    for m in minutes:
        for row in m["levels"]:
            x, y, z = _split(row)
            b, s, o = b + x, s + y, o + z
    return b, s, o


def _last_price(minutes):
    for m in reversed(minutes):
        if m.get("last") is not None:
            return m["last"]
        if m["levels"]:
            return m["levels"][-1][0]
    return None


def _first_price(minutes):
    for m in minutes:
        if m.get("last") is not None:
            return m["last"]
        if m["levels"]:
            return m["levels"][0][0]
    return None


def _order_line(o: dict, unit: str) -> str:
    when = _et(o["tsMs"], seconds=True)
    span = (f"{_price(o['lo'])}-{_price(o['hi'])}, " if o["hi"] != o["lo"] else "")
    shape = f"{span}{_count(o['prints'])} print{'s' if o['prints'] != 1 else ''}"
    if o.get("auction"):
        return f"- {when} {_count(o['size'])} {unit} at {_price(o['vwap'])}: an auction cross, no side ({shape})"
    if o.get("off"):
        what = {
            "package": "one part of a contingent deal (sale condition) done with a trade in something else "
                       "(options, another stock, an ETF basket, a future or a swap; the report doesn't say "
                       "which), at the deal's price, no side",
            "avg": "an average-price booking of earlier fills (sale condition), no side",
            "priced": "priced off a benchmark or an earlier time (sale condition), no side",
            "late": "reported out of sequence (sale condition), no side",
        }.get(o.get("tag"), "off-exchange, reported away from the quote, no side")
        leg = o.get("leg")
        if leg:
            what = "the stock side of an options trade done as one deal (its delta hedge), no side"
            what += (f"; matched to {leg['size']:,} {leg['contract']} options at {leg['price']:.2f}"
                     f"{' at the ask' if leg['side'] > 0 else ' at the bid' if leg['side'] < 0 else ''} "
                     f"in the same seconds ({leg['ratio']:.2f} shares per contract share)")
        return f"- {when} {_count(o['size'])} {unit} at {_price(o['vwap'])}: {what} ({shape})"
    side = {1: "bought", -1: "sold"}.get(o["side"], "at mid or unknown side")
    if o.get("tag") == "block":
        side = f"a single negotiated block, {side}"
    outcome = {
        "moved": "price then moved its way",
        "held": "price held, without moving its way",
        "trapped": "price then went against it (those traders were losing a minute later)",
        "pending": "its minute isn't over yet",
    }.get(o.get("outcome") or "", "")
    return (f"- {when} {side} {_count(o['size'])} {unit} at {_price(o['vwap'])} ({shape})"
            + (f": {outcome}" if outcome else ""))


def context_from_order_flow(symbol: str, day: str | None, source: str | None, minutes: list[dict],
                            orders: dict | None = None, prior: dict | None = None,
                            detail: Detail = STANDARD, today: bool = True) -> str:
    """The order-flow part's text. `minutes` from read_stock_minutes,
    `orders` Prints.read's answer, `prior` read_stock_prior's; `today`
    False when `day` is the latest earlier session because today has
    no prints yet."""
    unit = "contracts" if is_future(symbol) else "shares"
    if not source:
        return (f"Order flow: no prints of {symbol} itself have been recorded. An index doesn't trade; a "
                f"future (/ES) or a stock (SPY) the recorder records has its own prints.")
    minutes = [m for m in minutes if m.get("levels")]
    if not minutes:
        return f"Order flow: no prints of {symbol} were recorded on {day} ({source})."

    lines = []
    note = "" if is_future(symbol) else f" {STOCK_SOURCE_NOTES.get(source, source + ' tape')}."
    when = f"session {day}" if today else f"session {day}, the latest with prints (none yet today)"
    lines.append(f"Order flow: {symbol}'s own {unit}, from {source}, {when}.{note}")
    first, last = minutes[0]["minuteMs"], minutes[-1]["minuteMs"]
    lines.append(f"Recorded {_et(first)} to {_et(last + 60_000)} ET, {len(minutes)} minute{'s' if len(minutes) != 1 else ''} with prints. "
                 "Bought: at or near the ask; sold: at or near the bid; delta: bought minus sold.")

    b, s, o = _totals(minutes)
    vol = b + s + o
    prices = [row[0] for m in minutes for row in m["levels"]]
    lo, hi = min(prices), max(prices)
    lines.append(f"Session: {_count(vol)} {unit} traded; bought {_count(b)} ({_pct(b, vol)}), sold {_count(s)} "
                 f"({_pct(s, vol)}), at mid or unknown {_count(o)}. Delta {_signed(b - s)}.")
    lines.append(f"Price: first {_price(_first_price(minutes))}, low {_price(lo)}, high {_price(hi)}, "
                 f"last {_price(_last_price(minutes))}.")
    if prior and prior.get("date") and prior.get("volume") is not None:
        lines.append(f"Session before ({prior['date']}): {_count(prior['volume'])} {unit} traded in all "
                     "(the whole session, so not like for like with a session still going).")

    # Running delta: where it peaked and bottomed.
    run, top, bottom = 0, (0, first), (0, first)
    for m in minutes:
        x, y, _ = _totals([m])
        run += x - y
        if run > top[0]:
            top = (run, m["minuteMs"])
        if run < bottom[0]:
            bottom = (run, m["minuteMs"])
    lines.append(f"Running delta: highest {_signed(top[0])} at {_et(top[1])}, lowest {_signed(bottom[0])} at "
                 f"{_et(bottom[1])}, ending {_signed(run)}.")

    since = last + 60_000 - RECENT_MINUTES * 60_000
    recent = [m for m in minutes if m["minuteMs"] >= since]
    if recent:
        rb, rs, ro = _totals(recent)
        lines.append(f"Last {RECENT_MINUTES} minutes recorded ({_et(max(since, first))}-{_et(last + 60_000)}): "
                     f"{_count(rb + rs + ro)} {unit}, bought {_count(rb)}, sold {_count(rs)}, delta "
                     f"{_signed(rb - rs)}; price {_price(_first_price(recent))} to {_price(_last_price(recent))}.")

    block_ms = (detail.flow_blocks or BLOCK_MINUTES) * 60_000
    blocks: dict[int, list] = {}
    for m in minutes:
        blocks.setdefault(m["minuteMs"] // block_ms, []).append(m)
    lines.append(f"By {block_ms // 60_000}-minute block (start ET: {unit}, delta, price at its end):")
    for k in sorted(blocks):
        bb, bs, bo = _totals(blocks[k])
        lines.append(f"- {_et(k * block_ms)}: {_count(bb + bs + bo)}, delta {_signed(bb - bs)}, "
                     f"{_price(_last_price(blocks[k]))}")

    step = _step(lo, hi)
    by_price: dict[float, list] = {}
    for m in minutes:
        for row in m["levels"]:
            key = math.floor(round(row[0] / step, 6)) * step
            acc = by_price.setdefault(round(key, 6), [0, 0, 0])
            for i, v in enumerate(_split(row)):
                acc[i] += v
    busiest = sorted(by_price.items(), key=lambda kv: -sum(kv[1]))[:detail.flow_strikes]
    lines.append(f"Volume by price ({_price(step)} rows), the {len(busiest)} busiest: "
                 f"{unit} traded, bought, sold, delta.")
    for p, (x, y, z) in sorted(busiest, reverse=True):
        label = _price(p) if step <= 0.01 else f"{_price(p)}-{_price(p + step)}"
        lines.append(f"- {label}: {_count(x + y + z)}, bought {_count(x)}, sold {_count(y)}, delta {_signed(x - y)}")

    if orders is None or not orders.get("available"):
        why = (orders or {}).get("reason") or "not read"
        lines.append(f"Large orders: not available on this computer ({why}).")
    else:
        listed = sorted(orders.get("orders") or [], key=lambda o: -o["size"])[:detail.flow_orders]
        lines.append(f"Large orders (every print on one side in one millisecond), at least "
                     f"{_count(orders.get('min') or 0)} {unit}: {len(orders.get('orders') or [])} this session; "
                     f"the {len(listed)} largest, with what price did over the minute after:")
        lines += [_order_line(o, unit) for o in sorted(listed, key=lambda o: o["tsMs"])] or ["- none"]
    return "\n".join(lines)
