"""Build the app:  python packaging/build.py

On Windows, a Mac or Linux, for that system: none can build another's.
Makes build/venv (the pinned dependencies and PyInstaller, apart from any
Python the developer uses), freezes the app into build/dist/OpenDashboard/
(build/dist/Open Dashboard.app on a Mac), then checks it: the exe is started against an empty user folder and must
serve every tab (locked but the free ones: no license there), open in its own window and stop when that's closed, run its
recorder mode, and write nothing into the bundle.

    --no-check   skip the check
    --check      only check an existing build
    --no-test    skip the tests (they run first, with the developer's Python; a
                 failing suite doesn't ship)
    --installer  then make the installer, build/installer/OpenDashboard-<version>-Windows-Setup.exe
                 (packaging/installer.iss; needs Inno Setup 6:
                 winget install JRSoftware.InnoSetup). On a Mac a disk image instead,
                 build/installer/OpenDashboard-<version>-Mac-Apple-Silicon.dmg, to drag the app
                 to Applications from; updating is replacing the app, and the
                 user's folder stays. On Linux a tarball of the folder,
                 build/installer/OpenDashboard-<version>-Linux-Other.tar.gz,
                 and a .deb to double-click (needs dpkg-deb),
                 build/installer/OpenDashboard-<version>-Linux-Ubuntu-Mint.deb

Run with the Python the app should ship with (3.11 is what it's tested on; on a
Mac, python.org's, not the system's). A Mac installs requirements-lock-mac.txt,
made on a Mac: the Windows lock has no pyobjc, which the window needs there.
Linux installs requirements-lock-linux.txt (PyGObject for the window) with
the system's Python 3.12: docs/linux-build.md.
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / "build"
VENV = BUILD / "venv"
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
if MAC:
    DIST = BUILD / "dist" / "Open Dashboard.app"
    EXE = DIST / "Contents" / "MacOS" / "OpenDashboard"
    BUNDLED = DIST / "Contents" / "Frameworks"   # sys._MEIPASS; data files are linked in from Resources
    LOCK = REPO / "requirements-lock-mac.txt"
    PYTHON = VENV / "bin" / "python"
elif LINUX:
    DIST = BUILD / "dist" / "OpenDashboard"
    EXE = DIST / "OpenDashboard"
    BUNDLED = DIST / "_internal"
    LOCK = REPO / "requirements-lock-linux.txt"
    PYTHON = VENV / "bin" / "python"
else:
    DIST = BUILD / "dist" / "OpenDashboard"
    EXE = DIST / "OpenDashboard.exe"
    BUNDLED = DIST / "_internal"
    LOCK = REPO / "requirements-lock.txt"
    PYTHON = VENV / "Scripts" / "python.exe"
# Every connector, and the keys it can't be built without.
CONNECTORS = {"tradier": ["token"], "tastytrade": ["client_secret", "refresh_token"],
              "openrouter": ["api_key"], "tos_rtd": [], "schwab": ["app_key", "app_secret"],
              "sec_edgar": ["contact"], "free_delayed": [], "finnhub": ["api_key"], "ibkr": [],
              "ollama": ["model"], "google_ai": ["api_key"],
              "anthropic": ["api_key"], "openai": ["api_key"],
              "massive": ["api_key"], "polymarket": [], "fred": ["api_key"], "cboe": []}
# Those that run on this system (Connector.platforms): TOS RTD is Windows only.
BUILT = [n for n in CONNECTORS if not (sys.platform != "win32" and n == "tos_rtd")]


def run(*cmd, **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def tests() -> None:
    """The test suite, with the Python running this script: tests/ and the
    recorder's, as a developer runs them."""
    print("Running the tests")
    run(sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=REPO)


