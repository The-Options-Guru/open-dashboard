"""Removing the user's keys and data (server/forget.py): the About tab asks
for it in so many words, the app stops, and the removing waits for it to.

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import subprocess
import sys
import time
import unittest
from unittest import mock

from starlette.requests import Request

from server import forget


def request(body):
    data = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                    "headers": [(b"content-type", b"application/json")]}, receive)


class RouteTest(unittest.TestCase):
    def setUp(self):
        self.started, self.stopped = [], []
        router = forget.make_router(lambda: self.stopped.append(1), start=lambda: self.started.append(1))
        self.route = next(r.endpoint for r in router.routes if r.path == "/api/about/forget")

    def call(self, body):
        res = asyncio.run(self.route(request(body)))
        return (getattr(res, "status_code", 200), json.loads(res.body) if hasattr(res, "body") else res)

    def test_nothing_happens_without_the_word(self):
        for body in ({}, {"confirm": "yes"}, [], None):
            self.assertEqual(self.call(body)[0], 400)
        time.sleep(1.2)
        self.assertEqual((self.started, self.stopped), ([], []))

    def test_asked_it_starts_the_removing_and_stops_the_app(self):
        self.assertEqual(self.call({"confirm": "remove"}), (200, {"ok": True}))
        self.assertEqual(self.started, [1])
        time.sleep(1.2)   # after the answer is sent
        self.assertEqual(self.stopped, [1])

    def test_when_the_removing_cant_start_the_app_keeps_running(self):
        def fails():
            raise OSError("blocked")
        router = forget.make_router(lambda: self.stopped.append(1), start=fails)
        self.route = router.routes[0].endpoint
        status, body = self.call({"confirm": "remove"})
        self.assertEqual(status, 500)
        self.assertIn("blocked", body["error"])
        time.sleep(1.2)
        self.assertEqual(self.stopped, [])


class CommandTest(unittest.TestCase):
    def test_frozen_the_app_does_it_from_source_this_module(self):
        self.assertEqual(forget.command(42, frozen=True), [sys.executable, "forget", "--after", "42"])
        self.assertEqual(forget.command(42, frozen=False),
                         [sys.executable, "-m", "server.forget", "--after", "42"])

    def test_waits_for_the_app_to_exit(self):
        done = subprocess.Popen([sys.executable, "-c", "pass"])
        done.wait()
        self.assertTrue(forget.wait_for_exit(done.pid, 5))
        running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertFalse(forget.wait_for_exit(running.pid, 0.3))
        finally:
            running.kill()
            running.wait()


class ForgetTest(unittest.TestCase):
    def test_from_source_the_repo_folder_is_left(self):
        # From source the user folder is the repo: keys only, never the folder.
        with mock.patch("connectors.saved.forget", return_value=2) as removed, \
                mock.patch("builtins.print") as said:
            forget.forget()
        removed.assert_called_once()
        lines = [c.args[0] for c in said.call_args_list]
        self.assertEqual(lines[0], "removed the keys of 2 saved connection(s)")
        self.assertIn("not the usual folder", lines[1])


if __name__ == "__main__":
    unittest.main()
