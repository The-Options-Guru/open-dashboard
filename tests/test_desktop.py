"""Linux's menu entry (server/desktop.py)."""

import tempfile
import unittest
from pathlib import Path, PurePosixPath

from server import desktop


class EntryTest(unittest.TestCase):
    def test_written_once_rewritten_when_moved_and_removed(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"XDG_DATA_HOME": d}
            path = Path(d) / "applications" / "opendashboard.desktop"
            exe, icon = PurePosixPath("/home/u/.local/opt/OpenDashboard/OpenDashboard"), PurePosixPath("/i.png")
            self.assertTrue(desktop.install(exe, icon, env))
            text = path.read_text(encoding="utf-8")
            self.assertIn(f'Exec="{exe}"\n', text)
            self.assertIn("Icon=/i.png\n", text)
            self.assertIn("StartupWMClass=OpenDashboard\n", text)
            self.assertFalse(desktop.install(exe, icon, env))
            self.assertTrue(desktop.install(PurePosixPath("/elsewhere/OpenDashboard"), icon, env))
            self.assertIn('Exec="/elsewhere/OpenDashboard"\n', path.read_text(encoding="utf-8"))
            self.assertTrue(desktop.remove(env))
            self.assertFalse(path.exists())
            self.assertFalse(desktop.remove(env))

    def test_the_package_brings_its_own_entry(self):
        # Installed from the .deb (packaging/build.py deb()): none written, and
        # one left by an earlier tarball copy goes, so the menu shows one.
        with tempfile.TemporaryDirectory() as d:
            env = {"XDG_DATA_HOME": d}
            path = Path(d) / "applications" / "opendashboard.desktop"
            desktop.install(PurePosixPath("/home/u/.local/opt/OpenDashboard/OpenDashboard"), PurePosixPath("/i.png"), env)
            self.assertTrue(path.exists())
            self.assertFalse(desktop.install(PurePosixPath("/opt/open-dashboard/OpenDashboard"), PurePosixPath("/i.png"), env))
            self.assertFalse(path.exists())

    def test_a_path_with_spaces_and_quotes_is_quoted(self):
        self.assertIn('Exec="/my apps/a \\"b\\" \\$c/OpenDashboard"\n',
                      desktop.entry(PurePosixPath('/my apps/a "b" $c/OpenDashboard'), PurePosixPath("/i.png")))


if __name__ == "__main__":
    unittest.main()
