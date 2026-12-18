"""The Fed's rate meetings, from its published schedule
(federalreserve.gov/monetarypolicy/fomccalendars.htm, read 2026-11-10).

Each meeting's decision comes out at 2:00 pm New York time on its second
day, the chair's press conference at 2:30; the minutes three weeks after
the decision, at 2:00. Meetings marked with projections publish the
Summary of Economic Projections (the "dot plot") too. Add each new year's
when the Fed posts it, usually in the summer before.
"""

from datetime import date, datetime, timedelta

# Decision days (a meeting's second day), and whether it has projections.
DECISIONS = (
    (date(2026, 1, 28), False), (date(2026, 3, 18), True), (date(2026, 4, 29), False),
    (date(2026, 6, 17), True), (date(2026, 7, 29), False), (date(2026, 9, 16), True),
    (date(2026, 10, 28), False), (date(2026, 12, 9), True),
    (date(2027, 1, 27), False), (date(2027, 3, 17), True), (date(2027, 4, 28), False),
    (date(2027, 6, 9), True), (date(2027, 7, 28), False), (date(2027, 9, 15), True),
    (date(2027, 10, 27), False), (date(2027, 12, 8), True),
)
MINUTES_AFTER = timedelta(days=21)


def events(start: date, end: date, now: datetime) -> list[dict]:
    """The decisions and minutes from `start` to `end` (both included),
    shaped like EconomicCalendar.economic_events' rows, without readings;
    `now` is New York's, for whether each is out yet."""
    out = []
    for day, projections in DECISIONS:
        rows = (("decision", day, "FOMC rate decision" + (", with projections" if projections else ""), "high"),
                ("minutes", day + MINUTES_AFTER, f"FOMC minutes (the {day:%b} {day.day} meeting)", "medium"))
        for kind, on, name, impact in rows:
            if start <= on <= end:
                out.append({"id": f"fomc-{kind}:{on.isoformat()}", "name": name, "date": on.isoformat(),
                            "time": "14:00", "impact": impact, "readings": [],
                            "status": "out" if (on, "14:00") <= (now.date(), now.strftime("%H:%M")) else "due"})
    return out


def last_listed() -> date:
    """The last decision listed: past it, the schedule needs the next year's."""
    return DECISIONS[-1][0]
