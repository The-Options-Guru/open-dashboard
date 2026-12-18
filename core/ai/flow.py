"""The flow parts: aggressor flow by strike, the largest orders, and flow by expiration."""

from datetime import date

from .common import Detail, FLOW_EXP_LEADERS, FLOW_RECENT_MINUTES, STANDARD, _count, _et, _money, _outright, _sides, _strike


def _sides_money(t) -> str:
    return (f"calls bought {_money(t[0])}, sold {_money(t[1])}, mid or unquoted {_money(t[2])}; "
            f"puts bought {_money(t[3])}, sold {_money(t[4])}, mid or unquoted {_money(t[5])}")


def _signed_money(x) -> str:
    return ("+" if x > 0 else "") + _money(x)


def _per_contract(contracts, premium) -> str:
    """The average premium a contract cost, each side: the model gets it
    worked out, because dividing premium by contracts itself it has taken
    dollars a contract for the quoted price ($64 a contract said as $0.64).
    Only where every minute carried premium, so both cover the same trades."""
    def one(i):
        return _money(premium[i] / contracts[i]) if contracts[i] else "n/a"
    return (f"average premium per contract: calls bought {one(0)}, sold {one(1)}; "
            f"puts bought {one(3)}, sold {one(4)}")


def _net(t) -> float:
    """Calls bought minus sold, minus puts bought minus sold: positive leans bullish."""
    return (t[0] - t[1]) - (t[3] - t[4])


