"""record.py refuses to record twice from one connection on one machine
(lock_tape), so the dashboard's recorder job and a scheduler.py left running
can't both write the same tape. No network.

    python -m unittest test_lock     (from inside recorder/)
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from record import lock_tape

PROBE = ("import sys; from pathlib import Path; from record import lock_tape; "
         "sys.exit(0 if lock_tape(Path(sys.argv[1])) else 3)")


def other_process_can_lock(db_path):
    return subprocess.run([sys.executable, "-c", PROBE, str(db_path)],
                          cwd=Path(__file__).parent).returncode == 0


class Lock(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "tape-tradier.sqlite"

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_second_process_is_refused_until_the_first_lets_go(self):
        held = lock_tape(self.db)
        self.assertIsNotNone(held)
        self.assertFalse(other_process_can_lock(self.db))
        # Another connection's tape is a different lock.
        self.assertTrue(other_process_can_lock(self.db.with_name("tape-tastytrade.sqlite")))
        held.close()
        self.assertTrue(other_process_can_lock(self.db))


if __name__ == "__main__":
    unittest.main()
