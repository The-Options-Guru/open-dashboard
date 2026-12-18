"""The Chat tab's routes, at /api/m/chat/.

    messages  GET ?v=: the chat channel's latest messages, oldest first, and
              how the link to the chat is ("live", "connecting", or why not);
              {"same": true} when nothing changed since version `v`; or
              {"signedIn": false} when this copy has no unlock to speak with
              (a copy run from source that never signed in)
    send      POST {"text"}: post it in the channel under the member's
              Discord name

The chat is one channel of the Discord server. The app never talks to
Discord: it holds one WebSocket to the license service's chat room
(license-service/, /chat/socket), opened with this copy's unlock token, which
says who the member is. The room sends the channel's messages whenever they
change, and posts the member's own through a webhook, checking each time
that they are still in the server, still have the role and aren't timed
out. Nothing is stored here: the messages live in Discord, where they are
moderated.

The link (ChatLink) is this tab's job. It is open only while a page is
looking: the page asks `messages` every couple of seconds (a call to this
machine, which costs nothing), and a link nobody has asked of for
IDLE_S closes. Each connection is one request against the service's daily
allowance, so a link that fails waits longer before every new try.
"""

import json
import logging
import threading
import time

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

log = logging.getLogger("open-dashboard")

MAX_CHARS = 1500         # the service's CHAT_MAX
IDLE_S = 90              # no page asking for this long: the link closes
SEND_TIMEOUT_S = 20
RETRY_S = (5, 15, 60, 300)       # waits after a link fails, the last one from then on
RETRY_OFF_S = 300                # after "chat isn't switched on"
STEADY_S = 60                    # a link that lasted this long starts the waits over
EXPIRED_CLOSE = 4001             # the room's close code for a token that ran out

LIVE, CONNECTING, IDLE = "live", "connecting", "idle"

# What the service may answer instead, as the page says it.
ERRORS = {
    "unavailable": "Chat isn't switched on yet.",
    "unreachable": "Couldn't reach the chat. Check your internet connection; it keeps trying.",
    "invalid": "This computer's unlock isn't one the chat accepts. Sign out on the About tab and sign in again.",
    "expired": "This computer's unlock has run out. Sign out on the About tab and sign in again.",
    "not_member": "Your Discord account doesn't have a member role, so it can't post.",
    "not_in_server": "Your Discord account isn't in the server, so it can't post.",
    "timed_out": "Your Discord account is timed out in the server, so it can't post for now.",
    "slow_down": "Too fast. Wait a couple of seconds and send it again.",
    "empty": "There's nothing to send.",
    "too_long": f"That's too long: a message can be up to {MAX_CHARS} characters.",
    "discord": "Discord didn't answer. Try again in a minute.",
    "not_live": "The chat isn't connected yet. Try again in a moment.",
    "no_answer": "The chat didn't confirm the message. Check the list before sending it again.",
}


def _connect(url: str, token: str):
    """A WebSocket to the room: the websockets library's, with the token."""
    from websockets.sync.client import connect
    return connect(url, additional_headers={"Authorization": "Bearer " + token},
                   open_timeout=20, ping_interval=30, ping_timeout=30, max_size=2 ** 20)


def _refusal(e: Exception) -> str | None:
    """Why the service refused the connection (its {"error"}), or None when
    it simply couldn't be reached."""
    response = getattr(e, "response", None)
    if response is None:
        return None
    try:
        code = json.loads(response.body or b"{}").get("error")
    except (ValueError, AttributeError):
        code = None
    return str(code) if code else "discord"


