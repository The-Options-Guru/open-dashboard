"""The order-book part: the resting bids and offers IBKR's depth of book
shows for a symbol, as the Flow tab's order-book heatmap draws them: the
book now, level by level, how the two sides' size compared over the last
half hour, and the largest sizes that rested in it and whether they are
still there.

The data is server/book.py read()'s answer over BOOK_WINDOW_MS in
BOOK_COLUMNS slices (each slice the book as it last stood in it, None
where nothing was recording), plus the newest snapshot's time.
"""

from core.sessions import is_future

from .common import STANDARD, Detail, _count, _et, _num

BOOK_WINDOW_MS = 30 * 60_000
BOOK_COLUMNS = 30              # one a minute
BOOK_EVERY = 5                 # slices between the lines of the half-hour list
STALE_MS = 2 * 60_000          # a newest snapshot older than this isn't "now"
WALLS = 6                      # largest resting sizes listed (Full: twice as many)


def _side_total(levels) -> float:
    return sum(size for _p, size in levels or ())


def _share(bids, asks) -> str:
    b, a = _side_total(bids), _side_total(asks)
    return f"{100 * b / (b + a):.0f}%" if b + a else "n/a"


def _levels_line(levels) -> str:
    return "; ".join(f"{_num(p)} x {_count(size)}" for p, size in levels) or "none"


def context_from_book(symbol: str, data: dict | None, latest_ms: int | None, now_ms: int,
                      detail: Detail = STANDARD) -> str:
    """The order-book part's text (module docstring)."""
    unit = "contracts" if is_future(symbol) else "shares"
    if not data or not data.get("recorder"):
        return ("Order book: none is recorded on this computer. It comes from IBKR's depth of book, "
                "recorded while an IBKR connection is set up and IB Gateway runs.")
    if latest_ms is None or not data.get("available"):
        return (f"Order book: none recorded for {symbol}. The recorder keeps the books of the futures and "
                "stocks on its list (an index such as SPX has no book): pick /ES or SPY, say.")
    cols = data.get("columns") or []
    shown = [c for c in cols if c]
    if not shown:
        return f"Order book: nothing recorded for {symbol} in the half hour before {_et(latest_ms)} ET."
    now = shown[-1]
    bids, asks = now["bids"], now["asks"]
    age = now_ms - latest_ms
    lines = []
    where = ("CME's book for the front month" if is_future(symbol) else
             "IBKR's book across the exchanges this account has depth for (IEX alone without paid depth "
             "subscriptions), so a small slice of the stock's resting orders")
    lines.append(f"Order book: {symbol}, from IBKR depth of book: {where}. Only the price levels IBKR sends "
                 f"are here ({len(bids)} bid, {len(asks)} ask); hidden, iceberg and off-exchange orders never "
                 "show. Sizes are " + unit + ".")
    stale = f", {age // 60_000} minutes old: the book isn't live now" if age > STALE_MS else ""
    lines.append(f"Newest snapshot {_et(latest_ms, seconds=True)} ET{stale}.")
    if bids and asks:
        lines.append(f"Best bid {_num(bids[0][0])} x {_count(bids[0][1])}, best ask {_num(asks[0][0])} x "
                     f"{_count(asks[0][1])}, spread {_num(asks[0][0] - bids[0][0])}.")
    lines.append(f"Bids, best first: {_levels_line(bids)}.")
    lines.append(f"Asks, best first: {_levels_line(asks)}.")
    lines.append(f"Size resting: bids {_count(_side_total(bids))}, asks {_count(_side_total(asks))} "
                 f"(bid share {_share(bids, asks)}).")

    width = data.get("width") or BOOK_WINDOW_MS / max(len(cols), 1)
    start = data.get("start") or 0
    lines.append("Over the half hour before it, every "
                 f"{round(BOOK_EVERY * width / 60_000)} minutes (ET: bid size, ask size, bid share, best bid/ask):")
    picked = list(range(len(cols) - 1, -1, -BOOK_EVERY))[::-1]
    for i in picked:
        c = cols[i]
        t = int(start + (i + 1) * width)
        if not c:
            lines.append(f"- {_et(t)}: not recording")
            continue
        best = (f"{_num(c['bids'][0][0])}/{_num(c['asks'][0][0])}" if c["bids"] and c["asks"] else "n/a")
        lines.append(f"- {_et(t)}: {_count(_side_total(c['bids']))}, {_count(_side_total(c['asks']))}, "
                     f"{_share(c['bids'], c['asks'])}, {best}")
    gaps = sum(1 for c in cols if not c)
    if gaps:
        lines.append(f"Not recording in {gaps} of the {len(cols)} minutes.")

    # The largest sizes that rested: per side and price, the most seen and
    # in how many of the minutes it stood, and what is there now.
    seen: dict[tuple, list] = {}
    for c in shown:
        for side, levels in (("bid", c["bids"]), ("ask", c["asks"])):
            for p, size in levels:
                acc = seen.setdefault((side, p), [0, 0])
                acc[0] = max(acc[0], size)
                acc[1] += 1
    current = {("bid", p): size for p, size in bids} | {("ask", p): size for p, size in asks}
    n = WALLS * (2 if detail.flow_blocks else 1)
    walls = sorted(seen.items(), key=lambda kv: -kv[1][0])[:n]
    lines.append(f"Largest sizes resting in the half hour (side, price: most seen, minutes present of "
                 f"{len(shown)}, now):")
    for (side, p), (most, count) in walls:
        now_size = current.get((side, p))
        there = (f"{_count(now_size)} now" if now_size is not None else
                 "not among the levels shown now (pulled, filled, or the price moved away from it)")
        lines.append(f"- {side} {_num(p)}: {_count(most)}, {count}, {there}")
    return "\n".join(lines)
