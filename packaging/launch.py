"""The build's entry point (packaging/OpenDashboard.spec), on Windows, a Mac and Linux.

    OpenDashboard.exe                  the dashboard, as `python -m server`
    OpenDashboard.exe record [args]    the recorder, as `python -u recorder/record.py`.
                                       How the dashboard starts it once frozen,
                                       since there is no Python to run the script
                                       with (server/recorder_job.py). A free
                                       copy records one symbol, as the job asks
    OpenDashboard.exe forget [--after PID]
                                       remove the user's saved keys from the
                                       credential store, and their folder when
                                       it's the usual one (server/forget.py).
                                       The uninstaller runs this when asked to
                                       remove the user's data; the About tab,
                                       --after the app has stopped

The exe is windowless: the dashboard opens in its own window
(server/window.py), and closing that stops the app. Run in the browser
instead ([server] window = false, or no WebView2), it opens a console as
start-dashboard.bat has, which shows it's running and stops it when closed.
When the dashboard can't start, the reason is shown in a message box (or in
that console, kept open until it's read).

On a Mac the window is the usual way too. There's no console to give the
browser instead, and no installer to tell it's running; the reason it
couldn't start is shown in an alert.

On Linux the same, with the reason in a zenity dialog when there is one, and
the app puts its own entry in the desktop's menu (server/desktop.py).
"""

import ctypes
import os
import runpy
import sys
import traceback

# Windowless, a double-click starts the exe with nowhere to print to. Given
# somewhere, so print() and uvicorn's logging work as they would anywhere; the
# recorder and the build's check start it with pipes, which are kept.
CONSOLE_LESS = sys.stdout is None
if CONSOLE_LESS:
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

# On a Mac the bundled python.org Python looks for certificates in its own
# empty folder, so a websocket (tastytrade's stream and bars) fails to verify
# any server; requests brings certifi's. Every connection uses certifi's, and
# the recorder inherits it. Windows reads the system's store.
if sys.platform == "darwin" and "SSL_CERT_FILE" not in os.environ:
    import certifi
    os.environ["SSL_CERT_FILE"] = certifi.where()


def premium() -> bool:
    """Whether this copy is premium (server/license.py)."""
    from connectors import saved
    from server.config import read_settings
    from server.license import License

    try:
        settings = read_settings()
    except ValueError:
        settings = {}
    return License(settings, saved.Secrets()).premium


def free_list_fits(args: list[str]) -> bool:
    """Whether a free copy may record what `args` asks: the job names the
    symbols (--combos), at most FREE_LIMIT of them, and "all expirations"
    for those only (server/recorder_job.py)."""
    from core.recording import parse_combos
    from server.recorder_job import FREE_LIMIT

    def value(flag):
        return args[args.index(flag) + 1] if flag in args[:-1] else None

    try:
        combos, nxt = value("--combos"), value("--all-combos")
        if combos is None:
            return False   # the saved list, which may be longer
        combos = parse_combos(combos)
        return len(combos) <= FREE_LIMIT and all(c in combos for c in parse_combos(nxt or ""))
    except ValueError:
        return False


def record(args: list[str]) -> None:
    from core.paths import PATHS

    # --help records nothing; the build's check runs it (packaging/build.py).
    if not {"-h", "--help"} & set(args) and not free_list_fits(args) and not premium():
        print("A free copy records one symbol: unlock Premium in Open Dashboard to record more.")
        sys.exit(2)
    script = PATHS.recorder / "record.py"
    # -u: the job reads the recorder's output line by line as it comes.
    sys.stdout.reconfigure(line_buffering=True)
    sys.argv = [str(script), *args]
    sys.path.insert(0, str(script.parent))
    runpy.run_path(str(script), run_name="__main__")


def book(args: list[str]) -> None:
    """The order book recorder (recorder/ibkr_live.py), which the dashboard
    runs as `OpenDashboard book ...` (server/book_job.py) only while it may
    record."""
    from core.paths import PATHS

    script = PATHS.recorder / "ibkr_live.py"
    sys.stdout.reconfigure(line_buffering=True)
    sys.argv = [str(script), *args]
    sys.path.insert(0, str(script.parent))
    runpy.run_path(str(script), run_name="__main__")


def forget(args: list[str]) -> None:
    from server.forget import forget

    forget(int(args[1]) if args[:1] == ["--after"] and len(args) == 2 else None)


def open_console() -> None:
    """A console for the app run in the browser: started from a double-click
    there's none, and nothing to show it's running or to stop it with."""
    global CONSOLE_LESS
    if not CONSOLE_LESS or sys.platform != "win32" or not ctypes.windll.kernel32.AllocConsole():
        return
    CONSOLE_LESS = False
    ctypes.windll.kernel32.SetConsoleTitleW("Open Dashboard")
    sys.stdout = sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
    sys.stdin = open("CONIN$", encoding="utf-8")
    import logging
    for h in logging.getLogger().handlers:
        if type(h) is logging.StreamHandler:
            h.setStream(sys.stderr)


def dashboard() -> None:
    from server.__main__ import main

    # Tells the installer the app is running, so it asks for it to be closed
    # before replacing or removing its files (AppMutex in packaging/installer.iss).
    if sys.platform == "win32":
        global _running
        _running = ctypes.windll.kernel32.CreateMutexW(None, False, "OpenDashboard.Running")
    if sys.platform.startswith("linux"):
        from server import desktop
        desktop.install()
    try:
        main(console=open_console)
    except SystemExit as e:
        if e.code in (None, 0):
            raise
        stopped(e.code if isinstance(e.code, str) else f"Stopped with code {e.code}.")
        raise SystemExit(1) from None
    except Exception as e:
        import logging
        logging.getLogger("open-dashboard").exception("the app stopped")
        traceback.print_exc()
        from core.paths import PATHS
        stopped(f"{type(e).__name__}: {e}\n\nThe details are in {PATHS.server_log}")
        raise SystemExit(1) from None


def stopped(why: str) -> None:
    """Why the app couldn't start or stopped, where it can be read."""
    if CONSOLE_LESS and sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, why, "Open Dashboard", 0x10)  # MB_ICONERROR
        return
    if CONSOLE_LESS and sys.platform == "darwin":
        import subprocess
        # The text as an argument, never inside the script.
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        'display alert "Open Dashboard" message (item 1 of argv) as critical',
                        "-e", "end run", why], check=False)
        return
    if CONSOLE_LESS and sys.platform.startswith("linux"):
        import shutil
        import subprocess
        if shutil.which("zenity"):
            subprocess.run(["zenity", "--error", "--title=Open Dashboard", "--no-markup", f"--text={why}"],
                           check=False)
            return
    print(why)
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\nPress Enter to close.")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    if sys.argv[1:2] == ["record"]:
        record(sys.argv[2:])
    elif sys.argv[1:2] == ["book"]:
        book(sys.argv[2:])
    elif sys.argv[1:2] == ["forget"]:
        forget(sys.argv[2:])
    else:
        dashboard()
