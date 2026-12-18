"""The insider parts: the selected company's SEC Form 4 filings, and the whole market's largest."""


from core.insiders import MISFILED_TIMES, is_market, totals, value
from .common import Detail, STANDARD, _count, _money, _num, _plain


# The other transaction codes, as the Insiders tab names them: (one, several).
_CODES = {"A": ("grant or award", "grants or awards"), "M": ("option exercise", "option exercises"),
          "X": ("option exercise", "option exercises"), "O": ("option exercise", "option exercises"),
          "C": ("conversion", "conversions"), "F": ("tax withholding", "tax withholdings"),
          "G": ("gift", "gifts"), "D": ("return to the company", "returns to the company"),
          "J": ("other", "other"), "W": ("inheritance", "inheritances"),
          "Z": ("trust transfer", "trust transfers"), "L": ("small purchase", "small purchases"),
          "K": ("swap", "swaps"), "E": ("expiration", "expirations"), "H": ("expiration", "expirations"),
          "U": ("tender", "tenders"), "I": ("discretionary trade", "discretionary trades"),
          "P": ("option buy", "option buys"), "S": ("option sale", "option sales"),
          "V": ("voluntary report", "voluntary reports")}


def _several(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _orders(market: list[dict]) -> list[dict]:
    """Open-market trades with the fills of one order put together: a
    filing often lists one day's sale as dozens of lines, one per price.
    Same filing, insider, day, buy or sell, plan and holding: one order."""
    orders: dict[tuple, dict] = {}
    for x in market:
        key = (x["url"], x["insider"], x["code"], x["date"], x["planned"], x["direct"])
        o = orders.setdefault(key, {**x, "shares": 0.0, "fills": 0, "priced": 0.0, "value": 0.0,
                                    "low": None, "high": None, "owned_after": None})
        o["shares"] += x["shares"]
        o["fills"] += 1
        if x.get("misfiled"):   # its price as filed, but no value
            o["misfiled"] = True
            o["low"] = x["price"] if o["low"] is None else min(o["low"], x["price"])
            o["high"] = x["price"] if o["high"] is None else max(o["high"], x["price"])
        elif x["price"]:
            o["priced"] += x["shares"]
            o["value"] += value(x)
            o["low"] = x["price"] if o["low"] is None else min(o["low"], x["price"])
            o["high"] = x["price"] if o["high"] is None else max(o["high"], x["price"])
        if x["owned_after"] is not None:   # what's left after the whole order
            pick = min if x["code"] == "S" else max
            o["owned_after"] = (x["owned_after"] if o["owned_after"] is None
                                else pick(o["owned_after"], x["owned_after"]))
    return list(orders.values())


def _misfiled_price(price: float, now: float | None) -> str:
    return (f" at {_num(price)} a share as filed, against the stock's {_num(now) if now else 'price'} now: "
            "most likely a mistake in the filing (often the order's total typed in as the price), so "
            "no value is given and it is left out of the totals")


def _order_line(o: dict, now: float | None = None) -> str:
    notes = [n for n, on in (("under a 10b5-1 plan", o["planned"]), ("held indirectly", not o["direct"]),
                             ("from an amended filing (4/A)", o["amendment"])) if on]
    if o.get("misfiled"):
        price = _misfiled_price(o["high"], now)
    elif not o["priced"]:
        price = ", price not given"
    elif o["fills"] == 1 or o["low"] == o["high"]:
        price = f" at {_num(o['low'])} ({_money(o['value'])})"
    else:
        price = (f" in {o['fills']} fills at {_num(o['low'])} to {_num(o['high'])}, average "
                 f"{_num(o['value'] / o['priced'])} ({_money(o['value'])})")
    role = _plain(o["role"])
    return (f"filed {o['filed']}, traded {o['date']}: {_plain(o['insider'])}"
            + (f" ({role})" if role else "")
            + f", {'bought' if o['code'] == 'P' else 'sold'} {_count(o['shares'])} shares{price}"
            + ("; " + ", ".join(notes) if notes else "")
            + (f"; owns {_count(o['owned_after'])} after" if o["owned_after"] is not None else ""))


# Said with every list of trades, so a trade without the note isn't taken for
# a plan trade the data forgot to mark.
_PLAN_NOTE = ('A trade under a 10b5-1 plan says "under a 10b5-1 plan"; a trade without those '
              "words reported no plan (its filing's 10b5-1 box unticked, and no footnote or remark "
              "naming one).")
_PLANS_LEFT_OUT = "10b5-1 plan trades are left out of the list below, as the Insiders tab's box asks"


def context_from_insiders(found: dict | None, symbol: str, days: int, plans: bool = True,
                          detail: Detail = STANDARD, now: float | None = None) -> str:
    """The company's Form 4 filings (InsiderTrades.insider_trades) as the
    Insiders tab totals them, with its open-market orders one by one;
    without the 10b5-1 plan orders when `plans` is false, as the tab lists
    them (the totals still count them, as the tab's do). None means they
    couldn't be fetched. Trades marked `misfiled` (core/insiders.py
    checked, against `now`, the stock's price) are said to be."""
    if found is None:
        return "Insider filings: the SEC didn't answer just now."
    if not found.get("company"):
        return (f"Insider filings: no company files with the SEC under {symbol} (indices, "
                "futures and most funds have no insiders).")
    trades = found["trades"]
    t = totals(trades)
    lines = [f"Insider filings (from the Insiders tab: SEC Form 4s filed in the last {days} days) "
             f"for {symbol}, {_plain(found['company']).rstrip('.')}."]
    for side, label in (("buy", "Open-market buys (code P)"), ("sell", "Open-market sales (code S)")):
        s = t[side]
        planned = f"; {_money(s['planned'])} of it under 10b5-1 plans" if s["planned"] else ""
        lines.append(f"{label}: {_money(s['value'])}, {_count(s['shares'])} shares, by "
                     f"{_several(s['insiders'], 'insider', 'insiders')}{planned}.")
    wrong = t["buy"]["misfiled"] + t["sell"]["misfiled"]
    if wrong:
        lines.append(f"{_several(wrong, 'open-market trade adds', 'open-market trades add')} no value to "
                     f"these: the price filed is over {MISFILED_TIMES} times, or under "
                     f"1/{MISFILED_TIMES} of, the stock's price now"
                     + (f" ({_num(now)})" if now else "")
                     + ", most likely a mistake in the filing. Don't report such a trade as a large "
                     "buy or sale; its order below says so.")
    others: dict[tuple, int] = {}
    for x in trades:
        if not is_market(x):
            name = _CODES.get(x["code"], (f"code {x['code']}", f"code {x['code']}"))
            others[name] = others.get(name, 0) + 1
    if others:
        lines.append("Other transactions, not open-market buying or selling: "
                     + ", ".join(_several(n, *name) for name, n in sorted(others.items(), key=lambda kv: -kv[1]))
                     + ".")
    if found.get("more"):
        lines.append(f"Only the latest filings were read; {found['more']} older ones in the window weren't.")
    orders = _orders([x for x in trades if is_market(x)])
    if not orders:
        lines.append("No open-market buys or sales were reported in this window.")
        return "\n".join(lines)
    lines.append(_PLAN_NOTE)
    if not plans:
        left = sum(1 for o in orders if o["planned"])
        orders = [o for o in orders if not o["planned"]]
        lines.append(f"{_PLANS_LEFT_OUT} ({_several(left, 'order', 'orders')}).")
        if not orders:
            lines.append("Every open-market order in this window was under a 10b5-1 plan.")
            return "\n".join(lines)
    shown = orders[:detail.insider_trades]
    lines.append(f"The {len(shown)} most recent open-market orders, newest filing first, each "
                 "order's fills put together"
                 + (f" ({len(orders) - len(shown)} older not listed)" if len(orders) > len(shown) else "")
                 + ":")
    lines += [_order_line(o, now) for o in shown]
    return "\n".join(lines)


def _market_line(r: dict) -> str:
    notes = [n for n, on in (("under a 10b5-1 plan", r["planned"]), ("held indirectly", not r["direct"]),
                             ("from an amended filing (4/A)", r["amendment"])) if on]
    role = _plain(r["role"])
    if r.get("now"):
        price = _misfiled_price(r["price"], r["now"])
    else:
        price = f" at an average {_num(r['price'])} ({_money(r['value'])})" if r["price"] else ", price not given"
    return (f"{_plain(r['symbol'], 12) or 'no ticker'} ({_plain(r['company'])}), filed {r['filed']}: "
            f"{_plain(r['insider'])}" + (f" ({role})" if role else "")
            + f" {'bought' if r['code'] == 'P' else 'sold'} {_count(r['shares'])} shares{price}"
            + ("; " + ", ".join(notes) if notes else ""))


def _companies(rows: list[dict], limit: int) -> list[tuple[str, str, int, float]]:
    """Companies where more than one insider traded, as (ticker, name,
    insiders, value), largest value first."""
    by: dict[str, dict] = {}
    for r in rows:
        c = by.setdefault(r["company"] or r["symbol"], {"symbol": r["symbol"], "who": set(), "value": 0.0})
        c["who"].add(r["insider"])
        c["value"] += r["value"]
    many = [(c["symbol"], name, len(c["who"]), c["value"]) for name, c in by.items() if len(c["who"]) > 1]
    return sorted(many, key=lambda c: -c[3])[:limit]


def context_from_market_insiders(seen: dict | None, why_not: str = "", plans: bool = True,
                                 detail: Detail = STANDARD) -> str:
    """Every company's open-market buys and sells, as read so far for the
    Insiders tab's whole-market lists (server/insiders_market.py look());
    without 10b5-1 plan trades when `plans` is false, as the tab lists them.
    None, with `why_not`, when there's no connection for them."""
    if seen is None:
        return f"Insider filings, whole market: {why_not}"
    head = (f"Insider filings, whole market (from the Insiders tab: every company's SEC Form 4s filed "
            f"since {seen['since']}, the last {seen['days']} business days; open-market buys and sales "
            "only, one row per filing, its lots added up at their average price).")
    if seen["error"] and not seen["read"]:
        return f"{head}\nNot available: {seen['error']}."
    if seen["scanning"] and not seen["listed"]:
        return f"{head}\nThe list of filings is still being fetched from the SEC; nothing has been read yet."
    lines = [head]
    if seen["scanning"]:
        lines.append(f"PARTIAL: {_count(seen['read'])} of {_count(seen['listed'])} filings read so far, "
                     "newest first; the rest are still being read.")
    else:
        lines.append(f"All {_count(seen['listed'])} filings in the window were read.")
    if seen["error"]:
        lines.append(f"Reading paused: {seen['error']}.")
    lines.append(_PLAN_NOTE)
    rows, wrong = seen["rows"], seen.get("misfiled") or []
    if not plans:
        wrong = [r for r in wrong if not r["planned"]]
        left = sum(1 for r in rows if r["planned"])
        rows = [r for r in rows if not r["planned"]]
        lines.append(f"{_PLANS_LEFT_OUT}, and from the totals ({_several(left, 'filing', 'filings')}).")
    buys = sorted((r for r in rows if r["code"] == "P"), key=lambda r: -r["value"])
    sells = sorted((r for r in rows if r["code"] == "S"), key=lambda r: -r["value"])
    for label, side in (("Open-market buys (code P)", buys), ("Open-market sales (code S)", sells)):
        total = sum(r["value"] for r in side)
        planned = sum(r["value"] for r in side if r["planned"])
        lines.append(f"{label}: {_money(total)} in {_several(len(side), 'filing', 'filings')} at "
                     f"{_several(len({r['company'] for r in side}), 'company', 'companies')}"
                     + (f"; {_money(planned)} of it under 10b5-1 plans" if planned else "") + ".")
    for label, side in (("bought", buys), ("sold", sells)):
        companies = _companies(side, detail.market_companies)
        if companies:
            lines.append(f"Companies where more than one insider {label}, largest first: "
                         + "; ".join(f"{_plain(sym, 12) or 'no ticker'} ({_plain(name)}): {n} insiders, "
                                     f"{_money(v)}" for sym, name, n, v in companies) + ".")
    for label, side in (("buys", buys), ("sales", sells)):
        if not side:
            lines.append(f"No open-market {label} read in this window.")
            continue
        shown = side[:detail.market_trades]
        lines.append(f"The {len(shown)} largest {label} by value"
                     + (f" ({len(side) - len(shown)} smaller not listed)" if len(side) > len(shown) else "") + ":")
        lines += [_market_line(r) for r in shown]
    if wrong:
        lines.append(f"Left out of everything above, the price filed being over {MISFILED_TIMES} times, "
                     f"or under 1/{MISFILED_TIMES} of, the stock's price now (most likely a mistake "
                     "in the filing; don't report these as large trades):")
        lines += [_market_line(r) for r in sorted(wrong, key=lambda r: -r["value"])[:detail.market_trades]]
    return "\n".join(lines)
