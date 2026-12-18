"""What the recorder records, and when: one list and one schedule, read by
the recorder (what to stream) and the dashboard (which symbols have a tape to
show, and when to run the recorder).

settings.toml:

    [recorder]
    combos = ["SPX:SPXW", "SPY", "QQQ", "NDX:NDXP"]   # SYMBOL:ROOT, or SYMBOL when the root is the same
    all_combos = ["SPX:SPXW"]                         # every listed expiration, not only the front one
    start = "09:20"                                   # weekdays, ET; an until
    until = "16:05"                                   # before start starts the evening before

Without these the defaults below apply. The symbols can also be edited in
the app (the Recorder tab), which saves them to data/recording.json, and
the hours, saved to data/recording-hours.json; when a file exists it wins
over settings.toml, for the recorder and the dashboard alike.
"""

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Combo:
    symbol: str
    root: str

    def __str__(self):
        return f"{self.symbol}:{self.root}"

    @property
    def future(self) -> bool:
        """A future's options ("/ES"), recorded over the futures session
        by a recorder of their own (futures_window)."""
        return self.symbol.startswith("/")


# Every pair shares one stream connection (recorder/record.py) and uploads as
# its own combo (recorder/pusher.py). One connection rather than a recorder per
# symbol because how many concurrent stream sessions Tradier allows one
# account was not established, and two that kept displacing each other would
# lose both tapes. Since established (2026-10-01): a second connection from
# another machine ran 8 minutes beside the live recorder, neither dropped,
# and both received the same prints to the contract. Operator's call: these
# chains stay on one connection; a *new* symbol gets a connection of its own
# (docs/tape-notes.md 8.4).
# SPY added 2026-09-23. QQQ and NDXP (NDX's PM-settled dailies) added
# 2026-09-26: one subscription of all four 0DTE chains is ~1,970 symbols, and
# a weekend probe had every one of them replay its last trade, so none were
# dropped.
#
# 2026-10-16: the default is nothing. A member's recorder records only what
# they add on the Recorder tab: four chains by default used their own data
# account's stream and rate limits for symbols they never chose. The list
# above is what the developer's settings.toml records.
DEFAULT_COMBOS = ""

# Combos recorded on every listed expiration, not only the front one, on the
# same connection. The stream's cap (2,000 contracts on Tradier and
# tastytrade) is far below SPX's whole list (~12,000+ over 52 expirations,
# 2026-10-17), so subscription.fit() keeps every combo's front expiration
# first, as recorded without this, and fills the room left with the later
# ones, nearest the money first. Turning it on never costs the front tape.
#
# It replaced "next expiration too" (the 1DTE, 2026-10-01 to 2026-10-17); a
# list saved with `next_combos` is read as this one.
# Empty = the front expiration only, the default (DEFAULT_COMBOS).
DEFAULT_ALL_COMBOS = ""


def parse_combos(value) -> list[Combo]:
    """"SPX:SPXW,SPY" or ["SPX:SPXW", "SPY"] -> [Combo(SPX, SPXW), Combo(SPY, SPY)].
    A bare symbol is its own root, the convention for everything but the cash
    indices. A future is "/ES:ESW": its symbol starts with a slash, its
    roots never do (connectors/futures_options.py), so a bare "/ES" is
    refused. Raises ValueError on anything else."""
    parts = value.split(",") if isinstance(value, str) else value
    if not isinstance(parts, list):
        raise ValueError("expected a list of \"SYMBOL:ROOT\" strings")
    out = []
    for part in parts:
        if not isinstance(part, str):
            raise ValueError(f"{part!r} is not a \"SYMBOL:ROOT\" string")
        part = part.strip().upper()
        if not part:
            continue
        symbol, colon, root = part.partition(":")
        future = symbol.startswith("/")
        bare = symbol[1:] if future else symbol
        if (not bare.replace(".", "").isalnum() or (colon and not root.replace(".", "").isalnum())
                or (future and not colon)):
            raise ValueError(f"{part!r} is not SYMBOL or SYMBOL:ROOT" + (" (a future needs its root, "
                             "e.g. /ES:ESW)" if future and not colon else ""))
        combo = Combo(symbol, root or symbol)
        if combo not in out:
            out.append(combo)
    return out


def read_saved(path: Path | None) -> dict | None:
    """The symbols saved from the app ({"combos": [...], "all_combos": [...]}),
    or None when there is no such file. Raises ValueError on a bad one."""
    if path is None or not path.exists():
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"{path.name}: not JSON ({e})") from None
    if not isinstance(saved, dict):
        raise ValueError(f"{path.name}: expected an object")
    return saved


