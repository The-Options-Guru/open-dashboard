"""Updating from inside the app (server/updates.py): only a release signed
with the release key, for this system and newer than this version, is
offered; only a download that matches it is run; and the app says so when
an install didn't take.

    python -m unittest discover -s tests -t .
"""

import hashlib
import json
import tempfile
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

from core import ed25519
from server import updates

SECRET = bytes(range(32))            # a made-up release key
PUBLIC = ed25519.public_key(SECRET)
INSTALLER = b"MZ, the installer's bytes " * 1000
NAME = "OpenDashboard-0.9.18-setup.exe"


def fields(**changes) -> dict:
    out = {"platform": "windows", "version": "0.9.18", "released": "2026-11-15", "file": NAME,
           "size": len(INSTALLER), "sha256": hashlib.sha256(INSTALLER).hexdigest(), "notes": "- Updates"}
    out.update(changes)
    return out


class Response:
    def __init__(self, status_code=200, text="", body=b""):
        self.status_code, self.text, self.body = status_code, text, body

    def iter_content(self, size):
        for i in range(0, len(self.body), 4096):
            yield self.body[i:i + 4096]


class Service:
    """The license service's /update routes, faked."""

    def __init__(self, manifest=None, body=INSTALLER):
        self.files = {"latest": manifest if manifest is not None else updates.make_manifest(SECRET, fields())}
        self.body, self.asked, self.down = body, [], False

    def get(self, url, timeout=None, stream=False):
        self.asked.append(url)
        if self.down:
            raise ConnectionError("offline")
        name = url.rsplit("/", 1)[1]
        if name in (NAME, "OpenDashboard-0.9.18-mac.dmg", "OpenDashboard-0.9.18-linux-x86_64.tar.gz"):
            return Response(body=self.body)
        if name in self.files:
            return Response(text=self.files[name])
        return Response(404)


class GitHubTest(unittest.TestCase):
    """Releases on GitHub (server/updates.py GITHUB_RELEASES): the manifest
    from the latest release, or the beta pre-release, the installer from its
    version's release."""

    REL = "https://github.example/o/r/releases"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.asked = []
        self.manifest = updates.make_manifest(SECRET, fields())

    def get(self, url, timeout=None, stream=False):
        self.asked.append(url)
        if url == f"{self.REL}/latest/download/OpenDashboard-update-windows.txt" and self.manifest:
            return Response(text=self.manifest)
        if url == f"{self.REL}/download/beta/OpenDashboard-update-windows.txt":
            return Response(text=updates.make_manifest(SECRET, fields(version="0.9.19")))
        if url == f"{self.REL}/download/v0.9.18/{NAME}":
            return Response(body=INSTALLER)
        return Response(404)

    def make(self, settings=None, **kw):
        return updates.Updates(Path(self._tmp.name) / "u", settings or {}, frozen=True, get=self.get,
                               public_key=PUBLIC, version="0.9.17", platform="windows",
                               launch=lambda path, log: None, releases=self.REL, **kw)

    def test_the_latest_release_and_its_installer(self):
        u = self.make()
        u.check()
        s = u.status()
        self.assertEqual(s["available"]["version"], "0.9.18")
        self.assertEqual(s["available"]["url"], f"{self.REL}/download/v0.9.18/{NAME}")
        self.assertEqual(u.download(), "")
        began = time.monotonic()
        while u.status()["phase"] == updates.DOWNLOADING and time.monotonic() - began < 10:
            time.sleep(0.01)
        self.assertEqual(u.status()["phase"], updates.READY)
        self.assertEqual(self.asked[-1], f"{self.REL}/download/v0.9.18/{NAME}")

    def test_the_beta_channel_reads_the_beta_pre_release(self):
        u = self.make({"updates": {"channel": "beta"}})
        u.check()
        self.assertEqual(u.status()["available"]["version"], "0.9.19")

    def test_a_beta_copy_with_no_beta_release_follows_the_regular_ones(self):
        self.get_beta = self.get
        def no_beta(url, timeout=None, stream=False):
            if "/download/beta/" in url:
                self.asked.append(url)
                return Response(404)
            return self.get_beta(url, timeout, stream)
        u = updates.Updates(Path(self._tmp.name) / "b", {"updates": {"channel": "beta"}}, frozen=True, get=no_beta,
                            public_key=PUBLIC, version="0.9.17", platform="windows",
                            launch=lambda path, log: None, releases=self.REL)
        u.check()
        self.assertEqual(u.status()["available"]["version"], "0.9.18")
        self.assertEqual(self.asked[-2:], [f"{self.REL}/download/beta/OpenDashboard-update-windows.txt",
                                           f"{self.REL}/latest/download/OpenDashboard-update-windows.txt"])

    def test_nothing_published_yet_is_no_problem(self):
        self.manifest = None   # a private repository, or no release yet: 404
        u = self.make()
        u.check()
        self.assertEqual((u.status()["available"], u.status()["problem"]), (None, ""))

    def test_a_deb_copy_is_sent_to_the_release_page(self):
        u = self.make(executable="/opt/open-dashboard/OpenDashboard")
        u.check()
        self.assertEqual(u.status()["available"]["url"], f"{self.REL}/tag/v0.9.18")

    def test_an_older_kind_of_service_named_in_settings_still_works(self):
        u = self.make({"updates": {"url": "https://service.example/"}})
        u.check()
        self.assertEqual(self.asked, ["https://service.example/update/windows/latest"])

    def test_the_default_is_this_projects_releases(self):
        self.assertEqual(updates.GITHUB_RELEASES, "https://github.com/The-Options-Guru/open-dashboard/releases")
        u = updates.Updates(Path(self._tmp.name) / "d", {}, frozen=True, get=self.get, public_key=PUBLIC)
        self.assertEqual(u._manifest_url(), updates.GITHUB_RELEASES + "/latest/download/" +
                         updates.manifest_name(updates.PLATFORM))