class ChatLink:
    """The one WebSocket to the chat room, held while a page is looking.

    state: "idle" (no page looking), "connecting", "live", or an ERRORS code
    when the last try failed. `version` goes up whenever the messages or
    the state change, so a page asks for news cheaply.
    """

    def __init__(self, license, connect=_connect, clock=time.time, retry=RETRY_S):
        self.license, self._connect, self.clock, self.retry = license, connect, clock, retry
        self.lock = threading.Lock()
        self.messages: list = []
        self.state = IDLE
        self.version = 0
        self.connects = 0                # connections tried, for the tests and the log
        self._asked = 0.0                # when a page last asked
        self._ws = None
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()   # a page is looking again: cut a wait short
        self._n = 0
        self._waiting: dict[int, tuple[threading.Event, dict]] = {}

    # -- what the routes use --------------------------------------------------

    def looked(self) -> None:
        """A page asked: keep the link open, opening it when it isn't."""
        with self.lock:
            idle = self.clock() - self._asked > IDLE_S
            self._asked = self.clock()
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._set(CONNECTING)
                self._thread = threading.Thread(target=self._run, name="chat-link", daemon=True)
                self._thread.start()
            elif idle:
                self._wake.set()

    def send(self, text: str) -> str:
        """Post `text`: "" when the room took it, else an ERRORS code."""
        with self.lock:
            ws = self._ws
            if ws is None or self.state != LIVE:
                return "not_live"
            self._n += 1
            n, done, answer = self._n, threading.Event(), {}
            self._waiting[n] = (done, answer)
        try:
            ws.send(json.dumps({"type": "send", "text": text, "n": n}))
            if not done.wait(SEND_TIMEOUT_S):
                return "no_answer"
            return "" if answer.get("type") == "sent" else str(answer.get("code") or "discord")
        except Exception as e:   # the link dropped under it
            log.warning("chat: couldn't send: %s", e)
            return "unreachable"
        finally:
            with self.lock:
                self._waiting.pop(n, None)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    # -- the link ---------------------------------------------------------------

    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.version += 1

    def _wanted(self) -> bool:
        return not self._stop.is_set() and self.clock() - self._asked <= IDLE_S

    def _url(self) -> str:
        base = self.license.service_url.rstrip("/")
        return ("wss://" + base[len("https://"):] if base.startswith("https://")
                else "ws://" + base[len("http://"):]) + "/chat/socket"

    def _run(self) -> None:
        fails = 0
        while self._wanted():
            began = self.clock()
            why = self._once()
            if not self._wanted():
                break
            if self.clock() - began > STEADY_S:
                fails = 0
            if why == "expired" and self.license.renew() == "":
                with self.lock:
                    self._set(CONNECTING)    # a fresh unlock: back in a moment
            else:
                with self.lock:
                    self._set(why)
            # Every try is a request against the service's daily allowance,
            # so each failure in a row waits longer, whatever the reason.
            wait = RETRY_OFF_S if why == "unavailable" else self.retry[min(fails, len(self.retry) - 1)]
            fails += 1
            self._wake.clear()
            self._wake.wait(wait)    # cut short by a page coming back after a while away
        with self.lock:
            self._set(IDLE)
            self._thread = None

    def _once(self) -> str:
        """One connection, until it ends: "" when no page is looking any
        more, else an ERRORS code."""
        token = self.license.token
        if not token:
            return "invalid"
        with self.lock:
            self._set(CONNECTING)
        self.connects += 1
        try:
            ws = self._connect(self._url(), token)
        except Exception as e:
            code = _refusal(e)
            log.warning("chat: couldn't connect: %s", code or e)
            return code or "unreachable"
        with self.lock:
            self._ws = ws
        try:
            while self._wanted():
                try:
                    raw = ws.recv(timeout=5)
                except TimeoutError:
                    continue
                self._got(raw)
            return ""
        except Exception as e:
            code = getattr(getattr(e, "rcvd", None), "code", None)
            if code == EXPIRED_CLOSE:
                return "expired"
            if self._stop.is_set():      # closed from here, as the app stops
                return ""
            log.warning("chat: the link dropped: %s", e)
            return "unreachable"
        finally:
            with self.lock:
                self._ws = None
                for done, answer in self._waiting.values():
                    answer.update(type="error", code="unreachable")
                    done.set()
            try:
                ws.close()
            except Exception:
                pass

    def _got(self, raw) -> None:
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        with self.lock:
            if kind == "messages" and isinstance(msg.get("messages"), list):
                self.messages = msg["messages"]
                self.version += 1
                self._set(LIVE)
            elif kind in ("sent", "error") and msg.get("n") in self._waiting:
                done, answer = self._waiting[msg["n"]]
                answer.update(msg)
                done.set()
            elif kind == "error":            # joined, but Discord didn't answer the room
                self._set(str(msg.get("code") or "discord"))


def make_jobs(ctx):
    return {"chat_link": ChatLink(ctx.license)} if ctx.license is not None else {}


def make_router(ctx):
    router = APIRouter()
    license = ctx.license
    link = ctx.jobs.get("chat_link")

    def signed_in() -> bool:
        return bool(link is not None and license.token and license.service_url)

    def failed(code: str, status: int) -> JSONResponse:
        return JSONResponse({"error": ERRORS.get(code, "Chat didn't work (the reason is in the log)."),
                             "code": code}, status)

    @router.get("/messages")
    def messages(request: Request):
        if not signed_in():
            return {"signedIn": False, "signIn": bool(license is not None and license.can_sign_in)}
        link.looked()
        with link.lock:
            if request.query_params.get("v") == str(link.version):
                return {"signedIn": True, "same": True}
            body = {"signedIn": True, "v": link.version, "state": link.state,
                    "messages": link.messages, "max": MAX_CHARS}
            if link.state not in (LIVE, CONNECTING, IDLE):
                body["problem"] = ERRORS.get(link.state, ERRORS["discord"])
            return body

    @router.post("/send")
    def send(body: dict = Body(default={})):
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            return failed("empty", 400)
        if len(text) > MAX_CHARS:
            return failed("too_long", 400)
        if not signed_in():
            return JSONResponse({"error": "Sign in with Discord first.", "code": "signed_out"}, 401)
        link.looked()
        code = link.send(text)
        if code:
            return failed(code, {"slow_down": 429, "empty": 400, "too_long": 400, "not_member": 403,
                                 "not_in_server": 403, "timed_out": 403, "expired": 401}.get(code, 502))
        return {"ok": True}

    return router
