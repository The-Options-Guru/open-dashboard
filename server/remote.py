"""Recording on one computer and watching on another.

One copy of the app records (an always-on machine: a Linux box, an old
laptop); another copy shows what it recorded. The recording copy turns on
phone access (server/phone.py) and makes a pairing link on its About tab;
this copy's About tab takes that link and pairs as a computer (pair()). From
then on, while it's switched on:

- the page's reads of recorded data (PREFIXES: the Flow tab, GEX history)
  are sent to the other copy instead of being answered here;
- the Recorder tab is the other copy's (RECORDER): its status, its list of
  symbols, its hours and stored tape, changes included, and this copy's own
  recorders pause (server/app.py), so the two don't both stream from one
  account into a folder nobody is looking at;
- the AI's parts that read recordings ask the other copy for their text
  (modules/ai/api.py, Part.recorded), and the Chain tab's open interest
  change uses the other copy's earlier figures (modules/chain/api.py).

Live data (quotes, chains, the GEX snapshot) always comes from this copy's
own connections. The other copy decides what may be read: paired, premium,
never its setup (phone.py BLOCKED), and only a computer's pairing may change
anything there, and only on the Recorder tab.

The pairing is kept in data/remote.json (the address, and the switch) with
its token in the OS's credential store. A [remote] section in settings.toml
still works, for testing, and wins over a pairing made in the app:

    [remote]
    url = "http://192.168.1.20:8788"   # the other copy's phone listener
    token = "..."                       # its od_phone cookie, from pairing

    GET    /api/remote        {configured, enabled, host, from: app|settings, status}
    PUT    /api/remote        {enabled}
    POST   /api/remote/pair   {link}: the pairing link from the other copy's About tab
    DELETE /api/remote        forget the pairing made in the app
"""

import json
import logging
import socket
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import anyio
import requests
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

log = logging.getLogger("open-dashboard")

PREFIXES = ("/api/m/flow/", "/api/m/gex/gex-history", "/api/m/gex/gex-sessions")
# The Recorder tab: every route, changes included, and the GEX background
# list it shows (which GEX history and the open interest keeper follow).
RECORDER = ("/api/m/recorder/", "/api/m/gex/watch")
# Read here even under a forwarded prefix: the Flow tab's option volume is the
# GEX snapshot that /api/m/gex/refresh (not forwarded) builds on this copy.
# Forwarded, it read the other copy's, which exists only while that copy's GEX
# tab shows the symbol, so the panel stayed empty (NVDA, 2026-12-16).
KEPT_HERE = ("/api/m/flow/option-volume",)
READS = ("GET", "HEAD")
WRITES = ("PUT", "POST", "DELETE")
TIMEOUT_S = 30
PING_TIMEOUT_S = 4
PAIR_TIMEOUT_S = 10
COOKIE = "od_phone"
# Headers passed back to the page; the rest (length, encoding, cookies) belong
# to the hop from the other copy.
PASS_BACK = ("content-type",)
SECRET_ID, SECRET_KEY = "remote-data", "token"   # in the credential store
AGENT = "Open Dashboard (remote data)"


class RemoteError(Exception):
    """The other copy couldn't be asked, or refused."""


def forwards(path: str, prefixes=PREFIXES) -> bool:
    return path.startswith(prefixes) and not path.startswith(KEPT_HERE)


def forwarded(method: str, path: str, prefixes=PREFIXES, recorder=RECORDER) -> bool:
    """Whether a request goes to the other copy while reading from it."""
    if path.startswith(recorder):
        return method in READS or method in WRITES
    return method in READS and forwards(path, prefixes)


def this_computer() -> str:
    """The name the other copy lists this computer under."""
    try:
        return socket.gethostname()[:40] or "computer"
    except OSError:
        return "computer"


def pairing_link(link: str) -> tuple[str, str]:
    """(the other copy's address, the code) from a pairing link, as its
    About tab shows it: http://192.168.1.20:8788/pair?code=...  ValueError
    when it isn't one."""
    parts = urlsplit((link or "").strip())
    code = parse_qs(parts.query).get("code", [""])[0]
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path != "/pair" or not code:
        raise ValueError("That isn't a pairing link. On the other computer's About tab, turn on phone "
                         "access, choose Pair a phone, and copy the address it shows.")
    if parts.username or parts.password:
        raise ValueError("That isn't a pairing link.")
    return f"{parts.scheme}://{parts.netloc}", code


