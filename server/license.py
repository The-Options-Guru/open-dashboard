"""Free or premium: which tabs this copy may run.

The GEX, Chain, Flow and Recorder tabs are free; every other tab is premium (`tier` in each module.toml,
server/modules.py). Premium comes from one of two places:

- **A license token**, issued by the license service when a member signs in
  with Discord (the service checks the member role). A token is
  `<payload>.<signature>`, both base64url: the payload is JSON,
  `{"v": 1, "tier": "premium", "sub": <Discord user id>, "iat": <issued,
  epoch seconds>, "exp": <good until, epoch seconds>, "mid": <machine id>}`,
  and the signature is the service's Ed25519 signature of the payload's
  base64url text. It is kept in the OS's credential store, like the
  connections' keys (connectors/saved.py). A token unlocks only:
    - the PC it was issued for (`mid`, machine_id() below),
    - versions released on or before the day it was issued
      (core/version.RELEASED), and
    - from ROLE_CHECKS_FROM on, until its `exp`. Tokens from before 0.8.92
      have no `exp`, so they stop unlocking then.
  Renewing keeps a member's token current without them doing anything:
  about once a week the app sends its token to the service's /renew, which
  looks up the member's role again and sends back a fresh token (renew()).
  That also covers a newer version, so members no longer sign in again for
  each one. Until ROLE_CHECKS_FROM `exp` doesn't matter, and a member keeps
  premium as before, even offline; from then on premium needs a current role.
- **A developer copy**: run from source rather than the installed app. The
  source isn't distributed, so a source copy is the developer's own. To see
  what a free user sees, set `[license] preview = "free"` in settings.toml.
  The installed app ignores that table.

Signing in: the page asks for start_signin()'s address and opens it in the
user's browser. The service sends the browser on to Discord, and then back to
this app's /api/license/callback with the token and the state it was given,
which finish_signin() checks before keeping the token.

What a token can't stop, and isn't meant to: anyone who edits the app. It
keeps a shared installer, or a token copied to another PC, from being enough.
"""

import base64
import hashlib
import json
import logging
import secrets as _secrets
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timezone
from urllib.parse import urlencode

from core import ed25519
from core.version import RELEASED, VERSION

log = logging.getLogger("open-dashboard")

# The license service (license-service/): its public key, and where members
# sign in. The private key never leaves the service and its owner's backup
# (license-service/make_keys.py).
PUBLIC_KEY: bytes | None = bytes.fromhex("da98bd9bf7444a5a8952f902516e69880c58d5733a180de6f9435feba164f896")
SERVICE_URL: str | None = "https://open-dashboard-license.ogdevtools.workers.dev"

TOKEN_VERSION = 1
CLOCK_SKEW_S = 300   # a token issued this far in the future still counts
# From here on a token unlocks only until its `exp`, so premium needs a
# current member role: midnight 2027-01-01 in New York (05:00 UTC).
ROLE_CHECKS_FROM = datetime(2027, 1, 1, 5, tzinfo=timezone.utc).timestamp()
RENEW_BEFORE_S = 7 * 86400   # renew a token this close to its `exp` (the service gives 14 days)
RENEW_EVERY_S = 3600         # how often to see whether renewing is due, and to retry after a failure
REFUSED_RETRY_S = 6 * 3600   # after the service says "not a member", ask again this much later
RENEW_TIMEOUT_S = 20
SIGNIN_TIMEOUT_S = 15 * 60   # how long a sign-in may take, browser to callback
SECRET_ID = ("license", "token")   # where the token is kept (connectors/saved.Secrets)

FREE, PREMIUM = "free", "premium"

# Why a token doesn't unlock this copy, for the page.
NONE, INVALID, OTHER_PC, NEWER_VERSION, EXPIRED = "none", "invalid", "other_pc", "newer_version", "expired"
# What the service may answer instead of a token, at sign-in or renewal.
NOT_MEMBER, NOT_IN_SERVER = "not_member", "not_in_server"


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _raw_machine_id() -> str | None:
    """The OS's own id for this installation, or None."""
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        if sys.platform == "darwin":
            out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                                 capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                if "IOPlatformUUID" in line:
                    return line.split('"')[-2]
            return None
        with open("/etc/machine-id", encoding="ascii") as f:
            return f.read().strip() or None
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def machine_id() -> str | None:
    """This PC, as tokens name it: a hash of the OS's id, so the id itself
    never leaves the machine. The same for every version of the app; it
    changes when Windows is reinstalled, and then the member signs in again."""
    raw = _raw_machine_id()
    if not raw:
        return None
    # Never change "open-dashboard:", or every token ever issued stops
    # matching its PC.
    return hashlib.sha256(("open-dashboard:" + raw.strip().lower()).encode()).hexdigest()[:32]


