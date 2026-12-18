# The build: python packaging/build.py (which runs this).
# On Windows a one-folder build, build/dist/OpenDashboard/, with
# OpenDashboard.exe in it; on a Mac, build/dist/Open Dashboard.app; on
# Linux, build/dist/OpenDashboard/ with OpenDashboard in it.
# Why each part is here: docs/build-spike-notes.md.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

REPO = Path(SPECPATH).parent
MAC = sys.platform == "darwin"
sys.path.insert(0, str(REPO))
from core.version import VERSION  # noqa: E402


def files(folder, pattern="**/*"):
    """(file, folder in the bundle) pairs, without caches and tests."""
    out = []
    for f in sorted((REPO / folder).glob(pattern)):
        rel = f.relative_to(REPO)
        if f.is_file() and "__pycache__" not in rel.parts and not f.name.startswith("test_"):
            out.append((str(f), str(rel.parent)))
    return out


# Loaded by name or from disk, so PyInstaller can't follow the imports:
# connectors by name (connectors/__init__.py), modules' api.py files and the
# recorder's scripts from disk. Collecting these whole covers what they import.
hidden = (collect_submodules("connectors") + collect_submodules("core")
          + collect_submodules("server") + collect_submodules("uvicorn")
          + collect_submodules("websockets") + ["requests"])
LINUX = sys.platform.startswith("linux")
if not MAC and not LINUX:   # TOS RTD, Windows only
    hidden += collect_submodules("comtypes", filter=lambda n: ".test" not in n)
if LINUX:   # the window: PyGObject loads its overrides (which start GTK) by name
    hidden += collect_submodules("gi") + ["cairo"]

# The whole standard library, so a module can import any of it, not only what
# the app happens to (about 5 MB). Less what a server never uses, what is
# deprecated (distutils, lib2to3) and what Windows lacks (curses).
NOT_STDLIB = {"tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3", "distutils",
              "curses", "ensurepip", "venv", "pydoc_data", "this", "antigravity"}
for name in sorted(sys.stdlib_module_names - NOT_STDLIB):
    if not name.startswith("_"):
        hidden += collect_submodules(name, filter=lambda n: ".test" not in n)

datas = (files("web") + files("modules") + files("recorder", "*.py")
         + [(str(REPO / "config" / "settings.example.toml"), "config"),
            (str(REPO / "LICENSE.md"), "."),
            (str(REPO / "build" / "THIRD-PARTY-NOTICES.txt"), ".")])

a = Analysis([str(REPO / "packaging" / "launch.py")], pathex=[str(REPO)],
             hiddenimports=hidden, datas=datas,
             # Only what this Python has: 3.12 (Linux's) has no distutils,
             # and excluding it there trips PyInstaller's setuptools alias.
             excludes=sorted(NOT_STDLIB & sys.stdlib_module_names))
if LINUX:
    # The system's own libraries (GLib, OpenSSL, readline...) stay the
    # system's: the window's GTK and WebKit come from the system, and must
    # find the GLib they were built with, which apt keeps up to date. Only
    # Python's own library goes in, and the extension modules.
    def system_library(src):
        src = Path(src)
        return src.parent.name.endswith("-linux-gnu") and not src.name.startswith("libpython")
    a.binaries = [b for b in a.binaries if not system_library(b[1])]
    # Nor does GTK look in the bundle for its typelibs, modules and data:
    # these runtime hooks would point it there, and the browser the app
    # opens links in would inherit them.
    a.scripts = [s for s in a.scripts
                 if s[0] not in ("pyi_rth_gi", "pyi_rth_gio", "pyi_rth_glib", "pyi_rth_gtk")]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="OpenDashboard",
          icon=str(REPO / "web" / "favicon.ico"), console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="OpenDashboard", upx=False)
if MAC:
    # Contents/MacOS/OpenDashboard is the exe: `record` and `forget` run it
    # as on Windows (packaging/launch.py).
    # build/OpenDashboard.icns: made by packaging/build.py (mac_icon).
    app = BUNDLE(coll, name="Open Dashboard.app", icon=str(REPO / "build" / "OpenDashboard.icns"),
                 bundle_identifier="com.opendashboard.app", version=VERSION,
                 info_plist={"CFBundleName": "Open Dashboard", "CFBundleDisplayName": "Open Dashboard",
                             "NSHighResolutionCapable": True, "LSMinimumSystemVersion": "11.0"})