class Remote:
    """The pairing, the switch, and asking the other copy; shared by the
    middleware, the About tab's routes and the tabs that read recordings."""

    def __init__(self, url: str = "", token: str = "", path: Path | None = None, session=None,
                 secrets=None):
        self.path = path
        self.session = session or requests.Session()
        self.secrets = secrets
        self.enabled = True
        saved = {}
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text("utf-8"))
                self.enabled = bool(saved.get("enabled", True))
            except (OSError, ValueError, AttributeError) as e:
                log.warning("remote data: can't read %s: %s", self.path, e)
                saved = {}
        self.source = "settings" if url else ""
        self.url, self.token = (url or "").rstrip("/"), token or ""
        if not self.url and isinstance(saved, dict) and saved.get("url"):
            self.url = str(saved["url"]).rstrip("/")
            self.token = self._read_token()
            self.source = "app"
        if self.url:
            log.info("recorded data from %s (%s): %s", self.url, self.source,
                     "on" if self.enabled else "off (switched off on the About tab)")
        self._listeners = []

    # -- the token ---------------------------------------------------------
    def _read_token(self) -> str:
        if self.secrets is None:
            return ""
        try:
            return self.secrets.get(SECRET_ID, SECRET_KEY) or ""
        except Exception as e:  # noqa: BLE001 -- a locked store: not paired, the app still opens
            log.warning("remote data: can't read its token: %s", e)
            return ""

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"enabled": self.enabled}
        if self.source == "app":
            data["url"] = self.url
        self.path.write_text(json.dumps(data), "utf-8")

    # -- state -------------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self.url)

    @property
    def active(self) -> bool:
        return self.configured and self.enabled

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "") if self.url else ""

    def on_change(self, fn) -> None:
        """fn() after the switch or the pairing changes (the app restarts its
        recorders)."""
        self._listeners.append(fn)

    def _changed(self) -> None:
        for fn in self._listeners:
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("remote data: a listener failed")

    def set_enabled(self, on: bool) -> None:
        self.enabled = bool(on)
        self._save()
        log.info("recorded data from %s switched %s", self.url, "on" if self.enabled else "off")
        self._changed()

    def pair(self, link: str, name: str | None = None) -> None:
        """Pair with the other copy through its pairing link, as a computer.
        ValueError with a message for the page when it can't."""
        if self.source == "settings":
            raise ValueError("settings.toml has a [remote] section, which is used instead. Remove it "
                             "to pair here.")
        base, code = pairing_link(link)
        try:
            r = self.session.request("GET", base + "/pair",
                                     params={"code": code, "kind": "computer", "name": name or this_computer()},
                                     headers={"user-agent": AGENT}, timeout=PAIR_TIMEOUT_S,
                                     allow_redirects=False)
        except requests.RequestException:
            raise ValueError(f"Can't reach {urlsplit(base).hostname}. Both computers must be on the "
                             "same network (or Tailscale), and the other one's app must be open.") from None
        token = ""
        if r.status_code == 200:
            try:
                token = str(r.json().get("token") or "")
            except ValueError:
                token = ""
        elif r.status_code in (302, 303):
            # A copy from before computers paired: a phone's cookie (reads only).
            token = r.cookies.get(COOKIE) or ""
        elif r.status_code == 403:
            raise ValueError("The other computer refused the code: it has been used or has run out "
                             "(5 minutes). Make a new one there and paste it again.")
        if not token:
            raise ValueError(f"The other computer answered {r.status_code}: not a pairing.")
        if self.secrets is not None:
            self.secrets.set(SECRET_ID, SECRET_KEY, token)
        self.url, self.token, self.source, self.enabled = base, token, "app", True
        self._save()
        log.info("paired with %s for recorded data", base)
        self._changed()

    def forget(self) -> None:
        if self.source != "app":
            return
        if self.secrets is not None:
            try:
                self.secrets.delete(SECRET_ID, SECRET_KEY)
            except Exception as e:  # noqa: BLE001
                log.warning("remote data: can't delete its token: %s", e)
        self.url, self.token, self.source, self.enabled = "", "", "", True
        if self.path and self.path.exists():
            self.path.unlink()
        log.info("forgot the pairing for recorded data")
        self._changed()

    # -- asking the other copy ---------------------------------------------
    def request(self, method: str, path: str, query: str = "", timeout: float = TIMEOUT_S,
                body: bytes | None = None, ctype: str | None = None):
        target = self.url + path + (f"?{query}" if query else "")
        headers = {"user-agent": AGENT}
        if ctype:
            headers["content-type"] = ctype
        return self.session.request(method, target, cookies={COOKIE: self.token}, headers=headers,
                                    data=body, timeout=timeout, allow_redirects=False)

    def get_json(self, path: str, params: dict | None = None, timeout: float = TIMEOUT_S) -> dict:
        """A JSON answer from the other copy; RemoteError when it can't give one."""
        try:
            r = self.session.request("GET", self.url + path, params=params or {}, cookies={COOKIE: self.token},
                                     headers={"user-agent": AGENT}, timeout=timeout, allow_redirects=False)
        except requests.RequestException as e:
            raise RemoteError(f"can't reach {self.host}") from e
        if r.status_code == 401:
            raise RemoteError(f"{self.host} doesn't know this computer any more: pair again on the About tab")
        if r.status_code != 200:
            raise RemoteError(f"{self.host} answered {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise RemoteError(f"{self.host} sent something that isn't JSON") from e

    def ping(self) -> str:
        """ok, not_paired (the other copy refuses the token), unreachable, or error."""
        try:
            r = self.request("GET", "/api/viewer", timeout=PING_TIMEOUT_S)
        except requests.RequestException:
            return "unreachable"
        if r.status_code == 200:
            return "ok"
        return "not_paired" if r.status_code == 401 else "error"

    def status(self, ping: bool = True) -> dict:
        out = {"configured": self.configured, "enabled": self.enabled, "host": self.host,
               "from": self.source}
        if self.configured and ping:
            out["status"] = self.ping()
        return out


async def _body(receive) -> bytes:
    chunks = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            break
    return b"".join(chunks)


class RemoteData:
    """ASGI middleware: recorded-data reads, and the Recorder tab, go to the
    other copy while it's on."""

    def __init__(self, app, remote: Remote, prefixes=PREFIXES, recorder=RECORDER):
        self.app, self.remote = app, remote
        self.prefixes, self.recorder = tuple(prefixes), tuple(recorder)

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or not self.remote.active
                or not forwarded(scope["method"], scope.get("path", ""), self.prefixes, self.recorder)):
            return await self.app(scope, receive, send)
        method, path = scope["method"], scope["path"]
        query = scope.get("query_string", b"").decode("latin-1")
        body, ctype = None, None
        if method in WRITES:
            body = await _body(receive)
            ctype = next((v.decode("latin-1") for k, v in scope["headers"] if k.lower() == b"content-type"),
                         None)
        try:
            r = await anyio.to_thread.run_sync(
                lambda: self.remote.request(method, path, query, body=body, ctype=ctype))
        except requests.RequestException as e:
            log.warning("remote data: %s unreachable: %s", self.remote.url, e)
            res = JSONResponse({"error": f"Can't reach {self.remote.host} for recorded data."}, 502)
            return await res(scope, receive, send)
        headers = {k: v for k, v in r.headers.items() if k.lower() in PASS_BACK}
        res = Response(r.content, status_code=r.status_code, headers=headers)
        await res(scope, receive, send)


def make_router(remote: Remote) -> APIRouter:
    router = APIRouter()

    @router.get("/api/remote")
    def status():
        return remote.status()

    @router.put("/api/remote")
    async def switch(request: Request):
        if not remote.configured:
            return JSONResponse({"error": "Not paired with another computer."}, 400)
        body = await request.json()
        remote.set_enabled(isinstance(body, dict) and bool(body.get("enabled")))
        return remote.status(ping=False)

    @router.post("/api/remote/pair")
    async def pair(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "expected JSON"}, 400)
        link = str(body.get("link") or "") if isinstance(body, dict) else ""
        try:
            await anyio.to_thread.run_sync(remote.pair, link)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        return remote.status()

    @router.delete("/api/remote")
    def forget():
        if remote.source == "settings":
            return JSONResponse({"error": "This one is set in settings.toml: remove the [remote] "
                                          "section there."}, 400)
        remote.forget()
        return remote.status(ping=False)

    return router