def write_saved(path: Path, combos: list[Combo], all_combos: list[Combo]) -> None:
    """Save the app's symbols, whole or not at all (written aside, then moved)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"combos": [str(c) for c in combos],
                               "all_combos": [str(c) for c in all_combos]}, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def recorded_combos(settings: dict, saved_path: Path | None = None) -> tuple[list[Combo], list[Combo]]:
    """(combos, all_combos): the app's saved list (saved_path) if there is
    one, else settings.toml's [recorder], else the defaults. Raises
    ValueError, naming where, when one is malformed. An older list's
    `next_combos` is read as `all_combos`, and a combo recorded on all its
    expirations is on `combos` too, added at the end when it wasn't."""
    saved = read_saved(saved_path)
    src = saved if saved is not None else settings.get("recorder", {})
    out = []
    for key, default in (("combos", DEFAULT_COMBOS), ("all_combos", DEFAULT_ALL_COMBOS)):
        if key == "all_combos" and key not in src and "next_combos" in src:
            key = "next_combos"
        where = (f"{key} in {saved_path.name}" if saved is not None
                 else f"[recorder] {key} in config/settings.toml")
        try:
            out.append(parse_combos(src.get(key, default)))
        except ValueError as e:
            raise ValueError(f"{where}: {e}") from None
    combos, all_combos = out
    return combos + [c for c in all_combos if c not in combos], all_combos


# -- the schedule ---------------------------------------------------------------

DEFAULT_START = "09:20"
DEFAULT_UNTIL = "16:05"


def parse_hhmm(s: str) -> tuple[int, int]:
    """"09:20" -> (9, 20). Raises ValueError."""
    try:
        h, m = (int(x) for x in str(s).split(":"))
    except ValueError:
        raise ValueError(f"{s!r} is not HH:MM") from None
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"{s!r} is not HH:MM")
    return h, m


# The Recorder tab's buttons. Extended is a stock's pre-market and after
# hours (core/sessions.py); Overnight starts the evening before, for what
# trades overnight (SPX's options from 20:15 ET), through the day's close.
PRESETS = {
    "regular": ("09:20", "16:05"),
    "extended": ("04:00", "20:00"),
    "overnight": ("20:00", "16:05"),
}


def hours(start: str, until: str) -> tuple[tuple[int, int], tuple[int, int]]:
    """(start, until) from "HH:MM" ET. An until before start is overnight:
    the window starts the evening before (next_window). Raises ValueError."""
    s, u = parse_hhmm(start), parse_hhmm(until)
    if s == u:
        raise ValueError("the start and stop times are the same")
    return s, u


def read_hours(path: Path | None) -> tuple[str, str] | None:
    """The hours saved from the app ({"start", "until"}), or None when there
    is no such file or it's unreadable (settings.toml's then apply)."""
    if path is None or not path.exists():
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        hours(saved["start"], saved["until"])
        return saved["start"], saved["until"]
    except (OSError, ValueError, TypeError, KeyError):
        return None


def write_hours(path: Path, start: str, until: str) -> None:
    """Save the app's hours, whole or not at all. Raises ValueError."""
    hours(start, until)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"start": start, "until": until}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def schedule(settings: dict, saved_path: Path | None = None) -> tuple[tuple[int, int], tuple[int, int]]:
    """(start, until), ET: the app's saved hours (saved_path) if there are
    any, else [recorder] start/until. Raises ValueError."""
    saved = read_hours(saved_path)
    if saved is not None:
        return hours(*saved)
    rec = settings.get("recorder", {})
    try:
        return hours(rec.get("start", DEFAULT_START), rec.get("until", DEFAULT_UNTIL))
    except ValueError as e:
        raise ValueError(f"[recorder] start/until: {e}") from None


def is_overnight(start, until) -> bool:
    return until <= start


def next_window(now: datetime, start, until) -> tuple[datetime, datetime]:
    """The recording window [begin, end) that is current or next after `now`.

    `now` is an aware ET datetime; start/until are (hour, minute). Weekdays
    only: a window ends on a weekday, and an overnight one (until before
    start) begins the evening before, Sunday evening for Monday, as the
    futures session does. A window already under way counts as current, so
    starting at 11:00 records from 11:00 rather than waiting for tomorrow.
    Holidays need no calendar: the recorder exits 0 when nothing is listed
    for the day."""
    day = now.date()
    for _ in range(8):
        if day.weekday() < 5:  # Mon-Fri
            end = datetime(day.year, day.month, day.day, *until, tzinfo=ET)
            first = day - timedelta(days=1) if is_overnight(start, until) else day
            begin = datetime(first.year, first.month, first.day, *start, tzinfo=ET)
            if now < end:
                return begin, end
        day += timedelta(days=1)
    raise RuntimeError("no weekday in the next 8 days")  # unreachable


# -- the futures schedule ---------------------------------------------------------
# Futures and their options trade 18:00 ET the evening before to 17:00 ET
# (core/sessions.py), so they are recorded by a recorder of their own, over
# that window, beside the stocks' one: a session is the day it closes on,
# Sunday evening being Monday's, the day of Monday's 0DTE.

FUTURES_START = (18, 0)   # the evening before
FUTURES_UNTIL = (17, 0)


def futures_window(now: datetime) -> tuple[datetime, datetime]:
    """The futures session [begin, end) that is current or next after `now`
    (an aware ET datetime): 18:00 ET the evening before a weekday to 17:00
    ET on it. Holidays need no calendar, as for next_window."""
    day = now.date()
    for _ in range(8):
        if day.weekday() < 5:
            end = datetime(day.year, day.month, day.day, *FUTURES_UNTIL, tzinfo=ET)
            prev = day - timedelta(days=1)
            begin = datetime(prev.year, prev.month, prev.day, *FUTURES_START, tzinfo=ET)
            if now < end:
                return begin, end
        day += timedelta(days=1)
    raise RuntimeError("no weekday in the next 8 days")  # unreachable
