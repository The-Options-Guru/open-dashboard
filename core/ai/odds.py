"""The event odds part: the busiest events of each group and their likeliest outcomes."""

from datetime import datetime

from core.sessions import ET
from .common import Detail, STANDARD, _money, _plain


def _chance(c: float) -> str:
    """As the Odds tab writes it: under 1% and over 99% aren't rounded away."""
    return "<1%" if c < 0.005 else ">99%" if c > 0.995 else f"{round(c * 100)}%"


def context_from_odds(groups: list[tuple[str, list[dict]]] | None, why_not: str = "",
                      detail: Detail = STANDARD) -> str:
    """The busiest open events of each group (label, EventOdds.events of one
    of its context_categories), each outcome's chance and how it moved over a
    day and a week. None, with `why_not`, when they couldn't be had."""
    if groups is None:
        return f"Event odds: {why_not or 'the odds source did not answer just now.'}"
    head = ("Event odds (from the Odds tab: a prediction market's prices on events that move markets, "
            "the busiest of each group first; a price is the market's chance of the outcome, not a "
            "forecast by the app; moves are in percentage points).")
    if not any(events for _, events in groups):
        return f"{head}\nNo open events right now."
    lines = [head]
    for label, events in groups:
        if not events:
            continue
        lines.append(f"{_plain(label, 60)}:")
        for e in events[:detail.odds_events]:
            lines.append(_odds_event(e, detail))
    return "\n".join(lines)


def _odds_event(e: dict, detail: Detail) -> str:
    ends = datetime.fromtimestamp(e["ends"], ET).strftime("%Y-%m-%d") if e.get("ends") else "no end date"
    outcomes = e["outcomes"]
    likeliest = set(sorted(range(len(outcomes)), key=lambda i: outcomes[i]["chance"],
                           reverse=True)[:detail.odds_outcomes])
    rows = []
    for o in (o for i, o in enumerate(outcomes) if i in likeliest):
        moves = [f"{label} {round(d * 100):+d}" for label, d in (("day", o["day_change"]), ("week", o["week_change"]))
                 if d is not None and round(d * 100)]
        rows.append(f"{_plain(o['label'], 60)} {_chance(o['chance'])}" + (f" ({', '.join(moves)})" if moves else ""))
    more = len(outcomes) - len(rows)
    return (f"- {_plain(e['title'], 120)} (ends {ends}; {_money(e['volume_24h'])} traded in 24h): "
            + "; ".join(rows) + (f"; {more} unlikelier outcomes left out" if more > 0 else "") + ".")
