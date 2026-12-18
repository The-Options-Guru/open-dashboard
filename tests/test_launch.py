"""Starting the app: the recorder's command from source and frozen, and a
second start finding the first (server/__main__.py)."""

import http.server
import json
import socket
import sys
import threading
import unittest
from pathlib import Path

from server.__main__ import already_running
from server.recorder_job import recorder_command


class RecorderCommandTest(unittest.TestCase):
    def test_from_source_python_runs_the_script(self):
        root = Path("C:/app")
        self.assertEqual(recorder_command(root, frozen=False),
                         [sys.executable, "-u", str(root / "recorder" / "record.py")])

    def test_frozen_the_app_runs_it(self):
        # No Python to run a script with: the exe's record mode (packaging/launch.py).
        self.assertEqual(recorder_command(Path("C:/app"), frozen=True), [sys.executable, "record"])

    def test_a_free_copy_records_one_named_symbol(self):
        import importlib.util   # "packaging" is also a library's name: load the file
        spec = importlib.util.spec_from_file_location(
            "od_launch", Path(__file__).resolve().parent.parent / "packaging" / "launch.py")
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
        free_list_fits = launch.free_list_fits
        self.assertTrue(free_list_fits(["--combos", "SPX:SPXW", "--all-combos", "SPX:SPXW"]))
        self.assertTrue(free_list_fits(["--combos", "SPX:SPXW", "--all-combos", ""]))
        self.assertFalse(free_list_fits(["--combos", "SPX:SPXW,IWM", "--all-combos", ""]))
        self.assertFalse(free_list_fits(["--combos", "SPX:SPXW", "--all-combos", "IWM"]))
        self.assertFalse(free_list_fits(["--until", "16:05"]), "the saved list may be longer")
        self.assertFalse(free_list_fits(["--combos"]))


def serve(body: bytes):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class AlreadyRunningTest(unittest.TestCase):
    def check(self, server):
        port = server.server_address[1]
        try:
            return already_running("127.0.0.1", port, f"http://127.0.0.1:{port}/")
        finally:
            server.shutdown()
            server.server_close()

    def test_nothing_on_the_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertFalse(already_running("127.0.0.1", port, f"http://127.0.0.1:{port}/"))

    def test_open_dashboard_on_the_port(self):
        self.assertTrue(self.check(serve(json.dumps({"license": "..."}).encode())))

    def test_something_else_on_the_port_is_a_message(self):
        for body in (b'{"other": 1}', b"<html></html>", b"[]"):
            with self.subTest(body=body), self.assertRaises(SystemExit) as e:
                self.check(serve(body))
            self.assertIn("in use by another program", str(e.exception.code))


if __name__ == "__main__":
    unittest.main()
