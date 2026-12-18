"""The first-run acknowledgement of the terms (server/about.py): asked once,
kept in the user folder, asked again when the wording changes, and only ever
given for the wording on screen.

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from starlette.requests import Request

from core.paths import Paths
from server import about

REPO = Path(__file__).resolve().parent.parent


def request(body):
    data = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                    "headers": [(b"content-type", b"application/json")]}, receive)


class AboutTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        app = Path(self._tmp.name) / "app"
        app.mkdir()
        (app / "LICENSE.md").write_text("# Terms\n\nAs is. No advice.\n", encoding="utf-8")
        self.paths = Paths(app, Path(self._tmp.name) / "user", Path(self._tmp.name) / "user" / "s.toml")
        routes = about.make_router(self.paths).routes
        self.route = {r.path: r.endpoint for r in routes}

    def get(self):
        return self.route["/api/about"]()

    def acknowledge(self, version):
        res = asyncio.run(self.route["/api/about/acknowledge"](request({"version": version})))
        return (res.status_code, json.loads(res.body)) if hasattr(res, "body") else (200, res)

    def test_first_run_is_not_acknowledged(self):
        page = self.get()
        self.assertFalse(page["acknowledged"])
        self.assertIn("As is. No advice.", page["license"])
        self.assertIsNone(page["acknowledgedAt"])

    def test_settings_are_listed_only_when_there_is_a_file(self):
        self.assertFalse(self.get()["where"]["settingsExists"])
        self.paths.settings.parent.mkdir(parents=True, exist_ok=True)
        self.paths.settings.write_text("[server]\n", encoding="utf-8")
        self.assertTrue(self.get()["where"]["settingsExists"])

    def test_acknowledging_is_remembered(self):
        status, page = self.acknowledge(self.get()["version"])
        self.assertEqual(status, 200)
        self.assertTrue(page["acknowledged"])
        self.assertTrue(self.paths.acknowledged.is_file())
        self.assertTrue(self.get()["acknowledged"])   # a later visit
        self.assertTrue(self.get()["acknowledgedAt"])

    def test_new_wording_is_asked_again(self):
        self.acknowledge(self.get()["version"])
        self.paths.license.write_text("# Terms\n\nNew terms.\n", encoding="utf-8")
        self.assertFalse(self.get()["acknowledged"])

    def test_only_the_wording_on_screen_can_be_acknowledged(self):
        old = self.get()["version"]
        self.paths.license.write_text("# Terms\n\nNew.\n", encoding="utf-8")
        status, res = self.acknowledge(old)
        self.assertEqual(status, 409)
        self.assertFalse(self.paths.acknowledged.exists())
        status, _ = self.acknowledge("")
        self.assertEqual(status, 409)

    def test_line_endings_dont_change_the_version(self):
        v = self.get()["version"]
        self.paths.license.write_bytes(b"# Terms\r\n\r\nAs is. No advice.\r\n")
        self.assertEqual(self.get()["version"], v)

    def test_the_real_terms_are_there(self):
        text, version = about.terms(Paths(REPO, REPO, REPO / "s.toml"))
        for words in ("Open Dashboard terms", "as is", "not liable", "financial advice",
                      "can't place", "providers' terms", "GNU General Public License"):
            self.assertIn(words, text)
        self.assertEqual(len(version), 16)

    def test_the_wording_names_no_file_a_member_cant_find(self):
        # Installed, these sit in the program's own folder: the texts point to
        # the About tab instead (THIRD-PARTY-NOTICES.txt is shown there).
        text, _ = about.terms(Paths(REPO, REPO, REPO / "s.toml"))
        for name in ("LICENSE.md", "THIRD-PARTY-NOTICES.txt", "settings.toml"):
            self.assertNotIn(name, text)

    def test_the_notices_are_served_when_the_build_wrote_them(self):
        self.assertEqual(self.route["/api/about/notices"]().status_code, 404)
        self.paths.notices.write_text("pkg 1.0\nMIT\n", encoding="utf-8")
        self.assertEqual(self.route["/api/about/notices"]().body, b"pkg 1.0\nMIT\n")


if __name__ == "__main__":
    unittest.main()
