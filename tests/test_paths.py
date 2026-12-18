"""Where files live (core/paths.py), and reading settings.toml
(server/config.py): from source everything stays in the repo folder; frozen,
the user's files go to their own folder and the program's stay in the bundle.

    python -m unittest discover -s tests -t .
"""

import functools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.paths import Paths, _user_folder, locate
from server import config

REPO = Path(__file__).resolve().parent.parent

# The Windows rule, wherever the tests run; the Mac's has its own test below.
on_windows = mock.patch("core.paths._user_folder", functools.partial(_user_folder, platform="win32"))


class LocateTest(unittest.TestCase):
    def test_from_source_everything_is_the_repo(self):
        p = locate({}, frozen=False)
        self.assertEqual(p.app, REPO)
        self.assertEqual(p.user, REPO)
        self.assertEqual(p.settings, REPO / "config" / "settings.toml")
        self.assertEqual(p.database, REPO / "data" / "open-dashboard.db")
        self.assertEqual(p.recording, REPO / "data" / "recording.json")
        self.assertEqual(p.tape, REPO / "recorder" / "data")
        self.assertEqual(p.recorder_logs, REPO / "recorder" / "logs")
        self.assertEqual(p.server_log, REPO / "logs" / "server.log")
        self.assertTrue(p.example_settings.is_file())
        self.assertTrue(p.license.is_file())
        self.assertTrue((p.web / "index.html").is_file())
        self.assertTrue((p.recorder / "record.py").is_file())
        self.assertTrue(p.modules.is_dir())

    @on_windows
    def test_frozen_user_files_go_to_local_app_data(self):
        p = locate({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, frozen=True)
        user = Path(r"C:\Users\u\AppData\Local") / "OpenDashboard"
        self.assertEqual(p.user, user)
        self.assertEqual(p.settings, user / "config" / "settings.toml")
        self.assertEqual(p.database, user / "data" / "open-dashboard.db")
        self.assertEqual(p.tape, user / "recorder" / "data")
        # The program's own files stay with the program.
        self.assertEqual(p.app, REPO)
        self.assertEqual(p.web, REPO / "web")

    @on_windows
    def test_frozen_without_local_app_data(self):
        self.assertEqual(locate({}, frozen=True).user, Path.home() / ".open-dashboard")

    def test_on_a_mac_user_files_go_to_application_support(self):
        self.assertEqual(_user_folder({}, platform="darwin"),
                         Path.home() / "Library" / "Application Support" / "OpenDashboard")

    def test_on_linux_user_files_go_to_the_xdg_data_folder(self):
        self.assertEqual(_user_folder({}, platform="linux"), Path.home() / ".local" / "share" / "OpenDashboard")
        self.assertEqual(_user_folder({"XDG_DATA_HOME": "/data/u"}, platform="linux"),
                         Path("/data/u") / "OpenDashboard")
        self.assertEqual(_user_folder({"LOCALAPPDATA": r"C:\x"}, platform="win32"), Path(r"C:\x") / "OpenDashboard")

    @on_windows
    def test_nothing_the_user_makes_is_under_the_program(self):
        p = locate({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}, frozen=True)
        for written in (p.settings, p.connections, p.acknowledged, p.database, p.recording, p.tape, p.recorder_logs,
                        p.server_log):
            self.assertFalse(written.is_relative_to(p.app), written)

    def test_home_moves_the_user_folder(self):
        for frozen in (False, True):
            p = locate({"OPEN_DASHBOARD_HOME": r"D:\od", "LOCALAPPDATA": r"C:\x"}, frozen=frozen)
            self.assertEqual(p.user, Path(r"D:\od"))
            self.assertEqual(p.database, Path(r"D:\od") / "data" / "open-dashboard.db")

    def test_settings_can_move_alone(self):
        p = locate({"OPEN_DASHBOARD_SETTINGS": r"D:\s.toml"}, frozen=False)
        self.assertEqual(p.settings, Path(r"D:\s.toml"))
        self.assertEqual(p.user, REPO)


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.paths = Paths(REPO, self.dir, self.dir / "settings.toml")
        patcher = mock.patch.object(config, "PATHS", self.paths)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, data: bytes):
        self.paths.settings.write_bytes(data)

    def test_reads_settings(self):
        self.write(b'[server]\nport = 9000\n')
        self.assertEqual(config.load_settings(), {"server": {"port": 9000}})

    def test_a_byte_order_mark_is_fine(self):
        self.write(b'\xef\xbb\xbf[server]\nport = 9000\n')
        self.assertEqual(config.load_settings(), {"server": {"port": 9000}})

    def test_no_settings_is_no_connections(self):
        self.assertEqual(config.load_settings(), {})

    def test_bad_settings_are_a_message_not_a_traceback(self):
        for bad in (b'[server\nport = 1\n', b'port = "\xff"\n'):
            self.write(bad)
            with self.assertRaises(SystemExit) as e:
                config.load_settings()
            self.assertIn(f"Can't read {self.paths.settings}", str(e.exception.code))


if __name__ == "__main__":
    unittest.main()
