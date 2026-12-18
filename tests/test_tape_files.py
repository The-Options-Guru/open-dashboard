"""The recorder's tape on disk (server/tape_files.py): old days go after the
kept number of days, by hand or automatically, a tape being recorded is
never touched, and the space comes back to the disk. Uses tapes made with
the recorder's own schema (recorder/store.py) in a temporary folder.

    python -m unittest discover -s tests -t .
"""

import importlib.util
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.recording import ET
from server import tape_files
from server.tape_files import CleanupSettings, TapeFiles

_spec = importlib.util.spec_from_file_location(
    "recorder_store", Path(__file__).resolve().parent.parent / "recorder" / "store.py")
recorder_store = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recorder_store)

NOW = datetime(2026, 10, 16, 12, 0, tzinfo=ET).timestamp()
DAY_MS = 86_400_000


def ms(days_ago: int) -> int:
    """Noon ET, `days_ago` days before NOW."""
    return int(NOW * 1000) - days_ago * DAY_MS


def make_tape(path: Path, days_ago: list[int], prints_per_day: int = 200) -> None:
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = WAL")
    recorder_store.migrate(db)
    for d in days_ago:
        t = ms(d)
        day = datetime.fromtimestamp(t / 1000, ET).strftime("%Y-%m-%d")
        db.execute("INSERT INTO sessions (started_ms, ended_ms, expiration, symbols) VALUES (?, ?, ?, 1)",
                   (t, t + 3_600_000, day))
        db.executemany(
            "INSERT INTO prints (symbol, ts_ms, price, size, bid, ask, expiration, right, strike, exch, "
            "side, rx_ms) VALUES (?, ?, 1.0, 1, 0.9, 1.1, ?, 'C', 6000, 'X', 'buy', ?)",
            [(f"SPXW{i:06d}", t + i, day, t + i) for i in range(prints_per_day)])
        db.execute("INSERT INTO spot VALUES ('SPX', ?, 6000, 1)", (t,))
        db.execute("INSERT INTO open_interest VALUES (?, 'SPXW1', ?, 10, ?)", (day, day, t))
    db.commit()
    db.close()


def days_in(path: Path) -> list[str]:
    db = sqlite3.connect(path)
    try:
        return [r[0] for r in db.execute("SELECT DISTINCT expiration FROM prints ORDER BY 1")]
    finally:
        db.close()


class TapeFilesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.folder, self.logs = root / "data", root / "logs"
        self.folder.mkdir()
        self.logs.mkdir()
        self.settings = CleanupSettings(root / "tape-cleanup.json")
        self.files = TapeFiles(self.folder, self.logs, self.settings, clock=lambda: NOW)
        self.tape = self.folder / "tape-tradier.sqlite"
        make_tape(self.tape, [200, 120, 95, 40, 1])

    def hold(self, path: Path):
        """A recorder recording onto `path`."""
        lock = tape_files._lock(path)
        self.assertIsNotNone(lock)
        self.addCleanup(tape_files._unlock, lock)
        return lock

    def test_keeps_90_days_by_default_and_remembers_a_choice(self):
        self.assertEqual(self.settings.keep_days, 90)
        self.settings.set_keep_days(30)
        self.assertEqual(CleanupSettings(self.settings.path).keep_days, 30)
        for bad in (7, "90", True, None):
            with self.assertRaises(ValueError):
                self.settings.set_keep_days(bad)

    def test_status_lists_each_tape(self):
        (t,) = self.files.status()["tapes"]
        self.assertEqual(t["connection"], "tradier")
        self.assertGreater(t["bytes"], 0)
        self.assertFalse(t["recording"])
        self.assertEqual((t["firstDay"], t["lastDay"]),
                         (datetime.fromtimestamp(ms(200) / 1000, ET).strftime("%Y-%m-%d"),
                          datetime.fromtimestamp(ms(1) / 1000, ET).strftime("%Y-%m-%d")))

    def test_automatic_cleanup_drops_days_older_than_kept(self):
        self.files.clean()
        self.assertEqual(len(days_in(self.tape)), 2)   # 40 and 1 days ago
        db = sqlite3.connect(self.tape)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 2)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM spot").fetchone()[0], 2)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM open_interest").fetchone()[0], 2)
        db.close()

    def test_forever_keeps_everything(self):
        self.settings.set_keep_days(0)
        self.files.clean()
        self.assertEqual(len(days_in(self.tape)), 5)

    def test_a_tape_being_recorded_is_left_alone(self):
        self.hold(self.tape)
        self.files.clean()
        self.assertEqual(len(days_in(self.tape)), 5)
        self.assertTrue(self.files.status()["tapes"][0]["recording"])
        with self.assertRaisesRegex(ValueError, "being recorded"):
            self.files.delete_older("tradier", 30)
        with self.assertRaisesRegex(ValueError, "being recorded"):
            self.files.delete_all("tradier")
        self.assertTrue(self.tape.exists())

    def test_deleting_by_hand_gives_the_space_back(self):
        make_tape(self.folder / "tape-big.sqlite", [100, 50, 2], prints_per_day=20_000)
        before = self.files.status()["tapes"][0]["bytes"]
        freed = self.files.delete_older("big", 30)
        self.assertEqual(len(days_in(self.folder / "tape-big.sqlite")), 1)
        self.assertGreater(freed, 0)
        self.assertLess(self.files.status()["tapes"][0]["bytes"], before)

    def test_deleting_everything_removes_the_file(self):
        self.assertGreater(self.files.delete_all("tradier"), 0)
        self.assertFalse(self.tape.exists())
        self.assertEqual(self.files.status()["tapes"], [])

    def test_only_real_tapes_and_choices(self):
        for name in ("nobody", "../tradier", ""):
            with self.assertRaises(ValueError):
                self.files.delete_all(name)
        for days in (0, 7, "30"):
            with self.assertRaises(ValueError):
                self.files.delete_older("tradier", days)

    def test_old_recorder_logs_go_too(self):
        old = self.logs / f"{datetime.fromtimestamp(ms(120) / 1000, ET):%Y-%m-%d}.log"
        new = self.logs / f"{datetime.fromtimestamp(ms(3) / 1000, ET):%Y-%m-%d}.log"
        other = self.logs / "notes.txt"
        for p in (old, new, other):
            p.write_text("x", encoding="utf-8")
        self.files.clean()
        self.assertEqual((old.exists(), new.exists(), other.exists()), (False, True, True))


if __name__ == "__main__":
    unittest.main()
