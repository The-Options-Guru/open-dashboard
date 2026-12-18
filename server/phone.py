"""Watching the dashboard from a phone (Premium).

The app's own server listens on this computer only (127.0.0.1). When the
member switches phone access on (About tab), a second listener starts on
every network address, on its own port ([phone] port in settings.toml,
8788 by default), in front of the same app. Only paired phones get through
it, and only to watch:

- **Pairing.** The About tab asks for a pairing link (POST /api/phone/pair)
  and shows it as a QR code. The link holds a one-time code, good for
  PAIR_TIMEOUT_S. The phone opening it gets a cookie holding a random token;
  only the token's hash is kept (PATHS.phones). Removing a phone on the
  About tab forgets its hash, and its cookie stops working.
- **Watch only.** The phone listener answers GET and HEAD only, so nothing
  can be saved, sent or changed from a phone (no settings, no Ask AI, no
  chat messages), and refuses the routes that hold this computer's setup
  (BLOCKED): connections and keys, signing in, updates, logs, phone pairing.
  Reading a tab still asks the member's data connections for what it shows,
  as it does on the computer: a phone looking at another symbol loads that
  symbol, through the same throttles (server/gex_refresh.py).
- **Computers.** Another copy of the app pairs through the same link, as a
  computer (server/remote.py): its /pair asks with kind=computer and gets
  its token back as JSON, not as a cookie. It reads the recordings as a
  phone would, and it alone may change something here: the Recorder tab
  (COMPUTER_WRITES), so the computer it shows on can run this one's
  recorder. Its token never reaches a browser.
- **Premium.** The listener runs only while this copy is premium, and every
  request checks again.

Away from home the phone reaches the computer over the member's own private
network (Tailscale, on the computer or on the home router): nothing goes
through any server of ours. The phone's cookie belongs to the address it
paired on, so a phone that uses two addresses pairs on each.

    GET    /api/viewer        {"phone": false} here; the phone listener
                              answers {"phone": true} itself (js/shell.js)
    GET    /api/phone         on or off, the listener, addresses, phones
    PUT    /api/phone         {enabled}
    POST   /api/phone/pair    {address}: a pairing link and its QR code
    DELETE /api/phone/{id}    forget a phone
"""

import asyncio
import hashlib
import ipaddress
import json
import logging
import secrets
import socket
import threading
import time
from html import escape
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs

import uvicorn
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core import qr

log = logging.getLogger("open-dashboard")

DEFAULT_PORT = 8788
PAIR_TIMEOUT_S = 5 * 60
COOKIE = "od_phone"
COOKIE_MAX_AGE_S = 400 * 86400   # the longest a browser keeps a cookie
SEEN_SAVE_EVERY_S = 300          # "last seen" is written at most this often
SAFE_METHODS = {"GET", "HEAD"}

# Routes a phone never reaches. /api/connections itself stays: the page
# reads which connections exist (names, no settings or keys) to label sources.
BLOCKED = ("/api/connections/", "/api/about/diagnostics", "/api/updates", "/api/license/",
           "/api/phone", "/api/tape", "/api/remote")

# What a paired computer (not a phone) may change: this copy's recorder.
COMPUTER_WRITES = ("/api/m/recorder/", "/api/m/gex/watch")
COMPUTER, PHONE = "computer", "phone"

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def device_name(user_agent: str) -> str:
    """'iPhone, Safari', from a browser's User-Agent, for the list of phones."""
    ua = user_agent or ""
    device = next((name for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"),
                                          ("Android", "Android"), ("Macintosh", "Mac"),
                                          ("Windows", "Windows"), ("Linux", "Linux"))
                   if key in ua), "Unknown device")
    browser = next((name for key, name in (("EdgA", "Edge"), ("Edg/", "Edge"), ("SamsungBrowser", "Samsung Internet"),
                                           ("Firefox", "Firefox"), ("FxiOS", "Firefox"), ("CriOS", "Chrome"),
                                           ("Chrome", "Chrome"), ("Safari", "Safari"))
                    if key in ua), "")
    return f"{device}, {browser}" if browser else device


