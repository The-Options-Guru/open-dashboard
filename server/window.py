"""The dashboard in its own window rather than a browser tab: [server] window.

pywebview draws it with the system's web engine: Edge WebView2 on Windows
(part of Windows 11, and of Windows 10 through Edge's updates), WebKit on a
Mac, WebKitGTK on Linux. The server runs on a thread and the window holds the main thread, which
macOS requires; closing the window stops the app. Where there's no engine,
the app says why and uses the browser, as before.

The window's size and place are kept in PATHS.window between runs, and the
page's own storage in PATHS.webview. Links
that open a new window go to the user's own browser, and the sign-ins (Discord,
the Schwab login) open theirs through Api.open_url.
"""

import json
import logging
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from core.paths import PATHS

TITLE = "Open Dashboard"
OLD_TITLE = "The Dashboard"   # 0.8.2's name: a copy of it still running
SIZE = (1400, 900)
MIN_SIZE = (900, 600)

log = logging.getLogger("open-dashboard")


def unavailable() -> str | None:
    """Why the window can't open here, or None when it can."""
    try:
        import webview  # noqa: F401
    except ImportError:
        return "pywebview isn't installed (pip install -r requirements.txt)"
    if sys.platform == "win32":
        try:
            from webview.platforms import winforms
        except Exception as e:  # .NET missing or broken
            return f"Windows' web engine can't load: {e}"
        # Without WebView2, pywebview falls back to Internet Explorer's
        # engine, which the dashboard doesn't run in.
        if not getattr(winforms, "is_chromium", True):
            return ("Microsoft Edge WebView2 isn't installed: "
                    "https://developer.microsoft.com/microsoft-edge/webview2/")
    if sys.platform.startswith("linux"):
        # The system's GTK and WebKitGTK, which the app doesn't bundle
        # (packaging/OpenDashboard.spec); pywebview takes WebKit2 4.1 or 4.0.
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            try:
                gi.require_version("WebKit2", "4.1")
            except ValueError:
                gi.require_version("WebKit2", "4.0")
        except (ImportError, ValueError) as e:
            return f"the system's WebKitGTK can't load ({e}): sudo apt install gir1.2-webkit2-4.1"
    return None


def focus_existing() -> bool:
    """Bring a running copy's window to the front (a second start). False
    when there isn't one: that copy runs in the browser, or this is a Mac,
    where the system does this for an app itself. On Linux with wmctrl
    (Mint has it), which most desktops honour."""
    if sys.platform.startswith("linux"):
        import shutil
        import subprocess
        if not shutil.which("wmctrl"):
            return False
        return subprocess.run(["wmctrl", "-F", "-a", TITLE], capture_output=True).returncode == 0
    if sys.platform != "win32":
        return False
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, TITLE) or user32.FindWindowW(None, OLD_TITLE)
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True


def placement(saved: dict, screens: list[tuple[int, int, int, int]]) -> dict:
    """create_window's size and place from what was saved: the default size,
    centred, when nothing was or the saved place is no longer on a screen
    (a monitor unplugged). Screens are (x, y, width, height), the main one
    first: the default size fits in it (a 1366×768 laptop)."""
    out = {"width": SIZE[0], "height": SIZE[1]}
    if screens:
        sw, sh = screens[0][2:]
        out = {"width": max(MIN_SIZE[0], min(SIZE[0], round(sw * 0.9))),
               "height": max(MIN_SIZE[1], min(SIZE[1], round(sh * 0.9)))}
    try:
        w, h = int(saved["width"]), int(saved["height"])
        if w >= MIN_SIZE[0] and h >= MIN_SIZE[1]:
            out.update(width=w, height=h)
    except (KeyError, TypeError, ValueError):
        pass
    try:
        x, y = int(saved["x"]), int(saved["y"])
    except (KeyError, TypeError, ValueError):
        x = y = None
    # On a screen: the title bar's left part, where it would be grabbed.
    if x is not None and any(sx <= x + 50 < sx + sw and sy <= y + 10 < sy + sh
                             for sx, sy, sw, sh in screens):
        out.update(x=x, y=y)
    out["maximized"] = saved.get("maximized") is True
    return out


def load(path: Path) -> dict:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError as e:
        log.warning("couldn't save the window's place to %s: %s", path, e)


def where(window) -> dict:
    """The window's size and place to keep, in the logical pixels
    create_window takes. Maximized or minimized, it's the size it restores to,
    which on Windows the form keeps (pywebview reports the current one)."""
    if sys.platform == "win32":
        form = window.native
        normal = str(form.WindowState) == "Normal"
        b = form.Bounds if normal else form.RestoreBounds
        scale = form._scale  # physical pixels per logical, on its screen
        return {"x": round(b.X / scale), "y": round(b.Y / scale),
                "width": round(b.Width / scale), "height": round(b.Height / scale),
                "maximized": str(form.WindowState) == "Maximized"}
    if sys.platform.startswith("linux"):
        # From the Gtk.Window itself: pywebview's window.x and the rest ask the
        # GTK thread and wait for it, but closing runs on that thread, so
        # they wait forever and the window hangs.
        gtk = window.native
        (x, y), (width, height) = gtk.get_position(), gtk.get_size()
        return {"x": x, "y": y, "width": width, "height": height}
    return {"x": window.x, "y": window.y, "width": window.width, "height": window.height}


class Api:
    """What the page can call as window.pywebview.api."""

    def open_url(self, url: str) -> bool:
        """Open a web page in the user's browser: the sign-ins (js/shell.js,
        js/connections.js). On a Mac the window drops window.open() unless
        it comes from a clicked link, and theirs come after a fetch."""
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            return False
        return webbrowser.open(url)


def run(server: uvicorn.Server, url: str, debug: bool) -> None:
    """Serve on a thread and show the dashboard in a window until it's closed."""
    import webview

    thread = threading.Thread(target=server.run, name="server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive():
            sys.exit("The server stopped while starting; the log has why: " + str(PATHS.server_log))
        if time.monotonic() > deadline:
            sys.exit("The server didn't start within 30 seconds.")
        time.sleep(0.05)

    if sys.platform == "win32":
        # Its own taskbar entry and icon, rather than python.exe's from source.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenDashboard")

    screens = [(s.x, s.y, s.width, s.height) for s in webview.screens]
    place = placement(load(PATHS.window), screens)
    # text_select: text can be selected and copied, as in a browser (pywebview's
    # default turns it off).
    window = webview.create_window(TITLE, url, min_size=MIN_SIZE, js_api=Api(), text_select=True, **place)

    def closing() -> None:
        try:
            state = where(window)
        except Exception as e:
            log.warning("couldn't read the window's place: %s", e)
            return
        save(PATHS.window, state)

    window.events.closing += closing
    # Closing it stops the app (below): how the About tab's "Remove my keys
    # and data" stops it (server/forget.py).
    server.config.app.state.stop = window.destroy

    # Debug (from source): right-click → Inspect, without the tools opening
    # by themselves.
    webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
    # Not private: the page's own storage is kept in PATHS.webview between runs.
    # The icon is Windows' and Linux's (a Mac's comes from the .app); GTK
    # can't read the .ico's compressed images.
    icon = PATHS.web / ("favicon.ico" if sys.platform == "win32" else "apple-touch-icon.png")
    webview.start(debug=debug, icon=str(icon),
                  private_mode=False, storage_path=str(PATHS.webview))
    server.should_exit = True
    thread.join(timeout=10)