class ManifestTest(unittest.TestCase):
    def read(self, text, platform="windows"):
        return updates.read_manifest(text, PUBLIC, platform)

    def test_a_signed_manifest_reads_back(self):
        m = self.read(updates.make_manifest(SECRET, fields()))
        self.assertEqual((m["version"], m["file"], m["size"], m["notes"]), ("0.9.18", NAME, len(INSTALLER), "- Updates"))

    def test_another_key_or_a_changed_manifest_is_refused(self):
        self.assertIsNone(self.read(updates.make_manifest(bytes(32), fields())))
        body, sig = updates.make_manifest(SECRET, fields()).split(".")
        other = updates.make_manifest(SECRET, fields(version="9.9.9")).split(".")[0]
        self.assertIsNone(self.read(other + "." + sig))
        for junk in ("", "nonsense", body, body + ".", "a.b.c", None, body + "." + "A" * 86):
            self.assertIsNone(self.read(junk), junk)

    def test_another_systems_manifest_is_refused(self):
        self.assertIsNone(self.read(updates.make_manifest(SECRET, fields()), "linux"))

    def test_a_signed_manifest_must_still_be_well_formed(self):
        for bad in (fields(version="newest"), fields(version="1"), fields(file="../../evil.exe"),
                    fields(file="setup.exe"), fields(file="OpenDashboard-a/b.exe"), fields(file="OpenDashboard-..exe"),
                    fields(size=0), fields(size="12"), fields(size=True), fields(size=10 ** 12),
                    fields(sha256="abc"), fields(sha256="G" * 64), fields(notes=5), fields(v=2)):
            self.assertIsNone(self.read(updates.make_manifest(SECRET, bad)), bad)

    def test_versions_compare_as_numbers(self):
        self.assertGreater(updates.version_key("0.9.18"), updates.version_key("0.9.9"))
        self.assertGreater(updates.version_key("0.10.0"), updates.version_key("0.9.99"))


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "updates"
        self.service = Service()
        self.launched = []

    def make(self, settings=None, launch=None, **kw):
        kw.setdefault("frozen", True)
        kw.setdefault("version", "0.9.17")
        kw.setdefault("platform", "windows")
        return updates.Updates(self.folder, settings or {}, get=self.service.get, public_key=PUBLIC,
                               service_url="https://service.example",
                               launch=launch or (lambda path, log: self.launched.append(path)), **kw)

    def downloaded(self, u):
        self.assertEqual(u.download(), "")
        began = time.monotonic()
        while u.status()["phase"] == updates.DOWNLOADING and time.monotonic() - began < 10:
            time.sleep(0.01)
        return u.status()

    def test_a_newer_version_is_offered(self):
        u = self.make()
        u.check()
        s = u.status()
        self.assertEqual(s["available"]["version"], "0.9.18")
        self.assertEqual(s["available"]["url"], "https://service.example/update/windows/" + NAME)
        self.assertEqual(self.service.asked, ["https://service.example/update/windows/latest"])
        self.assertEqual((s["phase"], s["problem"], s["current"]), ("idle", "", "0.9.17"))

    def test_looking_by_itself_can_be_switched_off_and_stays_off(self):
        # The privacy note's off switch (PRIVACY.md, the About tab).
        u = self.make()
        self.assertTrue(u.status()["auto"])
        u.set_auto(False)
        self.assertFalse(self.make().status()["auto"], "kept across a restart")
        with mock.patch.object(updates, "FIRST_CHECK_S", 0.01), mock.patch.object(updates, "CHECK_EVERY_S", 0.01):
            u.start()
            time.sleep(0.1)
            u.stop()
        self.assertEqual(self.service.asked, [], "never looked by itself")
        u.check()   # Check now still works
        self.assertEqual(len(self.service.asked), 1)
        u.set_auto(True)
        self.assertTrue(self.make().status()["auto"])

    def test_the_same_or_an_older_version_is_not(self):
        for version in ("0.9.18", "0.9.19", "1.0"):
            u = self.make(version=version)
            u.check()
            self.assertIsNone(u.status()["available"], version)
            self.assertEqual(u.download(), "There is no newer version to download.")

    def test_nothing_published_is_not_a_problem(self):
        self.service.files = {}
        u = self.make()
        u.check()
        self.assertEqual((u.status()["available"], u.status()["problem"]), (None, ""))

    def test_a_manifest_that_isnt_ours_is_a_problem_and_offers_nothing(self):
        self.service.files["latest"] = updates.make_manifest(bytes(32), fields())
        u = self.make()
        u.check()
        self.assertIsNone(u.status()["available"])
        self.assertIn("signed", u.status()["problem"])

    def test_offline_keeps_what_was_found(self):
        u = self.make()
        u.check()
        self.service.down = True
        u.check()
        s = u.status()
        self.assertEqual(s["available"]["version"], "0.9.18")
        self.assertIn("couldn't reach", s["problem"])

    def test_the_beta_channel_is_asked_only_when_set(self):
        self.service.files["beta"] = updates.make_manifest(SECRET, fields(version="0.9.19"))
        u = self.make({"updates": {"channel": "beta"}})
        u.check()
        self.assertEqual(u.status()["available"]["version"], "0.9.19")
        other = self.make({"updates": {"channel": "../secret"}})
        self.assertEqual(other.channel, "latest")

    def test_a_source_copy_and_one_told_not_to_never_look(self):
        self.assertFalse(self.make(frozen=False).enabled)
        self.assertFalse(self.make({"updates": {"check": False}}).enabled)
        self.assertTrue(self.make().enabled)
        u = self.make(frozen=False)
        u.start()
        self.assertEqual(self.service.asked, [])

    def test_download_then_install_runs_the_installer(self):
        u = self.make()
        u.check()
        self.assertEqual(u.install(), "The update isn't downloaded yet.")
        s = self.downloaded(u)
        self.assertEqual((s["phase"], s["done"], s["error"]), ("ready", len(INSTALLER), ""))
        self.assertEqual((self.folder / NAME).read_bytes(), INSTALLER)
        self.assertEqual(u.install(), "")
        self.assertEqual(self.launched, [self.folder / NAME])
        self.assertEqual(u.status()["phase"], "installing")
        self.assertEqual(json.loads((self.folder / "pending.json").read_text())["version"], "0.9.18")

    def test_a_download_that_doesnt_match_is_never_run(self):
        for body in (INSTALLER[:-1], INSTALLER + b"x", INSTALLER[:-1] + b"!", b""):
            self.service.body = body
            u = self.make()
            u.check()
            s = self.downloaded(u)
            self.assertEqual(s["phase"], "failed", len(body))
            self.assertTrue(s["error"])
            self.assertEqual(u.install(), "The update isn't downloaded yet.")
            self.assertFalse((self.folder / NAME).exists())
            self.assertFalse((self.folder / (NAME + ".part")).exists())
        self.assertEqual(self.launched, [])

    def test_a_download_changed_on_disk_is_never_run(self):
        u = self.make()
        u.check()
        self.downloaded(u)
        (self.folder / NAME).write_bytes(INSTALLER[:-1] + b"!")
        self.assertIn("changed on disk", u.install())
        self.assertEqual(self.launched, [])
        self.assertEqual(u.status()["phase"], "failed")

    def test_an_installer_windows_wont_start_leaves_the_app_running(self):
        def blocked(path, log):
            raise OSError(4551, "An Application Control policy has blocked this file")
        u = self.make(launch=blocked)
        u.check()
        self.downloaded(u)
        why = u.install()
        self.assertIn("An Application Control policy has blocked this file", why)
        self.assertEqual(u.status()["phase"], "failed")
        self.assertFalse((self.folder / "pending.json").exists())

    def test_a_linux_copy_that_can_replace_itself_installs_by_itself(self):
        self.service.files["latest"] = updates.make_manifest(
            SECRET, fields(platform="linux", file="OpenDashboard-0.9.18-linux-x86_64.tar.gz"))
        u = self.make(platform="linux", replaceable=lambda platform: True)
        u.check()
        self.assertTrue(u.status()["canInstall"])
        self.downloaded(u)
        self.assertEqual(u.install(), "")
        self.assertEqual(self.launched, [self.folder / "OpenDashboard-0.9.18-linux-x86_64.tar.gz"])

    def test_a_copy_that_cant_replace_itself_doesnt_install_by_itself(self):
        self.service.files["latest"] = updates.make_manifest(
            SECRET, fields(platform="linux", file="OpenDashboard-0.9.18-linux-x86_64.tar.gz"))
        u = self.make(platform="linux")
        u.check()
        s = u.status()
        self.assertEqual((s["available"]["version"], s["canInstall"]), ("0.9.18", False))
        self.assertEqual(u.download(), "This copy can't install an update by itself.")

    def test_a_mac_copy_that_can_replace_itself_installs_by_itself(self):
        self.service.files["latest"] = updates.make_manifest(
            SECRET, fields(platform="mac", file="OpenDashboard-0.9.18-mac.dmg"))
        u = self.make(platform="mac", replaceable=lambda platform: True)
        u.check()
        self.assertTrue(u.status()["canInstall"])
        self.downloaded(u)
        self.assertEqual(u.install(), "")
        self.assertEqual(self.launched, [self.folder / "OpenDashboard-0.9.18-mac.dmg"])

    def test_a_mac_copy_that_cant_is_given_the_download(self):
        self.service.files["latest"] = updates.make_manifest(
            SECRET, fields(platform="mac", file="OpenDashboard-0.9.18-mac.dmg"))
        u = self.make(platform="mac", replaceable=lambda platform: False)
        u.check()
        self.assertFalse(u.status()["canInstall"])
        self.assertEqual(u.download(), "This copy can't install an update by itself.")

    def test_a_mac_install_that_cant_start_says_so_without_naming_windows(self):
        def refused(path, log):
            raise OSError("this copy of the app can't be replaced from inside it")
        self.service.files["latest"] = updates.make_manifest(
            SECRET, fields(platform="mac", file="OpenDashboard-0.9.18-mac.dmg"))
        u = self.make(platform="mac", replaceable=lambda platform: True, launch=refused)
        u.check()
        self.downloaded(u)
        why = u.install()
        self.assertIn("can't be replaced", why)
        self.assertNotIn("Windows", why)
        self.assertFalse((self.folder / "pending.json").exists())

    def test_each_system_has_its_own_way_to_install(self):
        self.assertIs(updates.Updates(self.folder, {}, platform="mac")._launch, updates.run_mac_install)
        self.assertIs(updates.Updates(self.folder, {}, platform="windows")._launch, updates.run_installer)
        self.assertIs(updates.Updates(self.folder, {}, platform="linux")._launch, updates.run_linux_install)

    def test_which_linux_copies_can_replace_themselves(self):
        root = Path(self._tmp.name)
        exe = root / "opt" / "OpenDashboard" / "OpenDashboard"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
        self.assertEqual(updates.linux_folder(str(exe)), exe.parent.resolve())
        other = root / "elsewhere" / "OpenDashboard"
        other.parent.mkdir()
        other.write_text("")
        self.assertIsNone(updates.linux_folder(str(other)))   # not the tarball's folder

    def test_which_mac_copies_can_replace_themselves(self):
        root = Path(self._tmp.name)

        def app_in(*folders):
            exe = root.joinpath(*folders, "Open Dashboard.app", "Contents", "MacOS", "OpenDashboard")
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            return exe

        installed = app_in("Applications")
        self.assertEqual(updates.mac_bundle(str(installed)), installed.parents[2].resolve())
        self.assertIsNone(updates.mac_bundle(str(app_in("private", "AppTranslocation", "X", "d"))))
        loose = root / "OpenDashboard"
        loose.write_bytes(b"")
        self.assertIsNone(updates.mac_bundle(str(loose)))
        self.assertIsNone(updates.mac_bundle("/Volumes/Open Dashboard/Open Dashboard.app/Contents/MacOS/OpenDashboard"))

    def test_the_mac_script_puts_back_the_old_app_whatever_fails(self):
        script = updates.MAC_SCRIPT
        # Every way out after the wait opens the app again.
        self.assertEqual(script.count("exit"), 2)   # reopen()'s, and "the app didn't close"
        for step in ("hdiutil attach", "ditto", "codesign --verify", 'mv "$app" "$old"', 'mv "$new" "$app"'):
            self.assertIn(step, script)
        self.assertIn('mv "$old" "$app"; reopen 1', script)

    def test_after_the_restart_the_new_version_clears_up(self):
        u = self.make()
        u.check()
        self.downloaded(u)
        u.install()
        (self.folder / "install.log").write_text("the installer's log")
        after = self.make(version="0.9.18")
        self.assertIsNone(after.status()["failed"])
        self.assertEqual(sorted(f.name for f in self.folder.iterdir()), ["install.log"])

    def test_after_the_restart_the_old_version_says_it_didnt_install(self):
        u = self.make()
        u.check()
        self.downloaded(u)
        u.install()
        after = self.make()   # still 0.9.17
        s = after.status()
        self.assertEqual(s["failed"], {"version": "0.9.18", "url": "https://service.example/update/windows/" + NAME})
        self.assertFalse((self.folder / "pending.json").exists())
        # Said once: the next start is back to offering it.
        self.assertIsNone(self.make().status()["failed"])

    def test_the_page_is_told_when_the_recorder_is_running(self):
        self.assertTrue(self.make(busy=lambda: 1234).status()["recording"])
        self.assertFalse(self.make().status()["recording"])