def addresses() -> list[dict]:
    """This computer's network addresses a phone could use, the likeliest
    first: Tailscale's (works at home and away), then the home network's,
    the one the computer goes online through before others (a virtual
    machine's adapter, say)."""
    found: set[str] = set()
    main = ""
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:
        # The address the computer would reach the internet from. UDP
        # "connects" send nothing.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            main = s.getsockname()[0]
            found.add(main)
    except OSError:
        pass
    out = []
    for a in found:
        ip = ipaddress.ip_address(a)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        kind = "tailscale" if ip in TAILSCALE else "home" if ip.is_private else "other"
        out.append({"address": a, "kind": kind})
    order = {"tailscale": 0, "home": 1, "other": 2}
    return sorted(out, key=lambda e: (order[e["kind"]], e["address"] != main, e["address"]))


class Phones:
    """The switch, the paired phones and the one pairing code in waiting,
    kept in `path` (JSON): {"enabled": bool, "phones": [{id, name, address,
    hash, paired, seen}]}."""

    def __init__(self, path: Path, clock=time.time):
        self.path = path
        self.clock = clock
        self.lock = threading.Lock()
        self.pending: tuple[str, str, float] | None = None   # (code hash, address, made)
        self.enabled = False
        self.phones: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("couldn't read %s: %s", self.path, e)
            return
        if isinstance(data, dict):
            self.enabled = data.get("enabled") is True
            self.phones = [p for p in data.get("phones") or []
                           if isinstance(p, dict) and isinstance(p.get("hash"), str) and p.get("id")]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled": self.enabled, "phones": self.phones}, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)

    def set_enabled(self, on: bool) -> None:
        with self.lock:
            self.enabled = bool(on)
            if not on:
                self.pending = None
            self._save()

    def start_pairing(self, address: str) -> str:
        """A new one-time code for a phone to pair with at `address`; any
        earlier code stops working."""
        code = secrets.token_urlsafe(16)
        with self.lock:
            self.pending = (_hash(code), address, self.clock())
        return code

    def pair(self, code: str, user_agent: str, kind: str = PHONE, name: str = "") -> str | None:
        """A new phone's (or computer's) token, or None when `code` isn't
        the code in waiting or has run out. A code pairs one device."""
        with self.lock:
            p = self.pending
            if (not p or not code or not secrets.compare_digest(p[0], _hash(code))
                    or self.clock() - p[2] > PAIR_TIMEOUT_S):
                return None
            self.pending = None
            token = secrets.token_urlsafe(32)
            now = int(self.clock())
            computer = kind == COMPUTER
            label = (f"Computer: {_clean(name) or 'unnamed'}" if computer else device_name(user_agent))
            self.phones.append({"id": secrets.token_hex(6), "name": label, "kind": COMPUTER if computer else PHONE,
                                "address": p[1], "hash": _hash(token), "paired": now, "seen": now})
            self._save()
            return token

    def phone(self, token: str | None) -> dict | None:
        """The paired phone holding `token`, if any; notes when it was seen."""
        if not token:
            return None
        h = _hash(token)
        with self.lock:
            for p in self.phones:
                if secrets.compare_digest(p["hash"], h):
                    now = int(self.clock())
                    if now - p.get("seen", 0) >= SEEN_SAVE_EVERY_S:
                        p["seen"] = now
                        try:
                            self._save()
                        except OSError as e:
                            log.warning("couldn't save %s: %s", self.path, e)
                    return p
        return None

    def remove(self, phone_id: str) -> bool:
        with self.lock:
            kept = [p for p in self.phones if p["id"] != phone_id]
            if len(kept) == len(self.phones):
                return False
            self.phones = kept
            self._save()
            return True

    def waiting(self) -> bool:
        """A pairing code is out and hasn't run out."""
        p = self.pending
        return bool(p and self.clock() - p[2] <= PAIR_TIMEOUT_S)

    def listed(self) -> list[dict]:
        return [{**{k: p.get(k) for k in ("id", "name", "address", "paired", "seen")},
                 "kind": p.get("kind") or PHONE} for p in self.phones]


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Open Dashboard</title><style>
body{{font:16px/1.5 system-ui,sans-serif;margin:0;padding:32px 20px;background:#111418;color:#e6e8eb}}
main{{max-width:420px;margin:0 auto}}h1{{font-size:20px;margin:0 0 12px}}p{{color:#aab1ba}}
</style></head><body><main><h1>{title}</h1><p>{text}</p></main></body></html>"""


def _clean(name: str) -> str:
    """A computer's name as it gave it, safe to list: letters, digits and a
    few marks, at most 40."""
    return "".join(c for c in str(name or "") if c.isalnum() or c in " -_.")[:40].strip()


def _cookie(headers: dict) -> str | None:
    raw = headers.get("cookie")
    if not raw:
        return None
    c = SimpleCookie()
    try:
        c.load(raw)
    except Exception:
        return None
    m = c.get(COOKIE)
    return m.value if m else None


def _set_cookie(token: str) -> bytes:
    """The phone's cookie. Strict: sent only when the phone itself opens the
    dashboard, never when another website sends it there. The app's own
    guard can't tell those apart here (server/guard.py goes by Sec-Fetch-Site,
    which browsers send only to https and localhost, not to http://192.168...),
    so a page open on the phone could otherwise have sent it to a GET that
    calls the member's provider (the GEX refresh)."""
    return f"{COOKIE}={token}; Max-Age={COOKIE_MAX_AGE_S}; Path=/; HttpOnly; SameSite=Strict".encode()


class PhoneGate:
    """The phone listener's front door (ASGI): pairing, then paired phones
    only, then watching only, in front of the app."""

    def __init__(self, app, phones: Phones, premium):
        self.app, self.phones, self.premium = app, phones, premium

    @staticmethod
    async def _send(send, status: int, body: bytes, ctype: str, extra=()) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()), (b"cache-control", b"no-store"),
                                *extra]})
        await send({"type": "http.response.body", "body": body})

    async def _refuse(self, send, path: str, status: int, title: str, text: str) -> None:
        if path.startswith("/api/"):
            await self._send(send, status, json.dumps({"error": text}).encode(), "application/json")
        else:
            await self._send(send, status, _PAGE.format(title=escape(title), text=escape(text)).encode(),
                             "text/html; charset=utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if not self.premium():
            return await self._refuse(send, path, 403, "Premium only",
                                      "Watching from a phone is part of Premium.")
        if path == "/pair":
            q = parse_qs(scope.get("query_string", b"").decode("latin-1"))
            code = q.get("code", [""])[0]
            computer = q.get("kind", [""])[0] == COMPUTER
            token = self.phones.pair(code, headers.get("user-agent", ""), COMPUTER if computer else PHONE,
                                     q.get("name", [""])[0])
            if not token:
                return await self._refuse(send, path, 403, "Not paired",
                                          "This pairing code has been used or has run out. On your "
                                          "computer, choose Pair a phone again and scan the new code.")
            if computer:
                return await self._send(send, 200, json.dumps({"token": token}).encode(), "application/json")
            return await self._send(send, 303, b"", "text/plain",
                                    [(b"location", b"/"), (b"set-cookie", _set_cookie(token))])
        token = _cookie(headers)
        phone = self.phones.phone(token)
        if phone is None:
            return await self._refuse(send, path, 401, "This phone isn't paired",
                                      "On your computer, open Open Dashboard's About tab, choose "
                                      "Pair a phone, and scan the code with this phone.")
        if path == "/api/viewer":
            return await self._send(send, 200, json.dumps({"phone": True, "name": phone["name"]}).encode(),
                                    "application/json")
        writes = phone.get("kind") == COMPUTER and path.startswith(COMPUTER_WRITES)
        if scope["method"] not in SAFE_METHODS and not writes:
            return await self._refuse(send, path, 403, "Watch only",
                                      "A phone can only watch: make changes on the computer.")
        if path.startswith(BLOCKED) or path == "/api/license/callback":
            return await self._refuse(send, path, 403, "Not from a phone",
                                      "This part of Open Dashboard is only on the computer.")
        if path == "/":
            # A phone paired before the cookie was Strict gets it again as it
            # opens the page, so it needn't pair again.
            inner = send

            async def send(message):
                if message["type"] == "http.response.start":
                    message = {**message, "headers": [*message.get("headers", []),
                                                      (b"set-cookie", _set_cookie(token))]}
                await inner(message)
        await self.app(scope, receive, send)


class PhoneAccess:
    """The switch and the listener: runs while switched on and premium."""

    def __init__(self, app, phones: Phones, premium, port: int = DEFAULT_PORT, host: str = "0.0.0.0"):
        self.phones, self.premium, self.port, self.host = phones, premium, port, host
        self.gate = PhoneGate(app, phones, premium)
        self.lock = threading.Lock()
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None
        self.error = ""

    @property
    def listening(self) -> bool:
        return bool(self.server and self.server.started and self.thread and self.thread.is_alive())

    def sync(self) -> None:
        """Start or stop the listener to match the switch and the tier."""
        with self.lock:
            want = self.phones.enabled and self.premium()
            running = self.thread is not None and self.thread.is_alive()
            if want and not running:
                self._start()
            elif not want and running:
                self._stop()

    def stop(self) -> None:
        with self.lock:
            self._stop()

    def _start(self) -> None:
        self.error = ""
        # lifespan off: the app's startup (the recorders) runs once, in the
        # app's own server.
        config = uvicorn.Config(self.gate, host=self.host, port=self.port, log_level="warning",
                                lifespan="off")
        server = uvicorn.Server(config)

        def run():
            try:
                server.run()
            except BaseException as e:   # a port in use ends in SystemExit
                self.error = f"couldn't listen on port {self.port}: {e or 'in use'}"
            if not server.started and not self.error:
                self.error = f"couldn't listen on port {self.port} (another program may be using it)"
            if self.error:
                log.warning("phone access: %s", self.error)

        self.server = server
        self.thread = threading.Thread(target=run, name="phone-listener", daemon=True)
        self.thread.start()

    def _stop(self) -> None:
        if self.server:
            self.server.should_exit = True
        if self.thread:
            self.thread.join(timeout=5)
        self.server = self.thread = None

    def status(self) -> dict:
        return {"enabled": self.phones.enabled, "premium": bool(self.premium()), "port": self.port,
                "listening": self.listening, "error": self.error, "addresses": addresses(),
                "phones": self.phones.listed(), "waiting": self.phones.waiting()}


def qr_rows(text: str) -> list[str]:
    """`text`'s QR code as rows of "1" (dark) and "0", for the page to draw."""
    return ["".join("1" if v else "0" for v in row) for row in qr.encode(text)]


def make_router(access: PhoneAccess) -> APIRouter:
    router = APIRouter()

    @router.get("/api/viewer")
    def viewer():
        return {"phone": False}

    @router.get("/api/phone")
    def status():
        return access.status()

    @router.put("/api/phone")
    async def switch(request: Request):
        body = await request.json()
        on = isinstance(body, dict) and body.get("enabled") is True
        if on and not access.premium():
            return JSONResponse({"error": "Watching from a phone is part of Premium.", "premium": True}, 402)
        access.phones.set_enabled(on)
        access.sync()
        # Give the listener a moment, so the answer says whether it started.
        for _ in range(20):
            if not on or access.listening or access.error:
                break
            await asyncio.sleep(0.1)
        return access.status()

    @router.post("/api/phone/pair")
    async def pair(request: Request):
        body = await request.json()
        address = str(body.get("address") or "") if isinstance(body, dict) else ""
        if address not in {a["address"] for a in addresses()}:
            return JSONResponse({"error": "That isn't one of this computer's addresses."}, 400)
        if not access.listening:
            return JSONResponse({"error": "Switch phone access on first."}, 409)
        code = access.phones.start_pairing(address)
        url = f"http://{address}:{access.port}/pair?code={code}"
        return {"url": url, "qr": qr_rows(url), "expiresIn": PAIR_TIMEOUT_S}

    @router.delete("/api/phone/{phone_id}")
    def remove(phone_id: str):
        if not access.phones.remove(phone_id):
            return JSONResponse({"error": "no such phone"}, 404)
        return access.status()

    return router
