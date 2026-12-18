"""The recorder's tape files on disk: how big they are, and keeping them from
growing forever.

The recorder keeps every print it hears in recorder/data/tape-<connection>.sqlite
(recorder/store.py), roughly 200-300 MB a trading day for each connection
(0.9-1.6 million prints at ~200 bytes, measured 2026-10-12 to 10-15), and
nothing else ever deletes from it. So:

- **Automatically**, the oldest days go once they're older than `keepDays`
  (the Recorder tab's setting, kept in data/tape-cleanup.json; 90 by
  default, 0 for forever). The Flow tab's charts don't need the tape for
  that long: the dashboard keeps its own 30 days of them (server/tape.py),
  and the recorder never uploads more than 29 days back (recorder/pusher.py),
  which is why no choice is shorter than 30 days.
- **By hand**, the Recorder tab deletes a tape's days older than a choice,
  or the whole tape.

A tape is only touched while no recorder holds it: cleaning takes the same
lock record.py takes (tape-<id>.lock), so a recorder starting meanwhile
finds it held and the recorder job retries in a minute, and a tape being
recorded is skipped (automatically) or refused (by hand) until it's free,
after the day's recording. Deleting rows leaves the file its size, its free
pages reused by later days; a delete that frees a large share of it is
followed by a VACUUM, which gives the space back to the disk.

Old recorder logs (recorder/logs/YYYY-MM-DD.log) go after `keepDays` too.
"""

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from core.recording import ET

log = logging.getLogger("open-dashboard")

KEEP_CHOICES = (30, 90, 180, 365, 0)   # days; 0 is forever
DEFAULT_KEEP_DAYS = 90
VACUUM_SHARE = 0.25          # compact once this share of the file is free pages
FIRST_CHECK_S = 120          # after the dashboard starts
CHECK_EVERY_S = 6 * 3600


