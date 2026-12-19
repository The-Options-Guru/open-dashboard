"""Updating the installed app from inside it.

    GET  /api/updates            what's installed, what's available, and how
                                 far a download or install has got
    POST /api/updates/check      look for a newer version now
    PUT  /api/updates/auto       {enabled}: look by itself, at start and
                                 every few hours (on unless switched off)
    POST /api/updates/download   fetch the newer version's installer
    POST /api/updates/install    run it and close the app; it reopens updated

A release is an installer and a manifest, both files of a GitHub release
(GITHUB_RELEASES), the manifest added by packaging/release.py:

    GET <releases>/latest/download/OpenDashboard-update-<platform>.txt   the manifest
    GET <releases>/download/beta/OpenDashboard-update-<platform>.txt     the beta channel's
    GET <releases>/download/v<version>/<file>                           the installer

GitHub's "latest" is the newest published release that isn't a pre-release;
the beta channel's manifests sit on a pre-release tagged "beta". An update
service of the older kind (the license service's R2 bucket, where versions up
to 0.9.77 look) still works when settings.toml names it ([updates] url):

    GET <service>/update/<platform>/<channel>   the manifest
    GET <service>/update/<platform>/<file>      the installer

The manifest is `<payload>.<signature>`, both base64url, like a license
token: the payload is JSON, `{"v": 1, "platform", "version", "released",
"file", "size", "sha256", "notes"}`, signed with the release key
(packaging/make_release_key.py). That key lives on the developer's PC and
nowhere else, not at the service: the app installs only a file whose size
and SHA-256 a manifest signed by it names, so neither the service nor
anyone on the way can hand a member something else. Only a version newer
than the one running is ever offered, so an old manifest can't take anyone
back.

Nothing updates by itself. The app looks for a manifest shortly after it
starts and every few hours (asking sends nothing about the member or the
PC), says when there is a newer version, and downloads and installs only
when asked: closing the app stops the recorder.

On Windows the installer is run silently and told to wait for the app to
close and to start it again (packaging/installer.iss, /RELAUNCH). On a Mac a
small script (MAC_SCRIPT) does the same: once the app has closed it opens
the downloaded disk image, checks the new app's seal, puts it where the old
one was and opens it. On Linux LINUX_SCRIPT unpacks the tarball beside the
installed folder, checks the new app runs, swaps the folders and starts it.
A copy it can't replace (run from the disk image, from a folder macOS moved
it to, or one the member's account can't change) is told about the version
and given the download. A copy run from source never looks: it is updated
with git.

On a Mac this matters beyond the clicks: a disk image that Safari downloads
is marked as from the internet, so each new version needs "Open Anyway"
again; one the app downloads itself carries no such mark.

settings.toml, all optional:

    [updates]
    check = false       # never look
    channel = "beta"    # the builds published for testing first
    url = "https://..." # an update service of the older kind instead of GitHub

A copy installed from the Linux .deb (in /opt/open-dashboard, the system's)
can't replace itself: it is given the release's page, to pick the .deb.
"""

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from core import ed25519
from core.version import VERSION

log = logging.getLogger("open-dashboard")

# The release key's public half (packaging/make_release_key.py). Never
# change it: the installed apps would stop trusting every later release.
PUBLIC_KEY = bytes.fromhex("06fc0799fc09e3855cb28f70ca5dde8ddc79512a5351efbb96a14f47a4d7363a")

PLATFORM = "windows" if sys.platform == "win32" else "mac" if sys.platform == "darwin" else "linux"
# Where releases are published, and each platform's manifest's name on one.
GITHUB_RELEASES = "https://github.com/The-Options-Guru/open-dashboard/releases"
BETA_TAG = "beta"
PACKAGED = "/opt/open-dashboard/"   # the .deb's folder (packaging/build.py deb())


def manifest_name(platform: str) -> str:
    return f"OpenDashboard-update-{platform}.txt"
CHANNELS = ("latest", "beta")
MANIFEST_VERSION = 1
MANIFEST_MAX = 64_000          # bytes of manifest read
SIZE_MAX = 500_000_000         # no installer is near this
NOTES_MAX = 4000
FIRST_CHECK_S = 30             # after the app starts
CHECK_EVERY_S = 6 * 3600
TIMEOUT_S = 20
CHUNK = 256 * 1024