def released_at(released: str = RELEASED) -> float:
    """The start (UTC) of the day this version was released, epoch seconds."""
    day = date.fromisoformat(released)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()


def read_token(token: str, public_key: bytes | None, now: float) -> dict | None:
    """The token's claims when it is signed by `public_key`, premium and well
    formed; else None. Which PC and versions it unlocks is License's call."""
    if not public_key or not isinstance(token, str) or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    try:
        if not ed25519.verify(public_key, body.encode("ascii"), _b64decode(sig)):
            return None
        claims = json.loads(_b64decode(body))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(claims, dict) or claims.get("v") != TOKEN_VERSION or claims.get("tier") != PREMIUM:
        return None
    iat = claims.get("iat")
    if not isinstance(iat, (int, float)) or isinstance(iat, bool) or iat > now + CLOCK_SKEW_S:
        return None
    if not isinstance(claims.get("mid"), str) or not isinstance(claims.get("sub"), str):
        return None
    exp = claims.get("exp")
    if exp is not None and (not isinstance(exp, (int, float)) or isinstance(exp, bool)):
        return None
    return claims


def make_token(secret: bytes, claims: dict) -> str:
    """A signed token: for tests, and for minting one by hand with the
    service's private key."""
    body = _b64encode(json.dumps(claims, separators=(",", ":")).encode())
    return body + "." + _b64encode(ed25519.sign(secret, body.encode("ascii")))


