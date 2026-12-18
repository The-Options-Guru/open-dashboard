"""Keeps the recorder on schedule: start it once and leave it running.

Only needed when the recorder runs on another machine than the dashboard:
the dashboard runs the recorder itself, on the same schedule
(server/recorder_job.py). Running both on one connection is refused (the
second recorder exits), so they can't double up.

Every weekday at --start (ET) it launches record.py, which stops itself at
--until; an --until before --start starts the evening before (overnight). If record.py dies mid-session it is restarted, because a missed
session can never be backfilled (docs/tape-notes.md 6.1). Output goes to the console
and to logs/YYYY-MM-DD.log.

Times are always ET, whatever the machine's own time zone.

    python scheduler.py [--start 09:20] [--until 16:05] [--once]

Holidays need no calendar: record.py exits 0 when no contracts are listed
for the day, and a clean exit means "done for today", so it isn't retried.
"""

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from config import ET
from core.paths import PATHS  # config.py put the repo on the path
from core.recording import hours, is_overnight, next_window


def hours_text(start, until, overnight):
    if overnight:
        return f"{start} ET the evening before to {until} ET, weekdays"
    return f"weekdays {start}-{until} ET"

HERE = Path(__file__).resolve().parent
LOG_DIR = PATHS.recorder_logs
RETRY_MIN_S = 5
RETRY_MAX_S = 60
# The longest single sleep. Waking every minute keeps the scheduler honest
# across DST changes, a clock correction, or the machine waking from sleep.
MAX_NAP_S = 60


class Logger:
    """Console plus one log file per ET date."""

    def write(self, line):
        print(line, flush=True)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = LOG_DIR / f"{datetime.now(ET):%Y-%m-%d}.log"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def say(self, *parts):
        self.write(f"[{datetime.now(ET):%H:%M:%S} ET] scheduler: " + " ".join(str(p) for p in parts))


def run_recorder(log, end, extra_args):
    """Run record.py to completion, copying its output. Returns the exit code.
    `end`: the window's end, whose date is the day recorded."""
    cmd = [sys.executable, "-u", str(HERE / "record.py"), "--until", f"{end:%H:%M}",
           "--expiration", f"{end:%Y-%m-%d}", *extra_args]
    proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    try:
        for line in proc.stdout:
            log.write(line.rstrip("\n"))
        return proc.wait()
    except KeyboardInterrupt:
        # Ctrl+C reaches the child too (same console); give it time to flush.
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise


def main():
    p = argparse.ArgumentParser(description="Run the tape recorder on a weekday schedule")
    p.add_argument("--start", default="09:20", help="daily start, HH:MM ET (default 09:20)")
    p.add_argument("--until", default="16:05", help="daily stop, HH:MM ET (default 16:05)")
    p.add_argument("--once", action="store_true", help="exit after one day's window (for testing)")
    args, extra = p.parse_known_args()
    start, until = hours(args.start, args.until)
    log = Logger()
    log.say(f"started; {hours_text(args.start, args.until, is_overnight(start, until))}")

    while True:
        begin, end = next_window(datetime.now(ET), start, until)
        if datetime.now(ET) < begin:
            log.say(f"next recording {begin:%a %Y-%m-%d %H:%M} ET")
            while datetime.now(ET) < begin:
                time.sleep(min(MAX_NAP_S, max(1, (begin - datetime.now(ET)).total_seconds())))

        retry = RETRY_MIN_S
        while datetime.now(ET) < end:
            log.say(f"launching recorder for {end:%Y-%m-%d}")
            began = time.monotonic()
            code = run_recorder(log, end, extra)
            if code == 0:
                break  # stopped at --until, or no contracts today (holiday)
            if time.monotonic() - began > 300:
                retry = RETRY_MIN_S  # it had been running fine; restart quickly
            log.say(f"recorder exited with code {code}; restarting in {retry}s")
            time.sleep(retry)
            retry = min(retry * 2, RETRY_MAX_S)

        log.say(f"done for {end:%Y-%m-%d}")
        if args.once:
            return
        # Step past this window so next_window() moves on to the next day.
        while datetime.now(ET) < end:
            time.sleep(min(MAX_NAP_S, max(1, (end - datetime.now(ET)).total_seconds())))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("scheduler stopped", flush=True)