def build() -> None:
    if not LOCK.exists():
        sys.exit(f"no {LOCK.name}: on a Mac or Linux, pip install -r requirements.txt in a fresh venv, "
                 f"test the app, then pip freeze > {LOCK.name}")
    py = PYTHON
    if not py.exists():
        run(sys.executable, "-m", "venv", VENV)
    # The lock lists every package, so it goes in as it is (--no-deps: see its
    # header), and numpy, which nothing needs, is taken out of an older venv.
    run(py, "-m", "pip", "install", "--disable-pip-version-check", "-q", "--no-deps",
        "-r", LOCK)
    run(py, "-m", "pip", "uninstall", "--disable-pip-version-check", "-q", "-y", "numpy")
    run(py, "-m", "pip", "install", "--disable-pip-version-check", "-q",
        "-r", REPO / "packaging" / "requirements-build.txt")
    # The bundled packages' licenses, from the build's own Python (packaging/notices.py).
    run(py, REPO / "packaging" / "notices.py", BUILD / "THIRD-PARTY-NOTICES.txt")
    if MAC:
        mac_icon()
    run(py, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
        "--distpath", BUILD / "dist", "--workpath", BUILD / "work",
        REPO / "packaging" / "OpenDashboard.spec")
    files = [f for f in DIST.rglob("*") if f.is_file()]
    print(f"built {EXE.relative_to(REPO)}: {len(files)} files, "
          f"{sum(f.stat().st_size for f in files) / 1e6:.0f} MB")


def mac_icon() -> None:
    """build/OpenDashboard.icns for the .app, from web/favicon.svg with the
    Mac's own sips and iconutil: the .ico stops at 48 px. A Mac icon's art is
    824 px of its 1024, the rest transparent, so it sits with the others in
    the Dock."""
    work = BUILD / "icon"
    shutil.rmtree(work, ignore_errors=True)
    iconset = work / "OpenDashboard.iconset"
    iconset.mkdir(parents=True)
    art = work / "art.png"
    run("sips", "-s", "format", "png", "-Z", "824", REPO / "web" / "favicon.svg", "--out", art, stdout=subprocess.DEVNULL)
    run("sips", "-p", "1024", "1024", art, "--out", work / "1024.png", stdout=subprocess.DEVNULL)
    for size in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            run("sips", "-z", size * scale, size * scale, work / "1024.png",
                "--out", iconset / f"icon_{size}x{size}{suffix}.png", stdout=subprocess.DEVNULL)
    run("iconutil", "-c", "icns", iconset, "-o", BUILD / "OpenDashboard.icns")


def iscc() -> Path:
    """Inno Setup's compiler, where winget or its own installer puts it."""
    found = shutil.which("ISCC")
    if found:
        return Path(found)
    for var, folder in (("LOCALAPPDATA", "Programs"), ("ProgramFiles(x86)", ""), ("ProgramFiles", "")):
        if os.environ.get(var):
            exe = Path(os.environ[var]) / folder / "Inno Setup 6" / "ISCC.exe"
            if exe.exists():
                return exe
    sys.exit("Inno Setup 6 isn't installed: winget install JRSoftware.InnoSetup")


def version() -> str:
    sys.path.insert(0, str(REPO))
    from core.version import VERSION
    return VERSION


def installer() -> None:
    if MAC:
        return disk_image()
    if LINUX:
        tarball()
        return deb()
    run(iscc(), "/Q", f"/DAppVersion={version()}", REPO / "packaging" / "installer.iss")
    out = BUILD / "installer" / f"OpenDashboard-{version()}-Windows-Setup.exe"
    print(f"installer {out.relative_to(REPO)}: {out.stat().st_size / 1e6:.0f} MB")


def disk_image() -> None:
    """The app beside a link to Applications, to drag it onto."""
    out = BUILD / "installer" / f"OpenDashboard-{version()}-Mac-Apple-Silicon.dmg"
    stage = BUILD / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    run("ditto", DIST, stage / DIST.name)   # keeps the bundle's links and attributes
    (stage / "Applications").symlink_to("/Applications")
    out.parent.mkdir(parents=True, exist_ok=True)
    run("hdiutil", "create", "-volname", "Open Dashboard", "-srcfolder", stage, "-ov",
        "-format", "UDZO", out)
    shutil.rmtree(stage, ignore_errors=True)
    print(f"disk image {out.relative_to(REPO)}: {out.stat().st_size / 1e6:.0f} MB")


def tarball() -> None:
    """The folder as it is, to unpack where the app lives (docs/linux-build.md)."""
    out = BUILD / "installer" / f"OpenDashboard-{version()}-Linux-Other.tar.gz"
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        tar.add(DIST, arcname=DIST.name)
    print(f"tarball {out.relative_to(REPO)}: {out.stat().st_size / 1e6:.0f} MB")


