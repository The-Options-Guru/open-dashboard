"""stop_when_stdin_closes (record.py), in a real process: the dashboard
closes the recorder's stdin to stop it, and a recorder that stops on its own
(--until) with the watcher still reading must exit cleanly, not abort in
Python's shutdown (crash reports on the Mac at every stop, 2026-11-02).

    python -m unittest test_stdin_watch     (from inside recorder/)
"""

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

SCRIPT = """
import asyncio, sys
sys.path.insert(0, {here!r})
import record
async def main():
    stop = asyncio.Event()
    record.stop_when_stdin_closes(stop)
    try:
        await asyncio.wait_for(stop.wait(), {wait})
        print("stopped by stdin", flush=True)
    except asyncio.TimeoutError:
        print("finished on its own", flush=True)
asyncio.run(main())
"""


def run(wait, close_stdin):
    p = subprocess.Popen([sys.executable, "-c", SCRIPT.format(here=HERE, wait=wait)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         cwd=HERE)
    if close_stdin:
        p.stdin.close()
    out = p.stdout.read().decode(errors="replace")
    p.wait(timeout=30)
    if not close_stdin:
        p.stdin.close()
    return p.returncode, out


class StdinWatch(unittest.TestCase):
    def test_finishing_on_its_own_with_stdin_open_exits_cleanly(self):
        for _ in range(3):
            code, out = run(0.3, close_stdin=False)
            self.assertEqual(code, 0, out)
            self.assertIn("finished on its own", out)
            self.assertNotIn("Fatal Python error", out)

    def test_closing_stdin_stops_it(self):
        code, out = run(30, close_stdin=True)
        self.assertEqual(code, 0, out)
        self.assertIn("stopping: the dashboard asked", out)
        self.assertIn("stopped by stdin", out)


if __name__ == "__main__":
    unittest.main()
