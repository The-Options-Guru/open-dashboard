"""The economic calendar part: this week's and next week's releases."""

from datetime import date, datetime

from .common import _plain


ECONOMIC_STATUS = {"out": "out", "due": "due",
                   "late": "out, but the source doesn't have its numbers yet"}


def context_from_economic(rows: list[dict] | None, now: datetime, why_not: str = "",
                          fred: bool = True) -> str:
    """The economic reports and the Fed's meetings (the News tab's economic
    calendar rows, soonest first), each with its time, impact and status,
    and what the latest of each said. None, with `why_not`, when they
    couldn't be had. `fred` false: only the Fed's meetings, nothing serving
    the reports."""
    if rows is None:
        return f"Economic calendar: {why_not or 'the source did not answer just now.'}"
    head = ("Economic calendar (from the News tab: US economic reports from FRED at their usual New York "
            "release times, and the Fed's published meeting schedule; numbers are what the agencies "
            "published, with the release before for comparison; there are no forecasts or consensus "
            f"estimates). Now: {now:%a %Y-%m-%d %H:%M} New York time.")
    if not fred:
        head += " Only the Fed's meetings: no connection provides the reports (FRED, in Connections)."
    if not rows:
        return f"{head}\nNothing scheduled in this period."
    lines = [head]
    for r in rows:
        day = datetime.strptime(r["date"], "%Y-%m-%d")
        line = (f"- {day:%a %Y-%m-%d} {r['time'] or 'time not set'}, {r['impact']} impact, {_plain(r['name'], 80)}: "
                f"{ECONOMIC_STATUS.get(r['status'], r['status'])}")
        if r["readings"]:
            said = "; ".join(_reading(x, r["id"].split(":")[0]) for x in r["readings"])
            line += (". Last time: " if r["status"] != "out" else ". ") + said
        lines.append(line + ".")
    return "\n".join(lines)


def _period(iso: str, release: str) -> str:
    """A reading's period as a person says it: claims are a week (FRED dates
    it by its last day), GDP a quarter, the rest a month."""
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return iso
    if release == "claims":
        return f"the week ending {iso}"
    if release == "gdp":
        return f"Q{(d.month - 1) // 3 + 1} {d.year}"
    return f"{d:%b %Y}"


def _reading(x: dict, release: str = "") -> str:
    def num(v):
        if v is None:
            return "n/a"
        return f"{v:.2f}%" if x["unit"] == "%" else f"{v:,.1f}K" if x["unit"] == "K" else f"{v:g}"
    period = f" for {_period(x['period'], release)}" if x.get("period") else ""
    before = f" (before: {num(x['previous'])})" if x.get("previous") is not None else ""
    return f"{_plain(x['label'], 60)} {num(x['value'])}{period}{before}"
