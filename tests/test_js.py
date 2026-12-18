"""The page's JavaScript tests (tests/js/*.test.js) run under Node, so the
one `pytest` covers them and the build won't ship a failing one. Skipped
when Node isn't installed; by hand:  node --test "tests/js/*.test.js"
"""

import shutil
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node isn't installed")
class JavaScriptTests(unittest.TestCase):
    def test_node_tests_pass(self):
        # Named one by one: Node before 21 doesn't expand a pattern itself.
        files = sorted(str(f.relative_to(REPO)) for f in (REPO / "tests" / "js").glob("*.test.js"))
        self.assertTrue(files, "no tests/js/*.test.js")
        res = subprocess.run([NODE, "--test", *files], cwd=REPO, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout[-4000:] + res.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
