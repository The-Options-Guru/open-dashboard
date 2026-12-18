"""The open interest change part: contracts whose open interest moved most."""

from datetime import date

from .common import Detail, OI_STALE_SHARE, STANDARD, _et, _outright, _sides, _split, _strike


def _weekdays(d0: str, d1: str) -> int:
    """Weekdays from d0 up to, not including, d1: the sessions between two
    mornings, holidays aside."""
    a, b = date.fromisoformat(d0), date.fromisoformat(d1)
    return sum(1 for n in range((b - a).days) if date.fromordinal(a.toordinal() + n).weekday() < 5)


def context_from_oi_change(data: dict | None, symbol: str, root: str, detail: Detail = STANDARD) -> str:
    """Each contract's open interest in the latest two settlements the
    recorder's snapshots hold, beside the tape recorded between them (server/tape.py
    read_oi_change): the open vs close read of docs/tape-notes.md 8.1. Each
    expiration's calls and puts in total, then the contracts whose open
    interest moved most, each with what the tape saw it trade and which way."""
    if not data or not data.get("paired"):
        return (f"Open interest change: needs {root} open interest from two daily settlements. The "
                f"recorder saves it from each chain it fetches on the days it records {symbol}, so the "
                "change shows once it has seen a settlement come in after an earlier one.")
    d0, d1 = data["from"], data["to"]
    sessions = _weekdays(d0, d1)

    def signed(n):
        return f"{'+' if n > 0 else ''}{n:,}"

    rows, contracts = [], []
    for e in data["expirations"]:
        if not e["oi"]:
            continue
        tape = _outright((e.get("strikes") or []) + (e.get("unsepStrikes") or []), e.get("pkgStrikes") or [])
        legs = {}
        for row in e.get("pkgStrikes") or []:
            s = _split(row)
            legs[row[0]] = (sum(s[:3]), sum(s[3:]))
        # The recorder streams the strikes nearest the money: the tape covers
        # the span it recorded and says nothing, either way, outside it.
        span = (min(tape), max(tape)) if e["minutes"] and tape else None
        totals = {"C": [0, 0], "P": [0, 0]}
        sides = [0] * 6
        for t in tape.values():
            sides = [a + b for a, b in zip(sides, t)]
        for strike, right, a, b in e["oi"]:
            totals[right][0] += a
            totals[right][1] += b
            i = 0 if right == "C" else 3
            covered = span is not None and span[0] <= strike <= span[1]
            t = tape.get(strike, [0] * 6)[i:i + 3] if covered else None
            leg = legs.get(strike, (0, 0))[0 if right == "C" else 1] if covered else 0
            contracts.append((e["expiration"], strike, right, a, b, t, leg))
        rows.append((e, totals, sides if e["minutes"] else None, sum(sum(v) for v in legs.values()), span))
    changed = sum(1 for c in contracts if c[3] != c[4])

    lines = [
        f"Open interest change (the recorder's daily snapshots of every recorded {root} chain): "
        f"open interest on {d1} (first seen {_et(data['toTakenMs'])} ET) against {d0} (first seen "
        f"{_et(data['fromTakenMs'])} ET), {len(contracts):,} contracts in both, {changed:,} changed. "
        "Open interest settles once a day, so the change is contracts opened minus contracts closed "
        f"over the {'session' if sessions <= 1 else f'{sessions} sessions'} in between: up = more opened "
        "than closed, down = more closed than opened. It is a net figure per contract, never a label on "
        f"any one trade. Contracts that expired on {d0} have no later figure and aren't here.",
        f"Beside it, the tape the recorder saw on {d0}"
        + (f" (and the weekdays after it, up to {d1})" if sessions > 1 else "")
        + " for the same contract: bought = at or near the ask, sold = at or near the bid, spread legs "
        "counted apart. Read together: open interest up with more bought than sold looks like buyers "
        "opening; up with more sold = writers opening; down with more sold = holders selling to close; "
        "down with more bought = writers buying back to close. Only where the tape covers the change.",
    ]
    if sessions > 1:
        lines.append(f"{sessions} weekdays lie between the two snapshots, so the change covers all of them, "
                     f"and the tape was recorded on {data.get('flowDays', 0)} of those days.")
    if contracts and changed < OI_STALE_SHARE * len(contracts):
        lines.append(f"Almost nothing changed: the {d1} snapshot was probably taken before the overnight "
                     "figures came out, so the change here is not the session's.")
    if data.get("onlyLater"):
        lines.append(f"{data['onlyLater']:,} contracts appear only on {d1} (listed since, or their "
                     f"expiration wasn't recorded on {d0}) and are left out.")

    listed = rows if detail.oi_expirations is None else rows[:detail.oi_expirations]
    lines.append(f"By expiration ({len(listed)} of {len(rows)}, nearest first; open interest {d0} to {d1}):"
                 if len(listed) < len(rows) else f"By expiration (open interest {d0} to {d1}):")
    for e, t, sides, legs, span in listed:
        days = (date.fromisoformat(e["expiration"]) - date.fromisoformat(d1)).days
        if sides is None:
            tape = "tape: not recorded for this expiration"
        else:
            tape = ("tape" + (f" (strikes {_strike(span[0])} to {_strike(span[1])})" if span else "")
                    + f": {_sides(sides)}" + (f"; {legs:,} in spread legs" if legs else ""))
        lines.append(
            f"{e['expiration']} ({days}d): calls {t['C'][0]:,} to {t['C'][1]:,} ({signed(t['C'][1] - t['C'][0])}), "
            f"puts {t['P'][0]:,} to {t['P'][1]:,} ({signed(t['P'][1] - t['P'][0])}); {tape}")

    moved = sorted((c for c in contracts if c[3] != c[4]), key=lambda c: (-abs(c[4] - c[3]), c[0], c[1]))
    inside = [c for c in moved if c[5] is not None][:detail.oi_contracts]
    outside = [c for c in moved if c[5] is None][:max(5, detail.oi_contracts // 3)]

    def contract(exp, strike, right, a, b):
        return (f"{exp} {_strike(strike)} {'call' if right == 'C' else 'put'}: open interest "
                f"{a:,} to {b:,} ({signed(b - a)})")

    if inside:
        lines.append(f"The {len(inside)} contracts whose open interest changed most, among the strikes "
                     "the tape covers:")
    for exp, strike, right, a, b, (bought, sold, other), leg in inside:
        delta = b - a
        text = (contract(exp, strike, right, a, b)
                + f"; tape: bought {bought:,}, sold {sold:,}, mid or unquoted {other:,}"
                + (f", in spread legs {leg:,}" if leg else ""))
        if bought + sold + other + leg < abs(delta):
            text += "; the tape holds fewer contracts than the change (not all of it was recorded)"
        elif bought != sold:
            more, less = ("bought", "sold") if bought > sold else ("sold", "bought")
            text += f"; {'opened' if delta > 0 else 'closed'} on balance, more {more} than {less}"
        lines.append(text)
    if outside:
        lines.append(f"The {len(outside)} largest changes outside the strikes the tape covers (the recorder "
                     "streams the strikes nearest the money), with no tape to set beside them:")
        lines.extend(contract(*c[:5]) for c in outside)
    return "\n".join(lines)