# The Linux package (deb()): where it puts the app, and what it needs from
# the system. pywebview draws the window with WebKitGTK through PyGObject.
DEB_NAME = "open-dashboard"
DEB_HOME = Path("/opt") / DEB_NAME
DEB_DEPENDS = ["gir1.2-webkit2-4.1", "gir1.2-gtk-3.0", "libgirepository-2.0-0", "libcairo2"]


def deb() -> None:
    """A .deb for Ubuntu, Mint and the like: double-click it, Install. The
    app goes to /opt/open-dashboard, the menu entry and the icon where the
    desktop finds them, and `open-dashboard` on the PATH; the system pulls
    in WebKitGTK. Removing the package removes the app, not the user's
    folder. Needs dpkg-deb (any Debian or Ubuntu)."""
    out = BUILD / "installer" / f"OpenDashboard-{version()}-Linux-Ubuntu-Mint.deb"
    root = BUILD / "deb"
    shutil.rmtree(root, ignore_errors=True)
    home = root / DEB_HOME.relative_to("/")
    shutil.copytree(DIST, home, symlinks=True)
    (root / "usr" / "bin").mkdir(parents=True)
    (root / "usr" / "bin" / DEB_NAME).symlink_to(DEB_HOME / EXE.name)
    icon = root / "usr" / "share" / "pixmaps" / f"{DEB_NAME}.png"
    icon.parent.mkdir(parents=True)
    shutil.copy2(REPO / "web" / "apple-touch-icon.png", icon)
    apps = root / "usr" / "share" / "applications"
    apps.mkdir(parents=True)
    lines = ["[Desktop Entry]", "Type=Application", "Name=Open Dashboard",
             "Comment=Options dashboard: GEX, chains, flow and the recorder",
             f"Exec={DEB_HOME / EXE.name}", f"Icon={DEB_NAME}", "Terminal=false",
             "Categories=Office;Finance;", "StartupWMClass=OpenDashboard"]
    (apps / f"{DEB_NAME}.desktop").write_text("\n".join(lines) + "\n", encoding="utf-8")
    size_kb = sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink()) // 1024
    control = root / "DEBIAN" / "control"
    control.parent.mkdir()
    fields = [f"Package: {DEB_NAME}", f"Version: {version()}", "Architecture: amd64",
              "Maintainer: Open Dashboard <249344071+The-Options-Guru@users.noreply.github.com>",
              f"Depends: {', '.join(DEB_DEPENDS)}", f"Installed-Size: {size_kb}", "Section: misc",
              "Priority: optional", "Homepage: https://github.com/The-Options-Guru/open-dashboard",
              "Description: Local options dashboard, without the trading",
              " GEX, an option chain, recorded flow, order flow, an AI assistant and more,",
              " from the data services you already use, with your own keys."]
    control.write_text("\n".join(fields) + "\n", encoding="utf-8")
    for p in [root, *root.rglob("*")]:
        if p.is_dir() and not p.is_symlink():
            p.chmod(0o755)
    out.parent.mkdir(parents=True, exist_ok=True)
    run("dpkg-deb", "--root-owner-group", "--build", root, out)
    shutil.rmtree(root, ignore_errors=True)
    print(f"package {out.relative_to(REPO)}: {out.stat().st_size / 1e6:.0f} MB")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        body = r.read()
    return json.loads(body) if r.headers.get_content_type() == "application/json" else body