class InstallerSettledTest(unittest.TestCase):
    """Smart App Control can block setup's second part: setup then stops at
    once (seen 2026-11-16, exit 1), and the app must stay open."""

    def test_an_installer_that_stopped_at_once_counts_as_blocked(self):
        import subprocess
        import sys
        proc = subprocess.Popen([sys.executable, "-c", "raise SystemExit(1)"])
        with self.assertRaises(OSError) as e:
            updates.installer_settled(proc, wait_s=10)
        self.assertIn("code 1", str(e.exception))

    def test_an_installer_still_running_is_left_to_work(self):
        import subprocess
        import sys
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
        try:
            updates.installer_settled(proc, wait_s=0.3)   # no error
        finally:
            proc.kill()
            proc.wait()

    def test_a_blocked_installer_leaves_the_app_open_and_says_so(self):
        def blocked(path, log):
            raise OSError("it stopped at once, code 1; the computer may have blocked it")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            u = updates.Updates(folder, {}, frozen=True, platform="windows", launch=blocked)
            data = b"setup"
            u.available = {"version": "9.9.9", "file": "OpenDashboard-9.9.9-setup.exe", "size": len(data),
                           "sha256": hashlib.sha256(data).hexdigest(), "released": "", "notes": ""}
            (folder / u.available["file"]).write_bytes(data)
            u.phase = updates.READY
            why = u.install()
            self.assertIn("may have blocked it", why)
            self.assertEqual(u.phase, updates.FAILED)
            self.assertFalse((folder / "pending.json").exists())


