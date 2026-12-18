"""Removing the user's keys and data: the uninstaller's `forget`
(packaging/launch.py), and the About tab's "Remove my keys and data", which a
Mac needs since it has no uninstaller.

    POST /api/about/forget   {confirm: "remove"}: stop the app and, once it
                             has stopped, remove what forget() does

The folder can't be removed while the app is running, which has its
database, log and window storage open, so the app starts `forget --after
<its pid>` on its own and stops; that waits for it to exit, then removes.
"""

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

WAIT_S = 60     # for the app to stop
TRIES = 5       # removing the folder: the window's web engine may let go of it a moment later


def forget(after: int | None = None) -> None:
    """Remove the keys of the saved connections from the credential store, and
    the user's folder when it's the usual one. With `after`, once that process
    has exited."""
    from connectors import saved
    from core.paths import PATHS, _user_folder

    stopped = after is None or wait_for_exit(after, WAIT_S)
    n = saved.forget(PATHS.connections, saved.Secrets())
    print(f"removed the keys of {n} saved connection(s)")
    # The installed app's menu entry on Linux (server/desktop.py); a copy run
    # from source leaves the installed app's be.
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        from server import desktop
        if desktop.remove():
            print("removed the menu entry")
    # Only the usual folder: OPEN_DASHBOARD_HOME may name one the user keeps
    # other things in.
    if PATHS.user != _user_folder(os.environ) or PATHS.user == PATHS.app:
        print(f"left {PATHS.user}: not the usual folder")
    elif not stopped:
        print(f"left {PATHS.user}: the app didn't stop")
    else:
        for _ in range(TRIES):
            shutil.rmtree(PATHS.user, ignore_errors=True)
            if not PATHS.user.exists():
                break
            time.sleep(1)
        print(f"removed {PATHS.user}" if not PATHS.user.exists() else f"couldn't remove all of {PATHS.user}")


def wait_for_exit(pid: int, timeout: float) -> bool:
    """Whether process `pid` exited within `timeout` seconds."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not handle:
            return True   # gone already
        try:
            return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0   # WAIT_OBJECT_0
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass   # someone else's process with the same number: still there
        time.sleep(0.2)
    return False


def command(pid: int, frozen: bool | None = None) -> list[str]:
    """The command that waits for `pid`, then forgets: the app's own forget
    mode once frozen (packaging/launch.py), this module from source."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        return [sys.executable, "forget", "--after", str(pid)]
    return [sys.executable, "-m", "server.forget", "--after", str(pid)]


def start_after_exit() -> None:
    """Start the command, so it outlives the app."""
    from core.paths import PATHS

    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(command(os.getpid()), cwd=str(PATHS.app), **kw)


def make_router(stop: Callable[[], None], start: Callable[[], None] = start_after_exit) -> APIRouter:
    """stop: stops the app (closes its window, or the server in the browser)."""
    router = APIRouter()

    @router.post("/api/about/forget")
    async def forget_route(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or body.get("confirm") != "remove":
            return JSONResponse({"error": 'expected {"confirm": "remove"}'}, 400)
        try:
            start()
        except OSError as e:
            return JSONResponse({"error": f"couldn't start removing: {e}"}, 500)
        # After this answer is sent, so the page can say what happens next.
        threading.Timer(1.0, stop).start()
        return {"ok": True}

    return router


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Remove the saved keys, and the user's folder")
    p.add_argument("--after", type=int, help="once this process has exited")
    forget(p.parse_args().after)