def _lock(path: Path):
    """record.py's lock beside the tape: the open lock file, or None when a
    recorder holds it."""
    f = open(path.with_suffix(".lock"), "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _unlock(f) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    f.close()


def _size(path: Path) -> int:
    """The tape's bytes on disk, with its WAL."""
    total = 0
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def _day(ms: int | None) -> str | None:
    return datetime.fromtimestamp(ms / 1000, ET).strftime("%Y-%m-%d") if ms else None


def _span(path: Path) -> tuple[int | None, int | None]:
    """The first and last recorded moment, epoch ms, from the small sessions
    table (the prints themselves have no index on time alone)."""
    try:
        db = sqlite3.connect(path, timeout=2)
        try:
            return db.execute("SELECT MIN(started_ms), MAX(COALESCE(ended_ms, started_ms)) "
                              "FROM sessions").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None, None


def _cutoff_ms(days: int, now: float) -> int:
    """The start (ET) of the day `days` days before today: rows before it go."""
    today = datetime.fromtimestamp(now, ET).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((today - timedelta(days=days)).timestamp() * 1000)


class CleanupSettings:
    """{keepDays}, saved as the user sets it."""

    def __init__(self, path: Path):
        self.path = path
        self.keep_days = DEFAULT_KEEP_DAYS
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("keepDays") in KEEP_CHOICES:
                self.keep_days = saved["keepDays"]
        except (OSError, ValueError):
            pass

    def set_keep_days(self, days) -> None:
        """Raises ValueError."""
        if isinstance(days, bool) or days not in KEEP_CHOICES:
            raise ValueError("keepDays must be one of " + ", ".join(map(str, KEEP_CHOICES)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"keepDays": days}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        self.keep_days = days


class TapeFiles:
    """The tapes in `folder`, the recorder's logs in `logs`, and cleaning them."""

    def __init__(self, folder: Path, logs: Path, settings: CleanupSettings, clock=time.time):
        self.folder = folder
        self.logs = logs
        self.settings = settings
        self.clock = clock
        self._busy = threading.Lock()   # one clean at a time
        self._thread = None
        self._stop = threading.Event()

    def _path(self, connection: str) -> Path:
        """Raises ValueError for a connection with no tape here."""
        path = self.folder / f"tape-{connection}.sqlite"
        if not connection or "/" in connection or "\\" in connection or not path.exists():
            raise ValueError(f"no tape for {connection!r}")
        return path

    def tapes(self) -> list[dict]:
        """Each tape: its connection, size, first and last recorded day, and
        whether a recorder has it now."""
        out = []
        for path in sorted(self.folder.glob("tape-*.sqlite")):
            first, last = _span(path)
            lock = _lock(path)
            if lock is not None:
                _unlock(lock)
            out.append({"connection": path.stem[len("tape-"):], "bytes": _size(path),
                        "firstDay": _day(first), "lastDay": _day(last), "recording": lock is None})
        return out

    def status(self) -> dict:
        tapes = self.tapes()
        return {"keepDays": self.settings.keep_days, "choices": list(KEEP_CHOICES),
                "tapes": tapes, "totalBytes": sum(t["bytes"] for t in tapes)}

    # -- deleting ---------------------------------------------------------------

    def _delete_before(self, path: Path, cutoff_ms: int, vacuum_share: float) -> int:
        """Rows recorded before `cutoff_ms` go; the file is compacted when
        that freed `vacuum_share` of it. The caller holds the tape's lock.
        Returns the bytes given back to the disk."""
        before = _size(path)
        cutoff_day = datetime.fromtimestamp(cutoff_ms / 1000, ET).strftime("%Y-%m-%d")
        db = sqlite3.connect(path, timeout=30)
        try:
            with db:
                for sql, arg in (("DELETE FROM prints WHERE ts_ms < ?", cutoff_ms),
                                 ("DELETE FROM stock_prints WHERE ts_ms < ?", cutoff_ms),
                                 ("DELETE FROM spot WHERE sec_ms < ?", cutoff_ms),
                                 ("DELETE FROM sessions WHERE started_ms < ?", cutoff_ms),
                                 ("DELETE FROM open_interest WHERE trade_date < ?", cutoff_day)):
                    try:
                        db.execute(sql, (arg,))
                    except sqlite3.OperationalError as e:   # a tape from before that table
                        if "no such table" not in str(e):
                            raise
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            if pages and free / pages >= vacuum_share:
                db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            db.close()
        return max(0, before - _size(path))

    def delete_older(self, connection: str, days: int) -> int:
        """By hand: `connection`'s tape keeps only its last `days` days.
        Returns the bytes freed. Raises ValueError."""
        if isinstance(days, bool) or days not in KEEP_CHOICES or days == 0:
            raise ValueError("days must be one of " + ", ".join(str(d) for d in KEEP_CHOICES if d))
        path = self._path(connection)
        with self._busy:
            lock = _lock(path)
            if lock is None:
                raise ValueError(f"{connection}'s tape is being recorded; try again after today's recording")
            try:
                # By hand, any freed space goes back to the disk at once.
                return self._delete_before(path, _cutoff_ms(days, self.clock()), vacuum_share=0.0)
            finally:
                _unlock(lock)

    def delete_all(self, connection: str) -> int:
        """By hand: `connection`'s whole tape, file and all. Returns the bytes
        freed. Raises ValueError."""
        path = self._path(connection)
        with self._busy:
            lock = _lock(path)
            if lock is None:
                raise ValueError(f"{connection}'s tape is being recorded; try again after today's recording")
            try:
                freed = _size(path)
                for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
                    try:
                        p.unlink()
                    except FileNotFoundError:
                        pass
                log.info("deleted %s's tape (%d MB)", connection, freed // 1_000_000)
                return freed
            finally:
                _unlock(lock)

    # -- automatically ----------------------------------------------------------

    def clean(self) -> int:
        """Apply keepDays to every tape no recorder holds, and to the
        recorder's logs. Returns the bytes freed."""
        days = self.settings.keep_days
        if not days:
            return 0
        now = self.clock()
        cutoff = _cutoff_ms(days, now)
        freed = 0
        with self._busy:
            for path in sorted(self.folder.glob("tape-*.sqlite")):
                first, _ = _span(path)
                if first is not None and first >= cutoff:
                    continue   # nothing that old
                lock = _lock(path)
                if lock is None:
                    continue   # being recorded: next time
                try:
                    freed += self._delete_before(path, cutoff, VACUUM_SHARE)
                except sqlite3.Error as e:
                    log.warning("couldn't clean %s: %s", path.name, e)
                finally:
                    _unlock(lock)
            oldest_log = datetime.fromtimestamp(cutoff / 1000, ET).strftime("%Y-%m-%d")
            for p in self.logs.glob("????-??-??.log"):
                if p.stem < oldest_log:
                    try:
                        freed += p.stat().st_size
                        p.unlink()
                    except OSError:
                        pass
        if freed >= 1_000_000:
            log.info("tape cleanup: kept %d days, freed %d MB", days, freed // 1_000_000)
        return freed

    def clean_soon(self) -> None:
        """clean() in the background, now."""
        def run():
            try:
                self.clean()
            except Exception:
                log.exception("tape cleanup")
        threading.Thread(target=run, name="tape-cleanup-now", daemon=True).start()

    def start(self) -> None:
        def run():
            if self._stop.wait(FIRST_CHECK_S):
                return
            while True:
                try:
                    self.clean()
                except Exception:   # never take the dashboard down over a cleanup
                    log.exception("tape cleanup")
                if self._stop.wait(CHECK_EVERY_S):
                    return
        self._thread = threading.Thread(target=run, name="tape-cleanup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
