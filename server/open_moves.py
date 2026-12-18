"""The expected moves fixed at the open and close: the daily move (core/
moves.py) as it stood at the 09:30 ET cash open, and the weekly as it stood
at the week's last close (Friday's, the week ahead's expiration), kept so
the GEX price chart can draw the range the market priced in at the start,
beside the live one that follows spot.

- Taken from the first snapshot built in OPEN_WINDOW_MIN minutes after 09:30
  on a weekday, futures too (the cash open, so /ES and SPX line up). A copy
  not running then keeps none that day: a range taken at 11:00 isn't the
  opening range, so it isn't passed off as one.
- Daily: one per symbol and root a day, drawn until the next open.
- Weekly at the close (kind weekly_close): on the day of the week's last
  expiration (Friday, or Thursday when Friday is a holiday: the listed
  expirations follow the exchange's calendar, so no holiday list is
  needed), the next week's move, taken in the last CLOSE_WINDOW_MIN
  minutes before the close; the last one taken wins, the nearest to the
  bell. Half days (the day after Thanksgiving, Christmas Eve, July 3rd)
  close at 13:00 (close_minute). Kept by its expiration, so it stands from
  that close until next week's expires: over the weekend and all week.
- Weekly at the open (kind weekly): the week's first open's, kept as the
  fallback for a copy that wasn't running at the last close. A close one
  for the same week wins over it.
- A background reading fetches one expiration, so its "weekly" would be
  whichever of that week it happened to be (Monday's 0DTE): only a full
  refresh's weekly is kept at the open, and at the close a reading fetches
  next week's expiration itself (server/gex_refresh.py, read()).
- Labelled with the connection, like everything stored (server/store.py).
"""

import logging
from datetime import date, datetime, timedelta

from core.moves import weekly_expiration
from core.sessions import ET, session_date_of

log = logging.getLogger("open-dashboard")

OPEN_MINUTE = 9 * 60 + 30
OPEN_WINDOW_MIN = 30
CLOSE_MINUTE = 16 * 60
EARLY_CLOSE_MINUTE = 13 * 60
CLOSE_WINDOW_MIN = 15

SCHEMA = """
CREATE TABLE IF NOT EXISTS gex_open_moves (
  source TEXT NOT NULL,
  symbol TEXT NOT NULL, root TEXT NOT NULL,
  kind TEXT NOT NULL,             -- daily | weekly (at the open) | weekly_close
  anchor TEXT NOT NULL,           -- daily: the ET day; weekly: its expiration
  expiration TEXT NOT NULL,
  spot REAL NOT NULL, iv_move REAL NOT NULL, straddle REAL, iv REAL,
  taken_ms INTEGER NOT NULL,
  PRIMARY KEY (source, symbol, root, kind, anchor)
) WITHOUT ROWID;
"""

KEEP_DAYS = 30
# Friday's ranges still stand on Monday morning before the open; older ones
# don't.
STALE_DAYS = 4
# A weekly taken longer ago than this isn't shown (a week and a long weekend).
WEEKLY_STALE_DAYS = 11


def ensure(store) -> None:
    store.ensure(SCHEMA)


def in_open_window(now: datetime) -> bool:
    et = now.astimezone(ET)
    minutes = et.hour * 60 + et.minute
    return et.weekday() <= 4 and OPEN_MINUTE <= minutes < OPEN_MINUTE + OPEN_WINDOW_MIN


def close_minute(day: date) -> int:
    """The cash close on `day`, minutes after midnight ET: 13:00 on the
    exchanges' half days (the day after Thanksgiving, Christmas Eve and
    July 3rd when they fall Monday to Thursday, or Friday for the first),
    16:00 otherwise."""
    thanksgiving = date(day.year, 11, 22 + (3 - date(day.year, 11, 1).weekday()) % 7)
    if day == thanksgiving + timedelta(days=1):
        return EARLY_CLOSE_MINUTE
    if (day.month, day.day) in ((12, 24), (7, 3)) and day.weekday() <= 3:
        return EARLY_CLOSE_MINUTE
    return CLOSE_MINUTE


def in_close_window(now: datetime) -> bool:
    et = now.astimezone(ET)
    close = close_minute(et.date())
    minutes = et.hour * 60 + et.minute
    return et.weekday() <= 4 and close - CLOSE_WINDOW_MIN <= minutes < close


def week_close_day(expirations, now: datetime) -> bool:
    """Whether today is the week's last trading day: this week's weekly
    expiration (core/moves.py) is today."""
    today = now.astimezone(ET).date().isoformat()
    return weekly_expiration(sorted(expirations), now) == today


