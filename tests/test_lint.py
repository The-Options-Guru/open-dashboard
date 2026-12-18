"""The code passes ruff (ruff.toml: unused names, undefined names, syntax).
Skipped when ruff isn't installed:  pip install ruff
"""

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


@unittest.skipUnless(importlib.util.find_spec("ruff"), "ruff isn't installed")
class LintTest(unittest.TestCase):
    def test_ruff_passes(self):
        res = subprocess.run([sys.executable, "-m", "ruff", "check", "."], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stdout[-4000:] + res.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
