"""Where Open Dashboard finds its files and keeps the user's.

Two roots:

    APP    the program: web/, modules/, the recorder's scripts,
           config/settings.example.toml, and LICENSE.md. Read-only once
           installed.
    USER   what the user makes: settings, saved connections, the database,
           the recorder's saved list, tape and logs.

Run from source, both are the repo folder, so nothing moves. Frozen (the
installed app, docs/build-spike-notes.md), APP is the bundle and USER is
%LOCALAPPDATA%\\OpenDashboard on Windows (local rather than roaming, because
the database and tapes grow) and ~/Library/Application Support/OpenDashboard
on a Mac. Under USER the layout is the repo's (config/,
data/, logs/, recorder/data/, recorder/logs/), so one set of names serves both.

OPEN_DASHBOARD_HOME moves USER; OPEN_DASHBOARD_SETTINGS moves the settings
file alone. Every path the app reads or writes comes from here.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    app: Path
    user: Path
    settings: Path

    @property
    def example_settings(self) -> Path:
        return self.app / "config" / "settings.example.toml"

    @property
    def license(self) -> Path:
        """The terms, agreed to on first run (server/about.py)."""
        return self.app / "LICENSE.md"

    @property
    def notices(self) -> Path:
        """The bundled packages' licenses, written by the build
        (packaging/notices.py): installed only, never in the repo."""
        return self.app / "THIRD-PARTY-NOTICES.txt"

    @property
    def acknowledged(self) -> Path:
        """When the user agreed to the terms, and which wording
        (server/about.py)."""
        return self.user / "config" / "acknowledged.json"

    @property
    def web(self) -> Path:
        return self.app / "web"

    @property
    def modules(self) -> Path:
        return self.app / "modules"

    @property
    def recorder(self) -> Path:
        """The recorder's scripts."""
        return self.app / "recorder"

    @property
    def connections(self) -> Path:
        """The connections saved from the Connections page (connectors/saved.py);
        their keys are in the OS's credential store, not here."""
        return self.user / "config" / "connections.json"

    @property
    def database(self) -> Path:
        return self.user / "data" / "open-dashboard.db"

    @property
    def recording(self) -> Path:
        """The symbols saved from the Recorder tab (core/recording.py)."""
        return self.user / "data" / "recording.json"

    @property
    def recording_hours(self) -> Path:
        """The recording hours saved from the Recorder tab (core/recording.py)."""
        return self.user / "data" / "recording-hours.json"

    @property
    def source_test(self) -> Path:
        """The Recorder tab's testing switches (server/source_test.py)."""
        return self.user / "data" / "source-test.json"

    @property
    def window(self) -> Path:
        """The app window's size and place (server/window.py)."""
        return self.user / "data" / "window.json"

    @property
    def webview(self) -> Path:
        """The app window's page storage, so what the page keeps (the tab
        last shown, recent symbols, Flow's settings) outlasts a restart."""
        return self.user / "data" / "webview"

    @property
    def gex_watch(self) -> Path:
        """The symbols whose GEX readings are kept in the background
        (server/gex_watch.py)."""
        return self.user / "data" / "gex-watch.json"

    @property
    def phones(self) -> Path:
        """Phone access: on or off, and the paired phones (server/phone.py)."""
        return self.user / "data" / "phones.json"

    @property
    def remote(self) -> Path:
        """Recorded data from another copy: switched on or off (server/remote.py)."""
        return self.user / "data" / "remote.json"

    @property
    def tape_cleanup(self) -> Path:
        """How long the recorder's tape is kept (server/tape_files.py)."""
        return self.user / "data" / "tape-cleanup.json"

    @property
    def charts(self) -> Path:
        """The member's chart settings and own indicators (server/charts.py).
        Under USER, so an update never touches them."""
        return self.user / "data" / "charts"

    @property
    def updates(self) -> Path:
        """A newer version's installer while it's downloaded and run, and
        the installer's log (server/updates.py)."""
        return self.user / "data" / "updates"

    @property
    def capture(self) -> Path:
        """Every source's quotes and chains, captured for comparing them."""
        return self.user / "data" / "source-capture.db"

    @property
    def tape(self) -> Path:
        """The recorder's local tape files."""
        return self.user / "recorder" / "data"

    @property
    def recorder_logs(self) -> Path:
        return self.user / "recorder" / "logs"

    @property
    def server_log(self) -> Path:
        """The server's warnings and errors: the installed app's console
        window is gone once closed, and with it why a refresh failed."""
        return self.user / "logs" / "server.log"


def _user_folder(environ, platform: str = sys.platform) -> Path:
    # Never rename the folder: everyone's data is in it.
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OpenDashboard"
    if platform.startswith("linux"):
        # The XDG data folder: ~/.local/share unless the user moved it.
        base = environ.get("XDG_DATA_HOME")
        return (Path(base) if base else Path.home() / ".local" / "share") / "OpenDashboard"
    base = environ.get("LOCALAPPDATA")
    return Path(base) / "OpenDashboard" if base else Path.home() / ".open-dashboard"


def locate(environ=os.environ, frozen: bool | None = None) -> Paths:
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    # Frozen, __file__ is inside the bundle (_internal/core/paths.py), so this
    # finds the bundle too.
    app = Path(__file__).resolve().parent.parent
    user = Path(environ.get("OPEN_DASHBOARD_HOME") or (_user_folder(environ) if frozen else app))
    settings = Path(environ.get("OPEN_DASHBOARD_SETTINGS") or user / "config" / "settings.toml")
    return Paths(app, user, settings)


PATHS = locate()
