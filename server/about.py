"""The terms (LICENSE.md), their first-run acknowledgement, and the
About tab.

    GET  /api/about                  the app's version, the terms, whether
                                     they've been acknowledged, where the
                                     user's things are kept, and where to
                                     support the project
    POST /api/about/acknowledge      {version}: the user has read and agreed
    GET  /api/about/notices          THIRD-PARTY-NOTICES.txt, as text; 404
                                     run from source, where there is none

The acknowledgement is kept in the user folder with the version it was for: a
fingerprint of the text. When the wording changes, the fingerprint does too and the app asks again. Only the current version can be
acknowledged, so a page left open on old wording can't agree to new.
"""

import hashlib
import json
import os
import sys
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from core.paths import Paths
from core.version import VERSION

# Where people can support the project, for the About tab's card and the
# page's support line (js/support.js). None shows neither.
SUPPORT_URL: str | None = "https://www.patreon.com/cw/Options_Guru"
# Our Discord server: its members' channel is the Chat tab (server/license.py).
DISCORD_URL: str | None = "https://discord.gg/r7a6vawX8c"

# Where connectors/saved.py's keys go (keyring), for the About tab.
KEYS = {"win32": "Windows Credential Manager", "darwin": "the Keychain (Keychain Access)"}


def terms(paths: Paths) -> tuple[str, str]:
    """The terms' text and its version."""
    text = paths.license.read_text(encoding="utf-8")
    return text, hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()[:16]


def acknowledgement(paths: Paths) -> dict:
    try:
        data = json.loads(paths.acknowledged.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def make_router(paths: Paths) -> APIRouter:
    router = APIRouter()

    @router.get("/api/about")
    def about():
        text, version = terms(paths)
        ack = acknowledgement(paths)
        return {
            "appVersion": VERSION,
            "license": text,
            "version": version,
            "acknowledged": ack.get("version") == version,
            "acknowledgedAt": ack.get("at") if ack.get("version") == version else None,
            "support": SUPPORT_URL,
            "discord": DISCORD_URL,
            "where": {"folder": str(paths.user), "settings": str(paths.settings),
                      # Optional, and most copies have none (server/config.py).
                      "settingsExists": paths.settings.is_file(),
                      "connections": str(paths.connections), "database": str(paths.database),
                      "keys": KEYS.get(sys.platform, "the system's credential store") +
                              ", as OpenDashboard/<name>/<field>"},
        }

    @router.post("/api/about/acknowledge")
    async def acknowledge(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        _, version = terms(paths)
        if not isinstance(body, dict) or body.get("version") != version:
            return JSONResponse({"error": "the terms have changed since this page loaded; "
                                          "reload and read them again"}, 409)
        paths.acknowledged.parent.mkdir(parents=True, exist_ok=True)
        tmp = paths.acknowledged.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": version,
                                   "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}) + "\n",
                       encoding="utf-8")
        os.replace(tmp, paths.acknowledged)
        return about()

    @router.get("/api/about/notices")
    def notices():
        if not paths.notices.is_file():
            return JSONResponse({"error": "no third-party notices: they are written by the build"}, 404)
        return PlainTextResponse(paths.notices.read_text(encoding="utf-8"))

    return router
