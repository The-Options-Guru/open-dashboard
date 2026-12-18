"""Only this app's own page can use it, not another website in the same browser.

The server listens on the user's machine, and any page the user visits can
send requests to it. Two checks keep those out:

- The Host header must be an IP address, localhost, or a name listed in
  [server] allowed_hosts. A site that points its own name at 127.0.0.1 (DNS
  rebinding) would otherwise count as this app's page and could read and
  change everything.
- A request that changes something (anything but GET, HEAD and OPTIONS) from
  a browser must come from this app's own page: its Origin has to be the
  address it was sent to. Browsers always send Origin with these; programs
  such as the recorder send none and are let through (the tape upload checks
  for itself who may send, server/tape.py).
- A GET from another website is refused too, by its Sec-Fetch-Site header
  (every browser sends it, cross-site when the page asking is on another
  site). Origin isn't sent with GETs, and some of them do something: the
  GEX refresh (modules/gex/api.py) calls the user's provider, so a page with
  an <img> pointing at it could spend the user's quota. The one exception is
  the user following a link to the app's own pages (a navigation, not to
  /api/): the address in a Discord message, say; and of /api/, only
  NAVIGABLE_ROUTES.

Without them, a website could, say, point a connection's address at its own
server and collect the key the next time the app called it.

- No path may hold a backslash. None of the app's pages or routes has one,
  and on Windows the page files' lookup (Starlette's StaticFiles) turned
  /%5C%5Chost%5Cshare into \\\\host\\share and opened it: Windows then sends
  the user's login to that host (CVE-2026-48818, fixed in Starlette 1.1).
  Any page could ask for it with an image, a GET from another site.
"""

import ipaddress
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

# Routes another site may send the browser to: the Discord sign-in comes
# back through the license service's site. Safe because it only finishes a
# sign-in this app started (a one-time state) with a token signed for this
# computer (server/license.py).
NAVIGABLE_ROUTES = {"/api/license/callback"}


def _hostname(host: str) -> str:
    """The name or address in a Host header, without the port."""
    if host.startswith("["):              # [::1]:8787
        return host[1:host.find("]")] if "]" in host else ""
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_allowed(host: str, allowed: set[str]) -> bool:
    name = _hostname(host).lower().rstrip(".")
    if not name:
        return False
    if name == "localhost" or name in allowed:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def problem(method: str, host: str | None, origin: str | None, allowed: set[str], path: str = "",
            site: str | None = None, mode: str | None = None) -> str:
    """Why a request is refused, or "" when it's fine. `site` and `mode` are
    the Sec-Fetch-Site and Sec-Fetch-Mode headers, when sent."""
    if "\\" in path:
        return "no such page"
    if not host or not host_allowed(host, allowed):
        return f"unexpected Host {host!r} (add it to [server] allowed_hosts if it's yours)"
    if method not in SAFE_METHODS and origin is not None:
        if urlsplit(origin).netloc.lower() != host.lower():
            return "changes are only accepted from this app's own page"
    if site == "cross-site" and (mode != "navigate"
                                 or (path.startswith("/api/") and path not in NAVIGABLE_ROUTES)):
        return "only this app's own page can use it"
    return ""


class LocalOnly:
    """ASGI middleware applying problem() to every HTTP request."""

    def __init__(self, app, allowed_hosts=()):
        self.app = app
        self.allowed = {h.lower().rstrip(".") for h in allowed_hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            why = problem(scope["method"], headers.get("host"), headers.get("origin"), self.allowed,
                          scope.get("path", ""), headers.get("sec-fetch-site"), headers.get("sec-fetch-mode"))
            if why:
                await JSONResponse({"error": why}, 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)