def check() -> None:
    """The built app from an empty user folder, as on a first run."""
    if not EXE.exists():
        sys.exit(f"no build at {EXE}")
    before = {f: f.stat().st_mtime for f in DIST.rglob("*") if f.is_file()}
    home = Path(tempfile.mkdtemp(prefix="od-check-"))
    port = free_port()
    (home / "config").mkdir()
    # Every connector with made-up keys: building one makes no calls, and
    # connectors are imported by name, which freezing can't see. The
    # recorder stays off; record mode is checked on its own below.
    blocks = "".join(f'[[connections]]\nconnector = "{name}"\n'
                     + "".join(f'{key} = "not-a-key"\n' for key in keys)
                     for name, keys in CONNECTORS.items() if name in BUILT)
    # In the browser (without opening it): the window is checked on its own below.
    (home / "config" / "settings.toml").write_text(
        f"{blocks}[server]\nport = {port}\nwindow = false\nopen_browser = false\n"
        "[recorder]\nin_app = false\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OPEN_DASHBOARD_", "TRADIER_", "TASTYTRADE_", "OPENROUTER_", "OLLAMA_", "SCHWAB_", "SEC_EDGAR_", "FINNHUB_", "TAPE_"))}
    env["OPEN_DASHBOARD_HOME"] = str(home)
    if LINUX:
        # The second start below opens the browser when it finds no window
        # to bring forward: none, during the check.
        env["BROWSER"] = "true"
    base = f"http://127.0.0.1:{port}/"
    problems = []

    proc = subprocess.Popen([EXE], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")
    try:
        began = time.monotonic()
        while True:
            try:
                about = get(base + "api/about")
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() - began > 30:
                    raise SystemExit("the app didn't start:\n" + (proc.stdout.read() or ""))
                time.sleep(0.2)
        print(f"serving after {time.monotonic() - began:.1f}s")
        if about["where"]["folder"] != str(home):
            problems.append(f"user folder is {about['where']['folder']}, not {home}")
        if about.get("appVersion") != version():
            problems.append(f"version {about.get('appVersion')}, expected {version()}")
        if "Open Dashboard terms" not in about.get("license", ""):
            problems.append("no terms")
        if not (BUNDLED / "THIRD-PARTY-NOTICES.txt").is_file():
            problems.append("no THIRD-PARTY-NOTICES.txt in the bundle")
        elif b"Apache License 2.0" not in get(base + "api/about/notices"):
            problems.append("the About tab doesn't serve the notices")
        # The notices leave out Tcl/Tk's terms because it isn't shipped
        # (packaging/notices.py): a bundle with it needs them back.
        if any(p.name.lower().startswith(("_tkinter", "tcl", "tk")) for p in BUNDLED.iterdir()):
            problems.append("Tcl/Tk is in the bundle: put its terms back in packaging/notices.py")
        conns = get(base + "api/connections")
        built = [c["connector"] for c in conns["connections"]]
        if built != BUILT or conns["problem"]:
            problems.append(f"connections {built}, expected {BUILT}: {conns['problem']}")
        tabs = get(base + "api/modules")
        names = [t["name"] for t in tabs]
        problems += [f"{t['name']}: {t['error']}" for t in tabs if t.get("error")]
        expected = sorted(p.name for p in (REPO / "modules").iterdir() if (p / "module.toml").exists())
        if sorted(names) != expected:
            problems.append(f"tabs {names}, expected {expected}")
        # Every tab opens but the members' ones (Chat), until a Discord member
        # signs in. The sign-in token lives in the OS's credential store, not
        # the user folder, so on a build PC that has signed in every tab opens.
        lic = get(base + "api/license")
        licensed = lic.get("tier") == "premium" and lic.get("source") == "license"
        if lic.get("tier") != "free" and not licensed:
            problems.append(f"license {lic}, expected free")
        unlocked = sorted(t["name"] for t in tabs if not t.get("locked"))
        free = sorted(p.name for p in (REPO / "modules").iterdir() if (p / "module.toml").exists()
                      and (licensed or 'tier = "free"' in (p / "module.toml").read_text(encoding="utf-8")))
        if unlocked != free:
            problems.append(f"unlocked tabs {unlocked}, expected {free}")
        if b"<html" not in get(base).lower():
            problems.append("no page at /")
        if b"# Choosing an AI model" not in get(base + "help.md"):
            problems.append("the Help tab's text (web/help.md) isn't served")
        for name in names:
            panel = get(f"{base}m/{name}/panel.html")
            if not panel:
                problems.append(f"{name}: empty panel")
        # A second start finds this one and leaves it be.
        second = subprocess.run([EXE], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors="replace", timeout=30)
        if second.returncode != 0 or "already running" not in second.stdout:
            problems.append(f"second start: exit {second.returncode}: {second.stdout.strip()}")
    finally:
        proc.kill()
        proc.wait()

    problems += check_window(home, env) if sys.platform == "win32" else check_window_serving(home, env)

    rec = subprocess.run([EXE, "record", "--help"], env=env, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, errors="replace", timeout=60)
    if rec.returncode != 0 or "--until" not in rec.stdout:
        problems.append(f"record mode: exit {rec.returncode}: {(rec.stdout + rec.stderr).strip()[-500:]}")
    bk = subprocess.run([EXE, "book", "--help"], env=env, stdin=subprocess.DEVNULL,
                        capture_output=True, text=True, errors="replace", timeout=60)
    if bk.returncode != 0 or "--stop-on-stdin-close" not in bk.stdout:
        problems.append(f"book mode: exit {bk.returncode}: {(bk.stdout + bk.stderr).strip()[-500:]}")

    changed = sorted(str(f.relative_to(DIST)) for f in DIST.rglob("*")
                     if f.is_file() and before.get(f) != f.stat().st_mtime)
    if changed:
        problems.append(f"wrote into the bundle: {changed[:10]}")
    shutil.rmtree(home, ignore_errors=True)

    if problems:
        sys.exit("check failed:\n  " + "\n  ".join(problems))
    print(f"check passed: {len(built)} connectors, {len(names)} tabs, the window, record mode, book mode, "
          "nothing written to the bundle")


def check_window(home: Path, env: dict) -> list[str]:
    """The app in its own window, as installed: it opens on the dashboard,
    closing it stops the app, and its size and place are kept."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    port = free_port()
    settings = home / "config" / "settings.toml"
    settings.write_text(f"[server]\nport = {port}\n[recorder]\nin_app = false\n", encoding="utf-8")
    proc = subprocess.Popen([EXE], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    def its_window() -> int:
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, title, 64)
            if pid.value == proc.pid and user32.IsWindowVisible(hwnd) and title.value == "Open Dashboard":
                found.append(hwnd)
            return True

        user32.EnumWindows(each, 0)
        return found[0] if found else 0

    try:
        began = time.monotonic()
        while not (hwnd := its_window()):
            if proc.poll() is not None:
                return [f"window: the app stopped, exit {proc.returncode}"]
            if time.monotonic() - began > 30:
                return ["window: none opened"]
            time.sleep(0.2)
        try:
            get(f"http://127.0.0.1:{port}/api/about")
        except OSError as e:
            return [f"window: open, but the app isn't serving: {e}"]
        print(f"window after {time.monotonic() - began:.1f}s")
        time.sleep(2)  # the page loaded
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: the window's ✕
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            return ["window: closing it didn't stop the app"]
        if not (home / "data" / "window.json").exists():
            return ["window: its size and place weren't kept"]
        return []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def check_window_serving(home: Path, env: dict) -> list[str]:
    """On a Mac or Linux, less than check_window: started with its window, the
    app keeps serving. The window itself is looked at, and closed, by hand."""
    port = free_port()
    (home / "config" / "settings.toml").write_text(
        f"[server]\nport = {port}\n[recorder]\nin_app = false\n", encoding="utf-8")
    proc = subprocess.Popen([EXE], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        began = time.monotonic()
        while True:
            try:
                get(f"http://127.0.0.1:{port}/api/about")
                break
            except OSError:
                if proc.poll() is not None:
                    return [f"window: the app stopped, exit {proc.returncode}"]
                if time.monotonic() - began > 30:
                    return ["window: the app didn't start"]
                time.sleep(0.2)
        time.sleep(3)   # the window opened, or the app gave up on it
        if proc.poll() is not None:
            return [f"window: the app stopped, exit {proc.returncode}"]
        print(f"window mode serving after {time.monotonic() - began:.1f}s: look at the window by hand")
        return []
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--no-check", action="store_true")
    g.add_argument("--check", action="store_true")
    p.add_argument("--no-test", action="store_true")
    p.add_argument("--installer", action="store_true")
    args = p.parse_args()
    if not (sys.platform in ("win32", "darwin") or LINUX):
        sys.exit("the build is for Windows, a Mac or Linux")
    if not args.check:
        if not args.no_test:
            tests()
        build()
    if not args.no_check:
        check()
    if args.installer:
        installer()


if __name__ == "__main__":
    main()