def _tally(minutes, key, pkg_key, since, block_ms):
    """Totals, the recent ones, per strike and per block, over the minutes
    carrying `key` (contracts: "strikes"; premium: "premStrikes"), spread
    legs (`pkg_key`) taken out. Returns them and how many minutes counted."""
    totals, recent, by_strike, blocks, n = [0] * 6, [0] * 6, {}, {}, 0
    for m in minutes:
        if key not in m:
            continue
        n += 1
        for k, parts in _outright(m[key], m.get(pkg_key) or []).items():
            acc = by_strike.setdefault(k, [0] * 6)
            # Blocks on the clock (09:30, 10:00, ...): ET is a whole number
            # of hours from UTC, so epoch half hours are ET's too.
            block = blocks.setdefault(m["minuteMs"] // block_ms, [0] * 6) if block_ms else None
            for i, v in enumerate(parts):
                totals[i] += v
                acc[i] += v
                if block is not None:
                    block[i] += v
                if m["minuteMs"] >= since:
                    recent[i] += v
    return totals, recent, by_strike, blocks, n


def flow_totals(minutes: list[dict]) -> dict:
    """One session of one expiration's tape (server/tape.py read_minutes),
    summed for comparing days: {"minutes", "firstMs", "lastMs", "contracts",
    "premium", "priced"}, contracts and premium as (calls bought, sold,
    unclassified, puts bought, sold, unclassified), spread legs taken out;
    premium None when no minute carried it, `priced` true when every one did."""
    totals, _, _, _, _ = _tally(minutes, "strikes", "pkgStrikes", 0, 0)
    p_totals, _, _, _, priced = _tally(minutes, "premStrikes", "pkgPremStrikes", 0, 0)
    return {"minutes": len(minutes), "firstMs": minutes[0]["minuteMs"] if minutes else None,
            "lastMs": minutes[-1]["minuteMs"] if minutes else None,
            "contracts": totals, "premium": p_totals if priced else None,
            "priced": bool(minutes) and priced == len(minutes)}


def by_expiration_totals(data: dict | None) -> dict:
    """The same for every expiration of a session together (server/tape.py
    read_by_expiration), with how many expirations were recorded."""
    exps = [e for e in (data or {}).get("expirations") or [] if e.get("minutes")]
    totals, p_totals, priced = [0] * 6, [0] * 6, False
    for e in exps:
        for t in _outright((e.get("strikes") or []) + (e.get("unsepStrikes") or []),
                           e.get("pkgStrikes") or []).values():
            totals = [a + b for a, b in zip(totals, t)]
        if e["minutes"] - e.get("unpriced", e["minutes"]):
            priced = True
            for t in _outright((e.get("premStrikes") or []) + (e.get("unsepPremStrikes") or []),
                               e.get("pkgPremStrikes") or []).values():
                p_totals = [a + b for a, b in zip(p_totals, t)]
    return {"minutes": max((e["minutes"] for e in exps), default=0), "expirations": len(exps),
            "firstMs": (data or {}).get("firstMs"), "lastMs": (data or {}).get("lastMs"),
            "contracts": totals, "premium": p_totals if priced else None,
            "priced": bool(exps) and all(e.get("unpriced", e["minutes"]) == 0 for e in exps)}


def _earlier(earlier: list[dict] | None, upto: str) -> list[str]:
    """Earlier recorded sessions beside today's, one line each: `earlier` is
    [{"day", "minutes", "firstMs", "lastMs", "contracts", "premium", and
    "expiration" or "expirations"}], newest first, each summed up to the
    same time of day. Each says the hours it was recorded over (a day the
    recorder started late covers less); one with no trades isn't listed."""
    rows = [e for e in earlier or [] if e.get("minutes") and sum(e["contracts"])]
    if not rows:
        return []
    lines = [f"Earlier recorded sessions for comparison, each up to the same time of day ({upto} ET), "
             "newest first. What was recorded can differ from day to day (the expirations, the strikes "
             "near spot, the source), so read a large difference with that in mind:"]
    for e in rows:
        which = (f", {e['expirations']} expirations" if "expirations" in e
                 else f", expiration {e['expiration']}" if e.get("expiration") else "")
        net = f"net {_net(e['contracts']):+,} contracts"
        prem = ""
        if e.get("premium") is not None:
            net += f", {_signed_money(_net(e['premium']))}"
            prem = f"; premium: {_sides_money(e['premium'])}"
            if e.get("priced"):
                prem += f"; {_per_contract(e['contracts'], e['premium'])}"
        span = (f", {_et(e['firstMs'])} to {_et(e['lastMs'])} ET"
                if e.get("firstMs") is not None and e.get("lastMs") is not None else "")
        lines.append(f"{e['day']} ({e['minutes']} minutes{span}{which}): {net}; {_sides(e['contracts'])}{prem}")
    return lines


def _coverage(strikes, spot) -> str | None:
    """What the tape can't show: the recorder keeps only the strikes near
    spot when a symbol lists more contracts than its streams carry
    (recorder/subscription.py), and the tape doesn't say where it cut."""
    ks = sorted(strikes)
    if not ks:
        return None
    where = ""
    if spot:
        lo, hi = (ks[0] / spot - 1) * 100, (ks[-1] / spot - 1) * 100
        where = f" (spot {spot:,.2f}: {lo:+.1f}% to {hi:+.1f}%)"
    return (f"Strikes with recorded trades run from {_strike(ks[0])} to {_strike(ks[-1])}{where}. "
            "When a symbol lists more contracts than the recorder's streams carry, it records only "
            "the strikes nearest spot, so trades further out may be missing: nothing recorded "
            "beyond this range doesn't show that nothing traded there.")


def context_from_flow(minutes: list[dict], orders: list[dict], expiration: str,
                      detail: Detail = STANDARD, earlier: list[dict] | None = None) -> str:
    """The recorded tape for the selection (server/tape.py read_minutes and
    read_flags), summed as the Flow tab shows it, spread legs taken out: in
    contracts, and in premium dollars over the minutes that carry it (from
    2026-10-27; earlier ones are said to be left out). `earlier`: earlier
    sessions' totals to set beside it (flow_totals; _earlier)."""
    if expiration == "ALL":
        return ("Flow: recorded per expiration; pick one expiration to include its detail "
                "(Flow by expiration covers every one).")
    if not minutes:
        return (f"Flow: nothing recorded for this expiration ({expiration}) that day (the recorder "
                "records each symbol's nearest expiration, the 0DTE when it has one, during market hours).")
    block_ms = (detail.flow_blocks or 0) * 60_000
    since = minutes[-1]["minuteMs"] - (FLOW_RECENT_MINUTES - 1) * 60_000
    totals, recent, by_strike, blocks, _ = _tally(minutes, "strikes", "pkgStrikes", since, block_ms)
    p_totals, p_recent, p_strike, p_blocks, priced = _tally(minutes, "premStrikes", "pkgPremStrikes",
                                                             since, block_ms)
    unseparated = sum(1 for m in minutes if "pkgStrikes" not in m)
    partial = sum(1 for m in minutes if m.get("partial"))

    lines = [
        f"Flow (from the Flow tab's recorded tape), {len(minutes)} minutes recorded from "
        f"{_et(minutes[0]['minuteMs'])} to {_et(minutes[-1]['minuteMs'])} ET, in contracts"
        + (" and in premium (dollars paid)" if priced else "") + ". "
        "Bought = traded at or near the ask, sold = at or near the bid; spread legs taken out.",
        f"Whole session: {_sides(totals)}.",
    ]
    every = priced == len(minutes)   # premium and contracts cover the same minutes
    if priced:
        lines.append(f"Whole session, premium: {_sides_money(p_totals)}.")
    if every:
        lines.append(f"Whole session, {_per_contract(totals, p_totals)}.")
    lines.append(f"Last {FLOW_RECENT_MINUTES} minutes: {_sides(recent)}.")
    if priced:
        lines.append(f"Last {FLOW_RECENT_MINUTES} minutes, premium: {_sides_money(p_recent)}.")
    if every:
        lines.append(f"Last {FLOW_RECENT_MINUTES} minutes, {_per_contract(recent, p_recent)}.")
    if priced and priced < len(minutes):
        lines.append(f"{len(minutes) - priced} minutes were recorded before premium was, so the premium "
                     "figures leave them out.")
    if partial:
        lines.append(f"{partial} minutes were only partly recorded (the recorder reconnected).")
    if unseparated:
        lines.append(f"{unseparated} minutes were recorded before spread legs were told apart, "
                     "so they are counted whole.")
    covered = _coverage(by_strike, next((m["spot"] for m in reversed(minutes) if m.get("spot")), None))
    if covered:
        lines.append(covered)
    lines += _earlier(earlier, _et(minutes[-1]["minuteMs"]))
    if blocks:
        lines.append(f"The session in {detail.flow_blocks}-minute blocks:")
        for b, t in sorted(blocks.items()):
            prem = f"; premium {_sides_money(p_blocks[b])}" if b in p_blocks else ""
            lines.append(f"{_et(b * block_ms)} to {_et((b + 1) * block_ms - 60_000)} ET: {_sides(t)}{prem}")
    busiest = sorted(by_strike.items(), key=lambda kv: -sum(kv[1]))[:detail.flow_strikes]
    lines.append(f"The {len(busiest)} busiest strikes:")
    for k, t in sorted(busiest):
        prem = (f"; premium net {_signed_money(_net(p_strike[k]))} of {_money(sum(p_strike[k]))}"
                if k in p_strike else "")
        lines.append(f"{_strike(k)}: {_sides(t)}{prem}")
    top = sorted(orders, key=lambda o: -o["premium"])[:detail.flow_orders]
    if not top:
        lines.append("No large orders recorded for this expiration.")
        return "\n".join(lines)
    lines.append(f"The {len(top)} largest orders by premium:")
    for o in sorted(top, key=lambda o: o["tsMs"]):
        leg = (f"; one leg of a {o['pkgLegs']}-leg spread, {_money(o['pkgPremium'])} in all"
               if "pkgLegs" in o else "")
        lines.append(
            f"{_et(o['tsMs'], seconds=True)} ET, {_strike(o['strike'])} "
            f"{'call' if o['right'] == 'C' else 'put'}: {_count(o['contracts'])} contracts, "
            f"{_money(o['premium'])} at an average {o['vwap']:.2f}; bought {_count(o['bought'])}, "
            f"sold {_count(o['sold'])}, unclassified {_count(o['unclassified'])}{leg}")
    return "\n".join(lines)


def context_from_flow_by_expiration(data: dict | None, detail: Detail = STANDARD,
                                    earlier: list[dict] | None = None) -> str:
    """Every expiration recorded on the day, side by side, as the Flow tab's
    "Tape by expiration" map shows it for the whole session: each one's
    contracts and premium by side, its net, and its busiest strikes
    (server/tape.py read_by_expiration). Spread legs taken out where they
    were told apart, as in the flow part. Ranked by premium when there is
    any: a far-dated contract costs far more than a 0DTE one. `earlier`:
    earlier sessions' totals to set beside it (by_expiration_totals)."""
    exps = [e for e in (data or {}).get("expirations") or [] if e.get("minutes")]
    if not exps:
        return ("Flow by expiration: nothing recorded today on any expiration (the recorder records "
                "each symbol's nearest expiration, and every later one when \"All expirations\" is "
                "ticked for it on the Recorder tab, during market hours).")
    day = (data or {}).get("day")
    rows = []
    for e in exps:
        by_strike = _outright((e.get("strikes") or []) + (e.get("unsepStrikes") or []), e.get("pkgStrikes") or [])
        p_strike = _outright((e.get("premStrikes") or []) + (e.get("unsepPremStrikes") or []),
                             e.get("pkgPremStrikes") or [])
        totals = [sum(t[i] for t in by_strike.values()) for i in range(6)]
        p_totals = [sum(t[i] for t in p_strike.values()) for i in range(6)]
        priced = e["minutes"] - e.get("unpriced", e["minutes"])
        rows.append((e, totals, by_strike, p_totals if priced else None, p_strike, priced))

    def signed(n):
        return f"{'+' if n > 0 else ''}{n:,}"

    any_premium = any(r[3] is not None for r in rows)
    first = _et(data["firstMs"]) if data.get("firstMs") is not None else "?"
    last = _et(data["lastMs"]) if data.get("lastMs") is not None else "?"
    lines = [
        f"Flow by expiration (the Flow tab's Tape by expiration map): {len(exps)} expirations recorded "
        f"{'on ' + day + ' ' if day else ''}from {first} to {last} ET, whole session, in contracts"
        + (" and premium (dollars paid)" if any_premium else "") + ". "
        "Bought = at or near the ask, sold = at or near the bid; spread legs taken out. Net = calls "
        "bought minus sold, minus puts bought minus sold: positive leans bullish. "
        + ("Compare expirations by premium: a far-dated contract costs far more than a 0DTE one."
           if any_premium else
           "Contracts, not premium: a far-dated contract costs far more than a 0DTE one, so compare "
           "nearby expirations."),
    ]
    most = max(r[0]["minutes"] for r in rows)
    for e, t, by_strike, p, p_strike, priced in rows:
        days = (date.fromisoformat(e["expiration"]) - date.fromisoformat(day)).days if day else None
        # The busiest by contracts, then by premium where it was recorded: a
        # deep in-the-money trade is few contracts and most of the dollars
        # (2026-11-02, /ES 11/30 7850 puts: 81 contracts, $974K).
        n = detail.flow_exp_strikes
        keys = [k for k, _ in sorted(by_strike.items(), key=lambda kv: -sum(kv[1]))[:n]]
        if p is not None:
            keys += [k for k, _ in sorted(p_strike.items(), key=lambda kv: -sum(kv[1]))[:n]
                     if k not in keys and k in by_strike]
        busiest = [(k, by_strike[k]) for k in keys]
        strikes = "; ".join(
            f"{_strike(k)} net {signed(_net(v))} of {_count(sum(v))}"
            + (f" ({_signed_money(_net(p_strike[k]))} of {_money(sum(p_strike[k]))})" if p is not None and k in p_strike else "")
            for k, v in busiest)
        short = f", {e['minutes']} of {most} minutes recorded" if e["minutes"] < most else ""
        if p is None:
            prem = "; premium not recorded" if any_premium else ""
        else:
            prem = f"; premium: {_sides_money(p)}"
            if priced < e["minutes"]:
                prem += f" (over {priced} of its {e['minutes']} minutes; the rest predate premium)"
        net = f"net {signed(_net(t))}" + (f" contracts, {_signed_money(_net(p))}" if p is not None else "")
        lines.append(
            f"{e['expiration']}{f' ({days}d)' if days is not None else ''}: {net}; "
            f"{_sides(t)}{prem}{short}" + (f". Busiest: {strikes}" if strikes else ""))

    if any_premium:
        ranked = sorted((r for r in rows if r[3] is not None), key=lambda r: _net(r[3]))
        key, label, fmt = (lambda r: _net(r[3])), "premium", _signed_money
    else:
        ranked = sorted(rows, key=lambda r: _net(r[1]))
        key, label, fmt = (lambda r: _net(r[1])), "contracts", signed
    bull = [r for r in reversed(ranked) if key(r) > 0][:FLOW_EXP_LEADERS]
    bear = [r for r in ranked if key(r) < 0][:FLOW_EXP_LEADERS]
    if bull:
        lines.append(f"Most bullish by net {label}: " + ", ".join(f"{r[0]['expiration']} ({fmt(key(r))})" for r in bull))
    if bear:
        lines.append(f"Most bearish by net {label}: " + ", ".join(f"{r[0]['expiration']} ({fmt(key(r))})" for r in bear))
    today = by_expiration_totals(data)
    net, prem = f"net {_net(today['contracts']):+,} contracts", ""
    if today["premium"] is not None:
        net += f", {_signed_money(_net(today['premium']))}"
        prem = f"; premium: {_sides_money(today['premium'])}"
        if today["priced"]:
            prem += f"; {_per_contract(today['contracts'], today['premium'])}"
    lines.append(f"Every expiration together: {net}; {_sides(today['contracts'])}{prem}.")
    covered = _coverage({k for r in rows for k in r[2]}, data.get("spot"))
    if covered:
        lines.append(covered)
    lines += _earlier(earlier, last)
    return "\n".join(lines)
