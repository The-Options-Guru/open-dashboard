"""What a user sends when asking for help (server/diagnostics.py): the
summary, the end of the log, nothing secret, and the startup line kept in
server.log.

    python -m unittest discover -s tests -t .
"""

import logging
import tempfile
import unittest
from pathlib import Path

from core.version import VERSION
from server import diagnostics
from server.__main__ import log_to_file


class FakeLicense:
    def __init__(self, status):
        self._status = status

    def status(self):
        return self._status


class FakeConnections:
    def describe(self):
        return {"connections": [{"id": "tradier", "connector": "tradier", "title": "Tradier",
                                 "capabilities": ["quotes"]}],
                "capabilities": {"quotes": "tradier"}}


class ScrubTest(unittest.TestCase):
    def test_secret_shaped_text_is_hidden(self):
        cases = {
            "Authorization: Bearer abc.DEF-123_x": "Bearer [hidden]",
            '{"refresh_token": "r-123", "x": 1}': '"refresh_token": "[hidden]"',
            "url?code=C0DE.123&state=s": "code=[hidden]&state=s",
            "client_secret=s3cr3t": "client_secret=[hidden]",
            "api_key: k1": "api_key: [hidden]",
            "token eyJhbGciOiJFZERTQSJ9.eyJzdWIiOjEyMzQ1Ng.c2lnbmF0dXJlLXZhbHVl end": "[hidden] end",
        }
        for text, want in cases.items():
            self.assertIn(want, diagnostics.scrub(text, home=""), text)

    def test_ordinary_text_is_kept(self):
        for text in ("recorder exited with code 3; restarting in 5s",
                     "Tradier /v1/markets/quotes failed (502): Bad Gateway",
                     "TOS RTD: thinkorswim stopped sending updates"):
            self.assertEqual(diagnostics.scrub(text, home=""), text)

    def test_the_user_name_in_paths_is_hidden(self):
        text = r"tape at C:\Users\someone\AppData\Local\OpenDashboard and c:/users/someone/x"
        got = diagnostics.scrub(text, home=r"C:\Users\someone")
        self.assertNotIn("someone", got)
        self.assertIn(r"%USERPROFILE%\AppData", got)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log = Path(self._tmp.name) / "logs" / "server.log"

    def test_summary_names_the_version_tier_and_connections(self):
        line = diagnostics.summary(FakeLicense({"tier": "free", "source": "none"}), FakeConnections())
        self.assertIn(f"Open Dashboard {VERSION}", line)
        self.assertIn("free (none)", line)
        self.assertIn("tradier=tradier", line)

    def test_report_has_the_end_of_the_log_scrubbed(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text("\n".join(f"line {i}" for i in range(500)) + "\nBearer sekrit\n", encoding="utf-8")
        text = diagnostics.report(FakeLicense({"tier": "premium", "source": "license", "since": 1}),
                                  FakeConnections(), self.log)
        self.assertIn("quotes: tradier", text)
        self.assertNotIn("line 299\n", text)
        self.assertIn("line 499", text)
        self.assertNotIn("sekrit", text)

    def test_report_has_the_recorders_latest_day(self):
        logs = Path(self._tmp.name) / "recorder" / "logs"
        logs.mkdir(parents=True)
        (logs / "2026-10-15.log").write_text("yesterday\n", encoding="utf-8")
        (logs / "2026-10-16.log").write_text(
            "\n".join(f"rec {i}" for i in range(100)) + "\n\n\n<title>429</title>\n", encoding="utf-8")
        text = diagnostics.report(FakeLicense({"tier": "free", "source": "none"}), FakeConnections(),
                                  self.log, logs)
        self.assertIn("recorder's", text)
        self.assertIn("rec 99", text)
        self.assertIn("<title>429</title>", text)
        self.assertNotIn("rec 30\n", text)
        self.assertNotIn("yesterday", text)

    def test_no_log_is_said_so(self):
        text = diagnostics.report(FakeLicense({"tier": "free", "source": "none"}), FakeConnections(), self.log)
        self.assertIn("No log at", text)


class LogFileTest(unittest.TestCase):
    def test_only_warnings_and_kept_lines_reach_the_file(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "logs" / "server.log"
            with mock.patch("server.__main__.PATHS", mock.Mock(server_log=path)):
                handler = log_to_file()
            try:
                log = logging.getLogger("open-dashboard")
                old = log.level
                log.setLevel(logging.INFO)
                log.info("ordinary chatter")
                log.info("started: here", extra={"keep": True})
                log.warning("something went wrong")
                log.setLevel(old)
                handler.flush()
                text = path.read_text(encoding="utf-8")
            finally:
                logging.getLogger().removeHandler(handler)
                handler.close()
        self.assertNotIn("ordinary chatter", text)
        self.assertIn("started: here", text)
        self.assertIn("something went wrong", text)

    def test_closing_mid_fetch_is_not_logged(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "logs" / "server.log"
            with mock.patch("server.__main__.PATHS", mock.Mock(server_log=path)):
                handler = log_to_file()
            try:
                log = logging.getLogger("open-dashboard")
                for e in (RuntimeError("cannot schedule new futures after interpreter shutdown"),
                          RuntimeError("a real fault")):
                    try:
                        raise e
                    except RuntimeError:
                        log.exception("GEX readings")
                handler.flush()
                text = path.read_text(encoding="utf-8")
            finally:
                logging.getLogger().removeHandler(handler)
                handler.close()
        self.assertNotIn("interpreter shutdown", text)
        self.assertIn("a real fault", text)