IDLE, DOWNLOADING, READY, INSTALLING, FAILED = "idle", "downloading", "ready", "installing", "failed"

_VERSION = re.compile(r"^[0-9]{1,5}(\.[0-9]{1,5}){1,3}$")
_FILE = re.compile(r"^OpenDashboard-[0-9A-Za-z._-]{1,80}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def version_key(version: str) -> tuple[int, ...]:
    """A version for comparing: "0.9.18" -> (0, 9, 18)."""
    return tuple(int(part) for part in version.split("."))


def read_manifest(text: str, public_key: bytes, platform: str) -> dict | None:
    """The manifest's fields when it is signed by `public_key`, for
    `platform` and well formed; else None."""
    if not isinstance(text, str) or text.count(".") != 1:
        return None
    body, sig = text.strip().split(".")
    try:
        if not ed25519.verify(public_key, body.encode("ascii"), _b64decode(sig)):
            return None
        m = json.loads(_b64decode(body))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(m, dict) or m.get("v") != MANIFEST_VERSION or m.get("platform") != platform:
        return None
    size = m.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= SIZE_MAX:
        return None
    for field, pattern in (("version", _VERSION), ("file", _FILE), ("sha256", _SHA256)):
        if not isinstance(m.get(field), str) or not pattern.match(m[field]):
            return None
    if ".." in m["file"]:
        return None
    for field in ("released", "notes"):
        if not isinstance(m.get(field, ""), str):
            return None
    return {"version": m["version"], "file": m["file"], "size": size, "sha256": m["sha256"],
            "released": m.get("released", "")[:10], "notes": m.get("notes", "")[:NOTES_MAX]}


def make_manifest(secret: bytes, fields: dict) -> str:
    """A signed manifest: for packaging/publish.py, and for tests."""
    body = _b64encode(json.dumps({"v": MANIFEST_VERSION, **fields}, separators=(",", ":")).encode())
    return body + "." + _b64encode(ed25519.sign(secret, body.encode("ascii")))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def run_installer(path: Path, log_file: Path) -> None:
    """Start the Windows installer so it outlives the app: no wizard, only
    its progress; it waits for the app to close and starts it again
    (packaging/installer.iss). Raises OSError when Windows won't run it.

    Smart App Control can let setup's first part start and block the rest
    (code 4551), which then stops at once, before writing its log: so it's
    given INSTALLER_SETTLE_S, and one that has already stopped counts as
    blocked. A working one is still running then, waiting for the app to
    close."""
    # Without the frozen app's own variables, so the app the installer starts
    # begins as it would from a double-click.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEI"))}
    proc = subprocess.Popen([str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH", f"/LOG={log_file}"],
                            env=env, cwd=str(path.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True,
                            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    installer_settled(proc)


INSTALLER_SETTLE_S = 5.0


def installer_settled(proc, wait_s: float = INSTALLER_SETTLE_S) -> None:
    """Raises OSError when the installer stopped within wait_s: it waits for
    the app to close, so it can't have finished."""
    try:
        code = proc.wait(timeout=wait_s)
    except subprocess.TimeoutExpired:
        return
    raise OSError(f"it stopped at once, code {code}; the computer may have blocked it")


MAC_APP = "Open Dashboard.app"   # its name in the disk image (packaging/build.py)

# Run by /bin/sh with: the app's process id, the disk image, the .app to
# replace. Whatever goes wrong, the app is opened again (the old one when the
# new one isn't in place), and it then says the update didn't install.
MAC_SCRIPT = r"""
pid="$1"; dmg="$2"; app="$3"
new="$app.new"; old="$app.old"
echo "$(date) installing $dmg over $app once process $pid has closed"
reopen() { open "$app"; exit "$1"; }
n=0
while kill -0 "$pid" 2>/dev/null; do
  n=$((n + 1))
  if [ "$n" -gt 240 ]; then echo "the app didn't close"; exit 1; fi
  sleep 0.5
done
mnt="$(mktemp -d /tmp/od-update.XXXXXX)" || reopen 1
hdiutil attach -nobrowse -readonly -noautoopen -mountpoint "$mnt" "$dmg" || { rmdir "$mnt"; reopen 1; }
rm -rf "$new"
ditto "$mnt/Open Dashboard.app" "$new"; copied=$?
hdiutil detach "$mnt" -quiet || hdiutil detach "$mnt" -force -quiet
rmdir "$mnt" 2>/dev/null
if [ "$copied" -ne 0 ]; then echo "couldn't copy the new app"; rm -rf "$new"; reopen 1; fi
if ! codesign --verify --deep --strict "$new"; then echo "the new app's seal is broken"; rm -rf "$new"; reopen 1; fi
rm -rf "$old"
if ! mv "$app" "$old"; then echo "couldn't move the old app aside"; rm -rf "$new"; reopen 1; fi
if ! mv "$new" "$app"; then echo "couldn't put the new app in place"; mv "$old" "$app"; reopen 1; fi
rm -rf "$old"
xattr -dr com.apple.quarantine "$app" 2>/dev/null
echo "$(date) installed"
reopen 0
"""


def mac_bundle(executable: str | None = None) -> Path | None:
    """The .app this Mac copy runs from, when it can replace it: not run
    from the disk image or from a copy macOS moved aside (App Translocation),
    and the account may change it and the folder it's in."""
    exe = Path(executable or sys.executable).resolve()
    if exe.parent.name != "MacOS" or len(exe.parents) < 4:
        return None
    app = exe.parents[2]
    from_image = len(app.parts) > 1 and app.parts[1] == "Volumes"
    if app.suffix != ".app" or from_image or "AppTranslocation" in app.parts:
        return None
    if not (os.access(app, os.W_OK) and os.access(app.parent, os.W_OK)):
        return None
    return app


def run_mac_install(path: Path, log_file: Path) -> None:
    """Start MAC_SCRIPT so it outlives the app. Raises OSError when it can't."""
    app = mac_bundle()
    if app is None:
        raise OSError("this copy of the app can't be replaced from inside it")
    script = path.parent / "install-mac.sh"
    script.write_text(MAC_SCRIPT, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEI"))}
    with open(log_file, "a", encoding="utf-8") as out:
        subprocess.Popen(["/bin/sh", str(script), str(os.getpid()), str(path), str(app)], env=env,
                         cwd="/", stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         close_fds=True, start_new_session=True)


LINUX_DIR = "OpenDashboard"   # the folder the tarball holds (packaging/build.py)

# Run by /bin/sh with: the app's process id, the tarball, the folder to
# replace. The new folder is unpacked beside the old one (same disk, so the
# swap is two renames) and must run (`record --help`, as packaging/build.py
# checks) before it goes in. Whatever goes wrong, the app is started again,
# the old one when the new one isn't in place, and it then says the update
# didn't install.
LINUX_SCRIPT = r"""
pid="$1"; tarball="$2"; dir="$3"
old="$dir.old"
echo "$(date) installing $tarball over $dir once process $pid has closed"
reopen() { cd "$dir" && setsid "$dir/OpenDashboard" </dev/null >/dev/null 2>&1 & exit "$1"; }
n=0
while kill -0 "$pid" 2>/dev/null; do
  n=$((n + 1))
  if [ "$n" -gt 240 ]; then echo "the app didn't close"; exit 1; fi
  sleep 0.5
done
tmp="$(mktemp -d "$dir.new.XXXXXX")" || reopen 1
if ! tar -xzf "$tarball" -C "$tmp"; then echo "couldn't unpack the new app"; rm -rf "$tmp"; reopen 1; fi
new="$tmp/OpenDashboard"
if ! "$new/OpenDashboard" record --help >/dev/null 2>&1; then
  echo "the new app doesn't run"; rm -rf "$tmp"; reopen 1
fi
rm -rf "$old"
if ! mv "$dir" "$old"; then echo "couldn't move the old app aside"; rm -rf "$tmp"; reopen 1; fi
if ! mv "$new" "$dir"; then echo "couldn't put the new app in place"; mv "$old" "$dir"; rm -rf "$tmp"; reopen 1; fi
rm -rf "$old" "$tmp"
echo "$(date) installed"
reopen 0
"""


def linux_folder(executable: str | None = None) -> Path | None:
    """The folder this Linux copy runs from, when it can replace it: the
    tarball's OpenDashboard folder, which the account may change, in a
    folder it may change too."""
    exe = Path(executable or sys.executable).resolve()
    folder = exe.parent
    if folder.name != LINUX_DIR or exe.name != "OpenDashboard":
        return None
    if not (os.access(folder, os.W_OK) and os.access(folder.parent, os.W_OK)):
        return None
    return folder


def run_linux_install(path: Path, log_file: Path) -> None:
    """Start LINUX_SCRIPT so it outlives the app. Raises OSError when it can't."""
    folder = linux_folder()
    if folder is None:
        raise OSError("this copy of the app can't be replaced from inside it")
    script = path.parent / "install-linux.sh"
    script.write_text(LINUX_SCRIPT, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEI"))}
    with open(log_file, "a", encoding="utf-8") as out:
        subprocess.Popen(["/bin/sh", str(script), str(os.getpid()), str(path), str(folder)], env=env,
                         cwd="/", stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         close_fds=True, start_new_session=True)


def can_replace(platform: str) -> bool:
    """Whether this frozen copy can install an update by itself."""
    return (platform == "windows" or (platform == "mac" and mac_bundle() is not None)
            or (platform == "linux" and linux_folder() is not None))


class Updates:
    """What's available, and the download and install of it."""

    def __init__(self, folder: Path, settings: dict, frozen: bool | None = None, get=None,
                 clock=time.time, version: str = VERSION, platform: str = PLATFORM,
                 public_key: bytes = PUBLIC_KEY, service_url: str | None = None,
                 launch=None, busy=lambda: False, log_file: Path | None = None, replaceable=can_replace,
                 releases: str | None = None, executable: str | None = None):
        cfg = settings.get("updates", {})
        cfg = cfg if isinstance(cfg, dict) else {}
        self.frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        # An update service of the older kind, when one is named; else GitHub.
        self.service = str(cfg.get("url") or service_url or "").rstrip("/")
        self.releases = str(releases or GITHUB_RELEASES).rstrip("/")
        self.url = self.service or self.releases
        self.enabled = bool(self.frozen and self.url and cfg.get("check", True))
        self.packaged = str(executable or sys.executable).replace("\\", "/").startswith(PACKAGED)
        self.channel = cfg.get("channel") if cfg.get("channel") in CHANNELS else CHANNELS[0]
        self.folder, self.version, self.platform, self.public_key = folder, version, platform, public_key
        self.log_file = log_file or folder / "install.log"
        if launch is None:
            launch = {"mac": run_mac_install, "linux": run_linux_install}.get(platform, run_installer)
        self.clock, self._get, self._launch, self._busy = clock, get, launch, busy
        self._replaceable = replaceable
        # Looking by itself, at start and every few hours: the About tab's
        # switch (auto.json), on unless switched off. "Check now" works either way.
        self.auto = True
        try:
            self.auto = json.loads((folder / "auto.json").read_text("utf-8")).get("auto") is not False
        except (OSError, ValueError, AttributeError):
            pass
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.available: dict | None = None
        self.checked_at: float | None = None
        self.problem = ""             # why the last look found nothing out
        self.phase, self.error, self.done = IDLE, "", 0
        self.failed: dict | None = None   # an install that didn't take: {version, file}
        self._settle()

    # -- what an earlier run left -------------------------------------------

    @property
    def _pending(self) -> Path:
        return self.folder / "pending.json"

    def _settle(self) -> None:
        """After a restart: the install that was started either took (this
        is that version) or didn't. Either way its files go."""
        try:
            pending = json.loads(self._pending.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pending = None
        if isinstance(pending, dict) and isinstance(pending.get("version"), str):
            if pending["version"] == self.version:
                log.info("updated to %s", self.version, extra={"keep": True})
            elif _VERSION.match(pending["version"]) and _FILE.match(str(pending.get("file"))):
                self.failed = {"version": pending["version"], "file": pending["file"]}
                log.warning("the update to %s didn't install: this is still %s (the installer's log: %s)",
                            pending["version"], self.version, self.log_file)
        if not self.folder.is_dir():
            return
        for f in self.folder.iterdir():
            # The installer's log stays, for when it didn't work.
            if f.is_file() and f != self.log_file:
                try:
                    f.unlink()
                except OSError:
                    pass

    # -- looking --------------------------------------------------------------

    def _manifest_url(self, channel: str | None = None) -> str:
        channel = channel or self.channel
        if self.service:
            return f"{self.service}/update/{self.platform}/{channel}"
        where = "latest/download" if channel == CHANNELS[0] else f"download/{BETA_TAG}"
        return f"{self.releases}/{where}/{manifest_name(self.platform)}"

    def _file_url(self, version: str, file: str) -> str:
        if self.service:
            return f"{self.service}/update/{self.platform}/{file}"
        return f"{self.releases}/download/v{version}/{file}"

    def _fetch(self, url: str, **kw):
        get = self._get
        if get is None:
            import requests
            get = requests.get
        return get(url, timeout=TIMEOUT_S, **kw)

    def check(self) -> None:
        """Ask the service for the manifest; never raises."""
        found, problem = None, ""
        try:
            res = self._fetch(self._manifest_url())
            if res.status_code == 404 and self.channel != CHANNELS[0] and not self.service:
                # No beta release on GitHub: a beta copy follows the regular
                # releases rather than hearing of none (it was stuck on 0.9.78).
                res = self._fetch(self._manifest_url(CHANNELS[0]))
            if res.status_code == 404:
                pass   # nothing published for this system
            elif res.status_code != 200:
                problem = f"the update service answered {res.status_code}"
            else:
                m = read_manifest(res.text[:MANIFEST_MAX], self.public_key, self.platform)
                if m is None:
                    problem = "the update service's answer isn't a release signed for this app"
                elif version_key(m["version"]) > version_key(self.version):
                    found = m
        except Exception as e:   # offline, or the service is down
            problem = f"couldn't reach the update service: {type(e).__name__}"
        if problem:
            log.warning("update check: %s", problem)
        with self._lock:
            self.checked_at, self.problem = self.clock(), problem
            if problem:
                return   # what was found before still stands
            if found != self.available and self.phase in (IDLE, READY, FAILED):
                self.available, self.phase, self.error, self.done = found, IDLE, "", 0
            if found and self.failed and found["version"] != self.failed["version"]:
                self.failed = None
        if found:
            log.info("version %s is available (this is %s)", found["version"], self.version, extra={"keep": True})

    def start(self) -> None:
        """Look in the background while the app runs."""
        if not self.enabled:
            return

        def run():
            wait = FIRST_CHECK_S
            while not self._stop.wait(wait):
                if self.auto:
                    self.check()
                wait = CHECK_EVERY_S
        threading.Thread(target=run, name="update-check", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def set_auto(self, on: bool) -> None:
        """Whether to look by itself (the About tab's switch)."""
        self.auto = bool(on)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "auto.json").write_text(json.dumps({"auto": self.auto}), "utf-8")

    # -- downloading ----------------------------------------------------------

    @property
    def can_install(self) -> bool:
        return self.frozen and self.platform in ("windows", "mac", "linux") and self._replaceable(self.platform)

    def download(self) -> str:
        """Start fetching the available version's installer: "" or why not."""
        with self._lock:
            if not self.available:
                return "There is no newer version to download."
            if not self.can_install:
                return "This copy can't install an update by itself."
            if self.phase in (DOWNLOADING, INSTALLING):
                return ""
            if self.phase == READY:
                return ""
            self.phase, self.error, self.done = DOWNLOADING, "", 0
            m = self.available
        threading.Thread(target=self._download, args=(m,), name="update-download", daemon=True).start()
        return ""

    def _download(self, m: dict) -> None:
        target, part = self.folder / m["file"], self.folder / (m["file"] + ".part")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            digest, done = hashlib.sha256(), 0
            res = self._fetch(self._file_url(m["version"], m["file"]), stream=True)
            if res.status_code != 200:
                raise ValueError(f"the update service answered {res.status_code}")
            with open(part, "wb") as f:
                for chunk in res.iter_content(CHUNK):
                    done += len(chunk)
                    if done > m["size"]:
                        raise ValueError("the download is larger than the release says")
                    digest.update(chunk)
                    f.write(chunk)
                    with self._lock:
                        self.done = done
                    if self._stop.is_set():
                        raise ValueError("the app is closing")
            if done != m["size"] or digest.hexdigest() != m["sha256"]:
                raise ValueError("the download doesn't match the release; try again")
            os.replace(part, target)
        except Exception as e:
            try:
                part.unlink()
            except OSError:
                pass
            why = str(e) if isinstance(e, ValueError) else f"the download stopped ({type(e).__name__})"
            log.warning("update download: %s", why)
            with self._lock:
                self.phase, self.error = FAILED, why[0].upper() + why[1:] + "."
            return
        with self._lock:
            if self.available == m:
                self.phase = READY

    # -- installing -----------------------------------------------------------

    def install(self) -> str:
        """Start the downloaded installer: "" (the caller then closes the
        app), or why not."""
        with self._lock:
            if self.phase != READY or not self.available:
                return "The update isn't downloaded yet."
            m = self.available
        path = self.folder / m["file"]
        try:
            # Again, at the last moment: it has sat in the user's folder since.
            if path.stat().st_size != m["size"] or file_sha256(path) != m["sha256"]:
                raise ValueError
        except (OSError, ValueError):
            with self._lock:
                self.phase, self.error = FAILED, "The downloaded update changed on disk. Download it again."
            return self.error
        try:
            self._pending.write_text(json.dumps({"version": m["version"], "file": m["file"], "from": self.version,
                                                 "at": int(self.clock())}), encoding="utf-8")
            self._launch(path, self.log_file)
        except OSError as e:
            try:
                self._pending.unlink()
            except OSError:
                pass
            log.warning("update install: the install wouldn't start: %s", e)
            why = (e.strerror or str(e) or type(e).__name__).rstrip(".")
            with self._lock:
                self.phase = FAILED
                self.error = (("Windows wouldn't start the installer (" + why + "). Download it and run it yourself.")
                              if self.platform == "windows" else
                              ("The update couldn't start (" + why + "). Download it and install it yourself."))
            return self.error
        log.info("installing %s; the app closes and reopens", m["version"], extra={"keep": True})
        with self._lock:
            self.phase = INSTALLING
        return ""

    # -- for the page ---------------------------------------------------------

    def _link(self, version: str, file: str) -> str:
        """Where the member downloads it by hand: the release's page for a
        .deb copy (to pick the .deb), else the installer itself."""
        if self.packaged and not self.service:
            return f"{self.releases}/tag/v{version}"
        return self._file_url(version, file)

    def status(self) -> dict:
        with self._lock:
            m, failed = self.available, self.failed
            return {
                "current": self.version, "enabled": self.enabled, "auto": self.auto,
                "canInstall": self.can_install,
                "checkedAt": self.checked_at, "problem": self.problem,
                "available": m and {"version": m["version"], "released": m["released"], "notes": m["notes"],
                                    "size": m["size"], "url": self._link(m["version"], m["file"])},
                "phase": self.phase, "done": self.done, "error": self.error,
                "failed": failed and {"version": failed["version"], "url": self._link(failed["version"], failed["file"])},
                "recording": bool(self._busy()),
            }


def make_router(updates: Updates, stop):
    """stop: stops the app (closes its window, or the server in the browser)."""
    from fastapi import APIRouter, Request
    from fastapi.responses import JSONResponse

    router = APIRouter()

    def answer(why: str):
        return JSONResponse({"error": why}, 409) if why else updates.status()

    @router.get("/api/updates")
    def status():
        return updates.status()

    @router.post("/api/updates/check")
    def check():
        if not updates.enabled:
            return answer("This copy doesn't look for updates.")
        updates.check()
        return updates.status()

    @router.put("/api/updates/auto")
    async def auto(request: Request):
        body = await request.json()
        updates.set_auto(isinstance(body, dict) and body.get("enabled") is True)
        return updates.status()

    @router.post("/api/updates/download")
    def download():
        return answer(updates.download())

    @router.post("/api/updates/install")
    def install():
        why = updates.install()
        if not why:
            # After this answer is sent, so the page can say what happens next.
            threading.Timer(1.0, stop).start()
        return answer(why)

    return router
