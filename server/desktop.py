"""Linux: the app's entry in the desktop's menu (Mint's, GNOME's, KDE's...),
so it starts like any other app. The installed app writes it at each start
when it's missing or points elsewhere (the folder was moved), and `forget`
removes it (server/forget.py). Windows' installer and a Mac's Applications
folder do this there.
"""

import os
import sys
from pathlib import Path

NAME = "opendashboard.desktop"
# Where the .deb puts the app (packaging/build.py deb()): the package brings
# its own menu entry, so the app writes none.
PACKAGED = "/opt/open-dashboard/"


def entry_path(environ=os.environ) -> Path:
    base = environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "applications" / NAME


def entry(exe: Path, icon: Path) -> str:
    # Quoted, as the spec asks of a path with spaces; a quote or backslash in
    # it is escaped.
    def quoted(p: Path) -> str:
        return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$") + '"'
    return ("[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Open Dashboard\n"
            "Comment=Options dashboard: GEX, chains, flow and the recorder\n"
            f"Exec={quoted(exe)}\n"
            f"Icon={icon}\n"
            "Terminal=false\n"
            "Categories=Office;Finance;\n"
            # The window's class, so the panel shows it under this entry.
            "StartupWMClass=OpenDashboard\n")


def install(exe: Path = Path(sys.executable), icon: Path | None = None, environ=os.environ) -> bool:
    """Write the entry when it's missing or differs. Whether it was written.
    Installed from the .deb, the package's entry is the one: a user entry
    left by an earlier tarball copy goes, so the menu shows one."""
    from core.paths import PATHS

    path = entry_path(environ)
    if str(exe).replace("\\", "/").startswith(PACKAGED):
        remove(environ)
        return False
    text = entry(exe, icon or PATHS.web / "apple-touch-icon.png")
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


def remove(environ=os.environ) -> bool:
    try:
        entry_path(environ).unlink()
        return True
    except OSError:
        return False