@unittest.skipUnless(sys.platform.startswith("linux"), "LINUX_SCRIPT is Linux's: it restarts the app with setsid, which a Mac lacks")
class LinuxScriptTest(unittest.TestCase):
    """LINUX_SCRIPT for real, on a fake app: a shell script named like the
    app that answers `record --help` and notes when it's started."""

    APP = '#!/bin/sh\nif [ "$1" = record ]; then exit {code}; fi\necho {name} >> "{started}"\n'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.started = self.root / "started.txt"
        self.dir = self.root / "opt" / "OpenDashboard"
        self.make_app(self.dir, "old", 0)

    def tearDown(self):
        self._tmp.cleanup()

    def make_app(self, folder, name, code):
        folder.mkdir(parents=True)
        exe = folder / "OpenDashboard"
        exe.write_text(self.APP.format(code=code, name=name, started=self.started))
        exe.chmod(0o755)
        (folder / f"{name}.txt").write_text(name)

    def tarball(self, name, code):
        import tarfile
        src = self.root / "src" / name / "OpenDashboard"
        self.make_app(src, name, code)
        path = self.root / f"{name}.tar.gz"
        with tarfile.open(path, "w:gz") as t:
            t.add(src, arcname="OpenDashboard")
        return path

    def run_script(self, tarball):
        import subprocess
        script = self.root / "install.sh"
        script.write_text(updates.LINUX_SCRIPT)
        gone = subprocess.Popen(["true"])
        gone.wait()   # a process id that has closed
        out = subprocess.run(["/bin/sh", str(script), str(gone.pid), str(tarball), str(self.dir)],
                             capture_output=True, text=True, timeout=60)
        for _ in range(100):   # the app is started in the background
            if self.started.exists():
                break
            time.sleep(0.05)
        return out

    def test_a_working_new_app_replaces_the_old_and_starts(self):
        out = self.run_script(self.tarball("new", 0))
        self.assertIn("installed", out.stdout)
        self.assertTrue((self.dir / "new.txt").exists())
        self.assertFalse((self.dir / "old.txt").exists())
        self.assertEqual(self.started.read_text().split(), ["new"])
        self.assertEqual(sorted(p.name for p in self.dir.parent.iterdir()), ["OpenDashboard"])

    def test_a_new_app_that_doesnt_run_leaves_the_old_one_and_starts_it(self):
        out = self.run_script(self.tarball("new", 1))
        self.assertIn("doesn't run", out.stdout)
        self.assertTrue((self.dir / "old.txt").exists())
        self.assertEqual(self.started.read_text().split(), ["old"])
        self.assertEqual(sorted(p.name for p in self.dir.parent.iterdir()), ["OpenDashboard"])

    def test_a_broken_tarball_leaves_the_old_one_and_starts_it(self):
        bad = self.root / "bad.tar.gz"
        bad.write_bytes(b"not a tarball")
        out = self.run_script(bad)
        self.assertIn("couldn't unpack", out.stdout)
        self.assertTrue((self.dir / "old.txt").exists())
        self.assertEqual(self.started.read_text().split(), ["old"])


class RouteTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.service, self.stopped, self.launched = Service(), [], []
        self.updates = updates.Updates(Path(self._tmp.name), {}, frozen=True, get=self.service.get,
                                       public_key=PUBLIC, service_url="https://service.example", version="0.9.17",
                                       platform="windows", launch=lambda path, log: self.launched.append(path))
        routes = updates.make_router(self.updates, lambda: self.stopped.append(1)).routes
        self.route = {r.path: r.endpoint for r in routes}

    def call(self, path):
        res = self.route[path]()
        return (res.status_code, json.loads(res.body)) if hasattr(res, "body") else (200, res)

    def test_installing_closes_the_app_only_once_the_installer_started(self):
        self.assertEqual(self.call("/api/updates/install")[0], 409)
        self.assertEqual(self.call("/api/updates/download")[0], 409)
        self.assertEqual(self.call("/api/updates/check")[1]["available"]["version"], "0.9.18")
        self.assertEqual(self.call("/api/updates/download")[0], 200)
        began = time.monotonic()
        while self.call("/api/updates")[1]["phase"] == "downloading" and time.monotonic() - began < 10:
            time.sleep(0.01)
        time.sleep(1.2)
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.call("/api/updates/install"), (200, self.updates.status()))
        self.assertEqual(len(self.launched), 1)
        time.sleep(1.2)   # after the answer is sent
        self.assertEqual(self.stopped, [1])


if __name__ == "__main__":
    unittest.main()
