"""What a user sends when asking for help: the version, this PC, premium,
the connections, the end of logs/server.log, and the end of the recorder's
latest day in recorder/logs/.

    GET  /api/about/diagnostics      {text}: all of that, ready to paste
    POST /api/about/open-logs        opens the logs folder in Explorer

summary() is also the line the app writes to server.log as it starts
(server/app.py), so a log someone sends says which version wrote it.

Nothing secret is in the logs (no connector logs a key; a service's error
reply is all an error quotes), but the text is scrubbed anyway before it
leaves: anything shaped like a token or a key=value secret, and the
Windows user name in paths.
"""

import os
import platform
import re
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core.version import RELEASED, VERSION

LOG_LINES = 200
RECORDER_LOG_LINES = 60

_SECRETS = [
    # Authorization: Bearer <token>
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[hidden]"),
    # token=..., "refresh_token": "...", client_secret: ..., password=...
    (re.compile(r"""(?i)((?:access_token|refresh_token|id_token|token|client_secret|secret|api_?key|"""
                r"""password|sessionid|session_id|code)["']?\s*[:=]\s*["']?)[^\s"'&,;)}]+"""),
     r"\1[hidden]"),
    # A JWT: three base64url parts.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[hidden]"),
]


def scrub(text: str, home: str | None = None) -> str:
    """`text` with anything secret-shaped hidden, and the user's home folder
    written as %USERPROFILE%."""
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    home = home if home is not None else os.path.expanduser("~")
    if home and home != "~":
        for form in {home, home.replace("\\", "/")}:
            text = re.sub(re.escape(form), "%USERPROFILE%", text, flags=re.IGNORECASE)
    return text


def summary(license, connections) -> str:
    """One line: version, build, Windows, Python, premium, connections."""
    build = "installed" if getattr(sys, "frozen", False) else "source"
    lic = license.status()
    tier = lic["tier"] + ("" if lic["tier"] == "premium" and lic["source"] == "license"
                          else f" ({lic['source']})")
    conns = ", ".join(f"{c['id']}={c['connector']}" for c in connections.describe()["connections"]) or "none"
    return (f"Open Dashboard {VERSION} ({RELEASED}, {build}); {platform.platform()}; "
            f"Python {platform.python_version()}; {tier}; connections: {conns}")


def tail(path: Path, lines: int = LOG_LINES) -> list[str]:
    """The last `lines` lines of `path`, or [] when there's none."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-lines:]
    except OSError:
        return []


def _latest_day(folder: Path | None) -> Path | None:
    """The newest recorder/logs/YYYY-MM-DD.log, or None."""
    days = sorted(folder.glob("????-??-??.log")) if folder and folder.is_dir() else []
    return days[-1] if days else None


def report(license, connections, log_path: Path, recorder_logs: Path | None = None) -> str:
    """The text Copy diagnostics puts on the clipboard."""
    describe = connections.describe()
    serves = "\n".join(f"  {cap}: {cid}" for cap, cid in describe["capabilities"].items()) or "  nothing"
    log = tail(log_path)
    lines = [
        summary(license, connections),
        "",
        "Who serves what:",
        serves,
        "",
        f"Last {len(log)} lines of {log_path}:" if log else f"No log at {log_path}",
        *log,
    ]
    day = _latest_day(recorder_logs)
    if day is not None:
        # Blank lines dropped: a vendor's error page can be mostly blank lines.
        rec = [line for line in tail(day, RECORDER_LOG_LINES * 3) if line.strip()][-RECORDER_LOG_LINES:]
        lines += ["", f"Last {len(rec)} lines of the recorder's {day}:", *rec]
    return scrub("\n".join(lines))


def make_router(license, connections, log_path: Path, recorder_logs: Path | None = None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/about/diagnostics")
    def diagnostics():
        return {"text": report(license, connections, log_path, recorder_logs)}

    @router.post("/api/about/open-logs")
    def open_logs():
        folder = log_path.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(folder)   # noqa: S606 - our own folder, in Explorer
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
        except OSError as e:
            return JSONResponse({"error": f"couldn't open {folder}: {e}"}, 500)
        return {"ok": True}

    return router