def capture_week_close(store, source: str, symbol: str, root: str, next_weekly: dict | None,
                       now: datetime) -> bool:
    """Keep next week's move as of the week's last close (the caller has
    checked it's that day). Replaces one taken earlier in the window."""
    if not _usable(next_weekly) or not in_close_window(now):
        return False
    m = next_weekly
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO gex_open_moves VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (source, symbol, root, "weekly_close", m["expiration"], m["expiration"], m["spot"],
                    m["ivMove"], m.get("straddle"), m.get("iv"), int(now.timestamp() * 1000)))
    return True


def capture(store, source: str, symbol: str, root: str, moves: dict | None, now: datetime,
            complete: bool) -> None:
    """Keep the snapshot's moves when they're the first of the open window,
    or next week's in the last minutes of the week. `complete`: the
    snapshot fetched every expiration it shows (not a background
    reading's one)."""
    if not moves:
        return
    if complete and in_close_window(now):
        weekly = moves.get("weekly") or {}
        if weekly.get("expiration") == now.astimezone(ET).date().isoformat():
            capture_week_close(store, source, symbol, root, moves.get("nextWeekly"), now)
        return
    if not in_open_window(now):
        return
    day = now.astimezone(ET).date().isoformat()
    taken = int(now.timestamp() * 1000)
    rows = []
    daily = moves.get("daily")
    if _usable(daily):
        rows.append(("daily", day, daily))
    weekly = moves.get("weekly") if complete else None
    if _usable(weekly):
        rows.append(("weekly", weekly["expiration"], weekly))
    if not rows:
        return
    with store.transaction() as db:
        for kind, anchor, m in rows:
            db.execute("INSERT OR IGNORE INTO gex_open_moves VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (source, symbol, root, kind, anchor, m["expiration"], m["spot"], m["ivMove"],
                        m.get("straddle"), m.get("iv"), taken))
        cutoff = taken - KEEP_DAYS * 86_400_000
        db.execute("DELETE FROM gex_open_moves WHERE taken_ms < ?", (cutoff,))


def _usable(m) -> bool:
    return bool(m and m.get("ivMove") and m.get("spot") and m.get("expiration"))


def opening(store, source: str, symbol: str, root: str, now: datetime) -> dict:
    """{"daily": ..., "weekly": ...}: the ranges fixed that stand now, each
    {expiration, spot, ivMove, straddle, iv, takenMs} or None; the weekly
    also {basis: "close" | "open"}. The daily is the latest taken, standing
    until the next open replaces it (the stock session day, rolling at
    09:30, for futures too): Friday's over the weekend. The weekly is the
    one for the nearest expiration not yet over (its close on the day), the
    close's before the open's: from Friday's close, the week ahead's."""
    day = session_date_of(now, False)
    keys = ("expiration", "spot", "ivMove", "straddle", "iv", "takenMs")
    select = """SELECT expiration, spot, iv_move, straddle, iv, taken_ms FROM gex_open_moves
                 WHERE source = ? AND symbol = ? AND root = ? AND kind = ? AND anchor <= ?
                   AND taken_ms >= ?
                 ORDER BY taken_ms DESC LIMIT 1"""
    # A copy that was off for days shows none rather than an old week's.
    since = int(now.timestamp() * 1000) - STALE_DAYS * 86_400_000
    daily = store.query(select, (source, symbol, root, "daily", day, since))
    # A weekly's anchor is its expiration: the nearest not over yet.
    et = now.astimezone(ET)
    today = et.date()
    over = et.hour * 60 + et.minute >= close_minute(today)
    first = (today + timedelta(days=1) if over else today).isoformat()
    weekly = store.query(
        """SELECT expiration, spot, iv_move, straddle, iv, taken_ms, kind FROM gex_open_moves
            WHERE source = ? AND symbol = ? AND root = ? AND kind IN ('weekly', 'weekly_close')
              AND anchor >= ? AND taken_ms >= ?
            ORDER BY anchor, kind = 'weekly_close' DESC, taken_ms LIMIT 1""",
        (source, symbol, root, first, int(now.timestamp() * 1000) - WEEKLY_STALE_DAYS * 86_400_000))
    week = None
    if weekly:
        week = dict(zip(keys, weekly[0][:6]))
        week["basis"] = "close" if weekly[0][6] == "weekly_close" else "open"
    return {"daily": dict(zip(keys, daily[0])) if daily else None, "weekly": week}
