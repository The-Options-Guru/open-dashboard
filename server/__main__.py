"""Start Open Dashboard:  python -m server"""

import sys

# tomllib (settings.toml) arrived in 3.11. Checked before importing anything
# that needs it, so an older Python gets this line rather than a traceback.
if sys.version_info < (3, 11):
    sys.exit(f"Open Dashboard needs Python 3.11 or newer; this is {sys.version.split()[0]}.")

import json
import logging
import logging.handlers
import socket
import threading
import urllib.request
import webbrowser
from collections.abc import Callable

import uvicorn

from core.paths import PATHS

from . import window
from .config import load_settings


def already_running(host: str, port: int, url: str) -> bool:
    """True when Open Dashboard is already serving on this port (started
    twice: the installed app is a double-click away). Exits with a message
    when something else holds the port, rather than uvicorn's bind error."""
    try:
        socket.create_connection((host, port), timeout=0.5).close()
    except OSError:
        return False
    try:
        with urllib.request.urlopen(url + "api/about", timeout=2) as r:
            if "license" in json.load(r):
                return True
    except (OSError, ValueError, TypeError):
        pass
    sys.exit(f"Port {port} is in use by another program. Set another under [server] port "
             f"in {PATHS.settings}.")


def quitting(record: logging.LogRecord) -> bool:
    """A reading or request that was mid-fetch when the app closed: its
    thread pool refuses work once Python starts shutting down. Not a fault,
    and it filled members' logs with tracebacks that looked like one."""
    e = record.exc_info[1] if record.exc_info else None
    return isinstance(e, RuntimeError) and "after interpreter shutdown" in str(e)


def log_to_file() -> logging.Handler | None:
    """Warnings and errors also go to PATHS.server_log, so a refresh that
    failed while nobody watched the console can still be read afterwards,
    and so do lines logged with extra={"keep": True} (the startup line).
    Rotated at 2 MB, three kept. Returned for uvicorn's loggers, which don't
    propagate: an endpoint's traceback is the thing most worth keeping."""
    try:
        PATHS.server_log.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            PATHS.server_log, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError as e:
        logging.getLogger("open-dashboard").warning("no log file at %s: %s", PATHS.server_log, e)
        return None
    handler.setLevel(logging.INFO)
    handler.addFilter(lambda r: (r.levelno >= logging.WARNING or getattr(r, "keep", False))
                      and not quitting(r))
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)
    return handler


def main(console: Callable[[], None] | None = None) -> None:
    """console: the windowless exe's way to open a console, for when the app
    runs in the browser and needs one to show it's running and to stop it
    (packaging/launch.py). From source there's always one."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log_file = log_to_file()
    cfg = load_settings().get("server", {})
    host = cfg.get("host", "127.0.0.1")
    port = int(cfg.get("port", 8787))
    local = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    if host not in ("127.0.0.1", "localhost", "::1"):
        logging.getLogger("open-dashboard").warning(
            "[server] host = %r: every device that can reach this computer can use the whole app, "
            "settings and connections included, with no sign-in. To watch from a phone, leave host "
            "out and switch on phone access on the About tab instead.", host)
    url = f"http://{local}:{port}/"
    # Before the app is loaded, so a second copy never touches the database.
    if already_running(local, port, url):
        print(f"Open Dashboard is already running: {url}")
        if not window.focus_existing():
            webbrowser.open(url)
        return
    # Loading the app checks the settings (connections, keys) before anything is
    # announced, so a missing key never opens a browser on a dead page.
    from .app import app

    in_window = bool(cfg.get("window", True))
    if in_window and (why := window.unavailable()):
        logging.getLogger("open-dashboard").warning("no app window, using the browser: %s", why)
        in_window = False
    if not in_window and console:
        console()
    print(f"Open Dashboard: {url}")
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    # After Config, which (re)configures uvicorn's loggers and would drop it.
    if log_file:
        logging.getLogger("uvicorn").addHandler(log_file)
    server = uvicorn.Server(config)
    app.state.stop = lambda: setattr(server, "should_exit", True)
    if in_window:
        # Inspect (right-click) from source, not in the installed app.
        window.run(server, url, debug=not getattr(sys, "frozen", False))
        return
    if cfg.get("open_browser", True):
        # Give the server a moment to start listening first.
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    server.run()


if __name__ == "__main__":
    main()
