"""Trading-session dates and market hours, in Eastern time.

Futures ("/ES": a symbol starting with a slash) keep their own hours: a
day's session opens at 18:00 ET the evening before and closes at 17:00 ET,
with no trading 17:00-18:00 or from Friday 17:00 to Sunday 18:00. Their
session date is the day it closes on, so Sunday evening is Monday's, the
day of Monday's 0DTE options. Equity-index futures; others differ a little.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SESSION_OPEN_MINUTE = 9 * 60 + 30
FUTURES_OPEN_MINUTE = 18 * 60     # the evening before
FUTURES_CLOSE_MINUTE = 17 * 60
PREMARKET_MINUTE = 4 * 60         # a stock's pre/post-market hours: 04:00-20:00,
                                  # overnight the rest (in_overnight)
AFTER_HOURS_END_MINUTE = 20 * 60


def is_future(symbol: str) -> bool:
    return symbol.startswith("/")


def now_et() -> datetime:
    return datetime.now(ET)


def session_date_of(now: datetime, futures: bool = False) -> str:
    """The Eastern trading date a reading belongs to.

    For futures, the day it closes on: from 18:00 ET, tomorrow's.

    The day rolls at the 09:30 ET cash open, not midnight: the index trades
    overnight, and a midnight roll would file a session's own overnight tail
    under the next day. A plain calendar day back, not "previous weekday", so
    Sunday-evening readings stay on Sunday instead of fusing into Friday.
    """
    et = now.astimezone(ET)
    if futures:
        if et.hour * 60 + et.minute >= FUTURES_OPEN_MINUTE:
            et += timedelta(days=1)
        return et.date().isoformat()
    if et.hour * 60 + et.minute < SESSION_OPEN_MINUTE:
        et -= timedelta(days=1)
    return et.date().isoformat()


def tape_day(now: datetime, futures: bool = False) -> str:
    """The day recorded tape is filed under (server/tape.py): the UTC date,
    which rolls at 20:00 ET in summer and 19:00 in winter, at the end of a
    stock's after hours, so overnight trading is the next day's. A future's
    is its session's (session_date_of). modules/flow/web/*.js carry their
    own copies: change one, check the others."""
    if futures:
        return session_date_of(now, futures=True)
    return now.astimezone(timezone.utc).date().isoformat()


def in_overnight(et: datetime) -> bool:
    """Whether Eastern `et` falls in a stock's overnight session, 20:00-04:00
    (the exchanges' 23x5 hours from 2026-12-06: Sunday 21:00 to Friday 20:00,
    paused 20:00-21:00 Monday to Thursday; 20:00 here so nothing at the
    pause's edge is lost)."""
    minute = et.hour * 60 + et.minute
    return minute < PREMARKET_MINUTE or minute >= AFTER_HOURS_END_MINUTE


def stock_week(et: datetime) -> bool:
    """Whether Eastern `et` is inside a stock's trading week: Sunday from
    20:00 (Monday's overnight session) to Friday 20:00, holidays not known."""
    minute = et.hour * 60 + et.minute
    if et.weekday() == 6:
        return minute >= AFTER_HOURS_END_MINUTE
    if et.weekday() == 4:
        return minute < AFTER_HOURS_END_MINUTE
    return et.weekday() <= 3


def in_extended_session(et: datetime, futures: bool = False) -> bool:
    """Whether an intraday bar starting at Eastern `et` is one an
    extended-hours chart can show (connectors/base.py Bars.bars): a stock's
    whole trading week, overnight (in_overnight) included, which the chart
    trims off unless asked for it (server/charts.py); with `futures`, any
    weekday time and Sunday from the 18:00 open."""
    minute = et.hour * 60 + et.minute
    if futures:
        return et.weekday() <= 4 or (et.weekday() == 6 and minute >= FUTURES_OPEN_MINUTE)
    return stock_week(et)


def is_market_hours(now: datetime, futures: bool = False) -> bool:
    """Whether readings are worth taking: any time on a weekday, and Sunday
    from 20:00 (stocks trade overnight since 2026-12-06), holidays not
    known; with `futures`, the futures week (module docstring). modules/gex/
    web/common.js and modules/flow/web/volume.js carry their own copies:
    change one, check the others."""
    et = now.astimezone(ET)
    if futures:
        minutes = et.hour * 60 + et.minute
        if et.weekday() == 5 or (et.weekday() == 6 and minutes < FUTURES_OPEN_MINUTE):
            return False
        if et.weekday() == 4 and minutes >= FUTURES_CLOSE_MINUTE:
            return False
        return not FUTURES_CLOSE_MINUTE <= minutes < FUTURES_OPEN_MINUTE
    return et.weekday() <= 4 or (et.weekday() == 6 and et.hour * 60 + et.minute >= AFTER_HOURS_END_MINUTE)