class License:
    """Whether this copy is premium, asked on every premium request."""

    def __init__(self, settings: dict, secrets, public_key: bytes | None = None,
                 frozen: bool | None = None, clock=time.time, machine: str | None = None,
                 released: str = RELEASED, service_url: str | None = None,
                 post=None, checks_from: float = ROLE_CHECKS_FROM):
        self.frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        preview = str(settings.get("license", {}).get("preview", "")).lower()
        # A source copy is the developer's, premium unless previewing free.
        self.developer = not self.frozen and preview != FREE
        self.public_key = PUBLIC_KEY if public_key is None else public_key
        self.service_url = (SERVICE_URL if service_url is None else service_url) or None
        self.machine = machine_id() if machine is None else machine
        self.released = released_at(released)
        self.secrets, self.clock = secrets, clock
        self.checks_from = checks_from
        self._post = post   # requests.post, or a fake in tests
        self.pending: dict[str, float] = {}   # sign-in state -> when it began
        self.unsaved = False   # the last sign-in's unlock couldn't be saved (License._keep)
        self.refused: tuple[str, float] | None = None   # the service's last "no", and when
        self._stop = threading.Event()
        self._checked: tuple[str | None, dict | None, str] = (None, None, NONE)
        self._listeners = []
        self.token = self._load()

    def on_change(self, fn) -> None:
        """Call `fn` when signing in or out changes the tier."""
        self._listeners.append(fn)

    def _changed(self) -> None:
        for fn in self._listeners:
            fn()

    def _load(self) -> str | None:
        try:
            return self.secrets.get(*SECRET_ID)
        except Exception as e:   # no credential store: free, and say why
            log.warning("couldn't read the license token: %s", e)
            return None

    def check(self, token: str | None) -> tuple[dict | None, str]:
        """`token`'s claims if it unlocks this copy, else None and why not."""
        if not token:
            return None, NONE
        claims = read_token(token, self.public_key, self.clock())
        if claims is None:
            return None, INVALID
        if not self.machine or claims["mid"] != self.machine:
            return None, OTHER_PC
        if claims["iat"] + CLOCK_SKEW_S < self.released:
            return None, NEWER_VERSION
        now = self.clock()
        if now >= self.checks_from and (claims.get("exp") is None or now > claims["exp"] + CLOCK_SKEW_S):
            return None, EXPIRED
        return claims, ""

    def _current(self) -> tuple[dict | None, str]:
        # A signature check takes milliseconds, and premium is asked on every
        # request; nothing in a check changes while the token and the minute
        # don't.
        key = (self.token, int(self.clock() // 60))
        if self._checked[0] != key:
            self._checked = (key, *self.check(self.token))
        return self._checked[1], self._checked[2]

    def claims(self) -> dict | None:
        return self._current()[0]

    @property
    def premium(self) -> bool:
        return self.developer or self.claims() is not None

    @property
    def can_sign_in(self) -> bool:
        return bool(self.service_url and self.public_key and self.machine)

    def status(self) -> dict:
        """For the page: the tier, and why."""
        if self.developer:
            return {"tier": PREMIUM, "source": "developer"}
        claims, why = self._current()
        if claims:
            return {"tier": PREMIUM, "source": "license", "since": claims["iat"],
                    "until": claims.get("exp"), "checks": self.clock() >= self.checks_from}
        if why == EXPIRED and self.refused:
            why = self.refused[0]   # the service said why it didn't renew
        return {"tier": FREE, "source": why, "signIn": self.can_sign_in}

    def start_signin(self, callback: str) -> str:
        """The address to open in the browser to sign in, coming back to
        `callback` (this app's /api/license/callback). Raises ValueError."""
        if not self.can_sign_in:
            raise ValueError("Signing in isn't available in this version"
                             if self.machine else "This computer has no id to unlock it with")
        now = self.clock()
        self.pending = {s: t for s, t in self.pending.items() if now - t < SIGNIN_TIMEOUT_S}
        state = _secrets.token_urlsafe(16)
        self.pending[state] = now
        query = urlencode({"mid": self.machine, "state": state, "return": callback, "v": VERSION})
        return self.service_url.rstrip("/") + "/login?" + query

    def finish_signin(self, state: str, token: str) -> str:
        """Keep the token the service sent back. "" when this copy is now
        premium, else why not."""
        began = self.pending.get(state or "")
        if began is None or self.clock() - began >= SIGNIN_TIMEOUT_S:
            return "This sign-in wasn't started here, or took too long. Start it again from the app."
        claims, why = self.check(token)
        if claims is None:
            return {INVALID: "The unlock the sign-in sent back isn't valid.",
                    OTHER_PC: "The unlock the sign-in sent back is for another computer.",
                    NEWER_VERSION: "The unlock the sign-in sent back is older than this version.",
                    EXPIRED: "The unlock the sign-in sent back has run out. Check your computer's clock.",
                    NONE: "The sign-in sent nothing back."}[why]
        self.pending.pop(state, None)
        self.unsaved = not self._keep(token)
        log.info("premium unlocked on this computer", extra={"keep": True})
        self._changed()
        return ""

    def _keep(self, token: str) -> bool:
        """Use the token now and save it; False when the store wouldn't take
        it (Cancel on a Mac's Keychain prompt): premium until the app
        restarts, then signing in again."""
        self.token = token
        self.refused = None
        try:
            self.secrets.set(*SECRET_ID, token)
            return True
        except Exception as e:
            log.warning("couldn't save the unlock in the key store: %s", e)
            return False

    def renew_due(self) -> bool:
        """Whether to ask the service for a fresh token now: this PC has a
        genuine token of its own that has no `exp`, is near it or past it,
        or is older than this version."""
        if not self.can_sign_in or not self.token:
            return False
        now = self.clock()
        if self.refused and now - self.refused[1] < REFUSED_RETRY_S:
            return False
        claims = read_token(self.token, self.public_key, now)
        if claims is None or claims["mid"] != self.machine:
            return False
        exp = claims.get("exp")
        return (exp is None or exp - now < RENEW_BEFORE_S
                or self.check(self.token)[1] == NEWER_VERSION)

    def renew(self) -> str:
        """Ask the service for a fresh token in place of this one: "" when it
        sent one, else why not (logged; renewing tries again RENEW_EVERY_S
        later, or REFUSED_RETRY_S after a "no"). Before ROLE_CHECKS_FROM a
        "no" changes nothing; from then on the token runs out at its `exp`."""
        post = self._post
        if post is None:
            import requests
            post = requests.post
        was = self.premium
        try:
            res = post(self.service_url.rstrip("/") + "/renew", json={"token": self.token},
                       timeout=RENEW_TIMEOUT_S)
            body = res.json()
        except Exception as e:   # offline, or the service is down: try again later
            log.warning("couldn't reach the license service to renew: %s", e)
            return "unreachable"
        body = body if isinstance(body, dict) else {}
        error = body.get("error")
        if error in (NOT_MEMBER, NOT_IN_SERVER):
            self.refused = (error, self.clock())
            log.info("the license service didn't renew premium: %s", error, extra={"keep": True})
            return error
        claims, why = self.check(body.get("token"))
        if claims is None:
            log.warning("the license service's renewal didn't work (%s, %s)",
                        getattr(res, "status_code", "?"), error or why)
            return error or why
        self._keep(body["token"])
        if self.premium != was:
            self._changed()
        return ""

    def start(self) -> None:
        """Renew in the background while the app runs."""
        def run():
            if self._stop.wait(10):   # let the app finish starting first
                return
            while True:
                try:
                    if self.renew_due():
                        self.renew()
                except Exception:   # never take the dashboard down over renewing
                    log.exception("license renewal")
                if self._stop.wait(RENEW_EVERY_S):
                    return
        threading.Thread(target=run, name="license-renewal", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def clear(self) -> None:
        self.secrets.delete(*SECRET_ID)
        self.token = None
        self.refused = None
        log.info("signed out of premium on this computer", extra={"keep": True})
        self._changed()


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Open Dashboard</title><style>
body {{ font: 15px/1.5 system-ui, sans-serif; background: #0f1115; color: #e6e8eb;
       display: grid; place-items: center; min-height: 90vh; margin: 0 16px; }}
div {{ max-width: 420px; }} h1 {{ font-size: 20px; }} p {{ color: #a9afb8; }}
@media (prefers-color-scheme: light) {{ body {{ background: #f6f7f9; color: #15181d; }} p {{ color: #4a5160; }} }}
</style></head><body><div><h1>{title}</h1><p>{text}</p></div></body></html>"""

# What the service may send back as `error` instead of a token.
SERVICE_ERRORS = {
    NOT_MEMBER: "Your Discord account doesn't have the member role in the server.",
    NOT_IN_SERVER: "Your Discord account isn't in the server.",
    "denied": "The Discord sign-in was cancelled.",
}


def make_router(license: License):
    """/api/license: the tier and why (GET), signing in (POST signin, then the
    browser comes back to GET callback), and signing out (POST signout)."""
    from html import escape

    from fastapi import APIRouter, Request
    from fastapi.responses import HTMLResponse, JSONResponse

    router = APIRouter()

    def page(title: str, text: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(_PAGE.format(title=escape(title), text=escape(text)), status)

    @router.get("/api/license")
    def status():
        return license.status()

    @router.post("/api/license/signin")
    def signin(request: Request):
        try:
            return {"url": license.start_signin(str(request.base_url) + "api/license/callback")}
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)

    @router.get("/api/license/callback")
    def callback(state: str = "", token: str = "", error: str = ""):
        if error:
            return page("Not unlocked", SERVICE_ERRORS.get(error, "The sign-in didn't work.") +
                        " You can close this tab.", 403)
        why = license.finish_signin(state, token)
        if why:
            return page("Not unlocked", why, 400)
        if license.unsaved:
            return page("Unlocked for now", "Every tab is unlocked until Open Dashboard closes, but the "
                        "unlock couldn't be saved: the computer's key store said no (on a Mac, the "
                        "Keychain prompt was cancelled). Sign in again after the next start.")
        return page("Unlocked", "Every tab is unlocked on this computer. You can close this tab "
                    "and go back to Open Dashboard.")

    @router.post("/api/license/signout")
    def signout():
        license.clear()
        return license.status()

    return router


class PremiumRequired(Exception):
    """A premium module's route asked for by a free copy (answered 402)."""

    def __init__(self, module: str):
        super().__init__(f"{module} is part of Premium")
        self.module = module
