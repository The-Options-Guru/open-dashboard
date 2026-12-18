"""Chart timeframes, and building one bar size from another.

A timeframe is a count and a unit, written as the chart's toolbar shows it:

    "1m" "3m" "15m"     minutes        "1D" "2D"   sessions
    "1h" "2h" "4h"      hours          "1W"        weeks
                                        "1M"        months

Connectors send a few bar sizes (connectors/base.py BAR_INTERVALS); every
other timeframe is built here from the largest one that divides it: 3m from
1m, 2h from 30m (or 15m, 5m, 1m, whichever the vendor has), 1W from daily.

Intraday bars are grouped within each session, counted from the 09:30 open,
the way thinkorswim and most charts do: 1h bars are 09:30-10:30 ..
15:30-16:00, and a bar never spans two sessions. Extended-hours bars
(pre-market, after hours) are counted from the same 09:30 mark, so 1h bars
before the open are 08:30-09:30, 07:30-08:30, ... Weeks start on Monday and
months on the 1st; each is labelled with its first session's date.
"""

import re
from dataclasses import dataclass
from datetime import date

OPEN_MINUTE = 9 * 60 + 30
SESSION_MINUTES = 390
MINUTE_INTERVALS = {"1min": 1, "5min": 5, "15min": 15, "30min": 30}

_TF_RE = re.compile(r"^\s*(\d{1,3})\s*([mhDWM])\s*$")
MAX_MINUTES = SESSION_MINUTES   # longer than a session isn't an intraday bar
MAX_COUNT = {"D": 20, "W": 12, "M": 12}


@dataclass(frozen=True)
class Timeframe:
    count: int
    unit: str          # "m" (minutes, hours folded in), "D", "W" or "M"

    @property
    def intraday(self) -> bool:
        return self.unit == "m"

    @property
    def label(self) -> str:
        if self.unit == "m" and self.count % 60 == 0:
            return f"{self.count // 60}h"
        return f"{self.count}{self.unit}"


def parse(text: str) -> Timeframe:
    """'5m', '2h', '1D', ... Raises ValueError, with a message for the user,
    on anything else."""
    m = _TF_RE.match(str(text or ""))
    if not m:
        raise ValueError(f"{text!r} isn't a timeframe: a number and m, h, D, W or M (5m, 2h, 1D)")
    count, unit = int(m.group(1)), m.group(2)
    if count < 1:
        raise ValueError("a timeframe needs a count of at least 1")
    if unit == "h":
        count, unit = count * 60, "m"
    if unit == "m" and count > MAX_MINUTES:
        raise ValueError(f"intraday timeframes go up to {MAX_MINUTES // 60}h30m (a whole session); use 1D")
    if unit in MAX_COUNT and count > MAX_COUNT[unit]:
        raise ValueError(f"{count}{unit} is too long: up to {MAX_COUNT[unit]}{unit}")
    return Timeframe(count, unit)


def base_interval(tf: Timeframe, available) -> str | None:
    """The vendor bar size to build `tf` from: for minutes, the largest that
    divides it; daily for the rest. None when the vendor has none that fits."""
    if not tf.intraday:
        return "daily" if "daily" in available else None
    fits = [name for name, n in MINUTE_INTERVALS.items() if name in available and tf.count % n == 0]
    return max(fits, key=MINUTE_INTERVALS.get) if fits else None


def lookback_days(tf: Timeframe) -> int:
    """Calendar days of history to ask for: enough bars for a long average
    (a 200-period one) on most timeframes, within what vendors keep. The
    connector gives fewer when it keeps fewer."""
    if tf.intraday:
        if tf.count < 5:
            return 10
        if tf.count < 15:
            return 30
        return 60
    return {"D": 730, "W": 3650, "M": 7300}[tf.unit] * (1 if tf.count == 1 else 2)


def _merge(group: list[dict], t: str) -> dict:
    return {"t": t, "o": group[0]["o"], "h": max(b["h"] for b in group),
            "l": min(b["l"] for b in group), "c": group[-1]["c"],
            "v": sum(b.get("v") or 0 for b in group)}


def _minute(b: dict) -> int:
    return int(b["t"][11:13]) * 60 + int(b["t"][14:16])


def aggregate(bars: list[dict], tf: Timeframe, base: str) -> list[dict]:
    """`bars` of the `base` interval (oldest first) as `tf` bars."""
    if tf.intraday:
        if MINUTE_INTERVALS.get(base) == tf.count:
            return bars
        return _intraday(bars, tf.count)
    if tf.unit == "D" and tf.count == 1:
        return bars
    return _sessions(bars, tf)


def _intraday(bars: list[dict], minutes: int) -> list[dict]:
    chunks, key = [], None
    for b in bars:
        k = (b["t"][:10], (_minute(b) - OPEN_MINUTE) // minutes)
        if k != key:
            chunks.append((k, []))
            key = k
        chunks[-1][1].append(b)
    out = []
    for (day, n), group in chunks:
        # Counted back from 09:30, a day's first bar can start before
        # midnight (a future's 00:00 bar at 1h would be "-1:30"): it starts at
        # 00:00 instead, as the date's bars are grouped on their own.
        start = max(0, OPEN_MINUTE + n * minutes)
        out.append(_merge(group, f"{day}T{start // 60:02d}:{start % 60:02d}:00"))
    return out


def _period(t: str, unit: str) -> tuple:
    d = date.fromisoformat(t[:10])
    if unit == "W":
        return tuple(d.isocalendar())[:2]
    return (d.year, d.month)


def _sessions(bars: list[dict], tf: Timeframe) -> list[dict]:
    if tf.unit == "D":   # nD: every n sessions
        chunks = [bars[i:i + tf.count] for i in range(0, len(bars), tf.count)]
    else:
        chunks, key = [], None
        for b in bars:
            k = _period(b["t"], tf.unit)
            if k != key:
                chunks.append([])
                key = k
            chunks[-1].append(b)
        if tf.count > 1:   # 2W, 3M: every n weeks or months
            chunks = [sum(chunks[i:i + tf.count], []) for i in range(0, len(chunks), tf.count)]
    return [_merge(c, c[0]["t"][:10] + "T00:00:00") for c in chunks]
