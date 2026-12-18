"""The Chat tab (modules/chat/): its link to the chat room, against a fake
WebSocket, and its routes.

    python -m unittest discover -s tests -t .
"""

import json
import queue
import threading
import time
import unittest
from pathlib import Path

from server.modules import ModuleContext, _load_code, discover

ROOT = Path(__file__).resolve().parent.parent
MESSAGES = [{"id": "1", "at": 1794668400, "name": "Bob", "text": "calls look heavy", "app": True}]
MODULE = next(m for m in discover(ROOT / "modules") if m.name == "chat")
api = _load_code(MODULE)


class FakeLicense:
    service_url = "https://license.example/"
    can_sign_in = True

    def __init__(self, token="a-token", renews=""):
        self.token, self.renews, self.renewed = token, renews, 0

    def renew(self):
        self.renewed += 1
        return self.renews


class Closed(Exception):
    """The room closed the socket, as the websockets library says it."""

    def __init__(self, code):
        super().__init__(f"closed {code}")
        self.rcvd = type("Close", (), {"code": code})()


class Refused(Exception):
    """The service answered the handshake with an error instead."""

    def __init__(self, code):
        super().__init__("refused")
        self.response = type("Response", (), {"body": json.dumps({"error": code}).encode()})()


class FakeSocket:
    """The room's end of the link: `say` what the room sends; `answer` is
    how it answers a send (by its text)."""

    def __init__(self, answer=None):
        self.inbox, self.sent, self.closed, self.answer = queue.Queue(), [], False, answer

    def say(self, **msg):
        self.inbox.put(json.dumps(msg))

    def drop(self, code=1006):
        self.inbox.put(Closed(code))

    def recv(self, timeout=None):
        try:
            got = self.inbox.get(timeout=0.02)
        except queue.Empty:
            raise TimeoutError
        if isinstance(got, Exception):
            raise got
        return got

    def send(self, raw):
        msg = json.loads(raw)
        self.sent.append(msg)
        if self.answer:
            self.say(n=msg["n"], **self.answer(msg["text"]))

    def close(self):
        self.closed = True


class Room:
    """What connecting gets, one per try: a FakeSocket, or an exception."""

    def __init__(self, *tries):
        self.tries, self.calls = list(tries), []

    def __call__(self, url, token):
        self.calls.append((url, token))
        got = self.tries.pop(0) if len(self.tries) > 1 else self.tries[0]
        if isinstance(got, Exception):
            raise got
        return got


def until(what, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.01)
    return False


class Linked(unittest.TestCase):
    def link(self, room, license=None, retry=(0.05, 0.05)):
        link = api.ChatLink(license or FakeLicense(), connect=room, retry=retry)
        self.addCleanup(link.stop)
        return link

    def test_it_connects_when_a_page_looks_and_keeps_the_rooms_list(self):
        ws = FakeSocket()
        room = Room(ws)
        link = self.link(room)
        self.assertEqual((link.state, room.calls), ("idle", []))
        link.looked()
        ws.say(type="messages", messages=MESSAGES)
        self.assertTrue(until(lambda: link.state == "live"))
        self.assertEqual(link.messages, MESSAGES)
        self.assertEqual(room.calls, [("wss://license.example/chat/socket", "a-token")])
        link.looked()
        link.looked()
        self.assertEqual(link.connects, 1, "one link, however often a page asks")

    def test_it_closes_when_no_page_has_looked_for_a_while(self):
        ws = FakeSocket()
        now = [1000.0]
        link = api.ChatLink(FakeLicense(), connect=Room(ws), clock=lambda: now[0])
        self.addCleanup(link.stop)
        link.looked()
        ws.say(type="messages", messages=MESSAGES)
        self.assertTrue(until(lambda: link.state == "live"))
        now[0] += api.IDLE_S + 1
        self.assertTrue(until(lambda: link.state == "idle" and ws.closed))
        self.assertEqual(link.connects, 1)

    def test_sending_waits_for_the_rooms_answer(self):
        ws = FakeSocket(answer=lambda text: {"type": "sent"} if text == "hi" else {"type": "error", "code": "timed_out"})
        link = self.link(Room(ws))
        self.assertEqual(link.send("hi"), "not_live")
        link.looked()
        ws.say(type="messages", messages=[])
        self.assertTrue(until(lambda: link.state == "live"))
        self.assertEqual(link.send("hi"), "")
        self.assertEqual(link.send("again"), "timed_out")
        self.assertEqual([m["text"] for m in ws.sent], ["hi", "again"])
        self.assertNotEqual(ws.sent[0]["n"], ws.sent[1]["n"])

    def test_a_send_under_way_when_the_link_drops_says_so(self):
        ws = FakeSocket()
        link = self.link(Room(ws, FakeSocket()))
        link.looked()
        ws.say(type="messages", messages=[])
        self.assertTrue(until(lambda: link.state == "live"))
        threading.Timer(0.1, ws.drop).start()
        self.assertEqual(link.send("hi"), "unreachable")

    def test_a_dropped_link_comes_back_and_each_failure_waits(self):
        first, second = FakeSocket(), FakeSocket()
        room = Room(first, OSError("offline"), second)
        link = self.link(room)
        link.looked()
        first.say(type="messages", messages=MESSAGES)
        self.assertTrue(until(lambda: link.state == "live"))
        first.drop()
        self.assertTrue(until(lambda: link.connects == 3))
        second.say(type="messages", messages=[])
        self.assertTrue(until(lambda: link.state == "live" and link.messages == []))

    def test_failures_dont_hammer_the_service(self):
        room = Room(OSError("offline"))
        link = self.link(room, retry=(0.05, 30))
        link.looked()
        self.assertTrue(until(lambda: link.connects == 2))
        for _ in range(20):
            link.looked()
            time.sleep(0.01)
        self.assertEqual((link.connects, link.state), (2, "unreachable"))

    def test_what_the_service_refuses_is_said(self):
        link = self.link(Room(Refused("unavailable")))
        link.looked()
        self.assertTrue(until(lambda: link.state == "unavailable"))

    def test_an_unlock_that_ran_out_is_renewed(self):
        ws = FakeSocket()
        lic = FakeLicense()
        link = self.link(Room(Refused("expired"), ws), lic)
        link.looked()
        ws.say(type="messages", messages=MESSAGES)
        self.assertTrue(until(lambda: link.state == "live"))
        self.assertEqual(lic.renewed, 1)
        # And one the room closes for, mid-conversation:
        ws2 = FakeSocket()
        link._connect = Room(ws2)
        ws.drop(api.EXPIRED_CLOSE)
        self.assertTrue(until(lambda: lic.renewed == 2))
        # One the service won't renew is said, not retried at once.
        lic2 = FakeLicense(renews="not_member")
        link2 = self.link(Room(Refused("expired")), lic2, retry=(30, 30))
        link2.looked()
        self.assertTrue(until(lambda: link2.state == "expired"))
        self.assertEqual(link2.connects, 1)


def body(res):
    return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)


def request(v=None):
    return type("Request", (), {"query_params": {} if v is None else {"v": str(v)}})()


class Routes(unittest.TestCase):
    def routes(self, license, ws=None):
        ctx = ModuleContext(None, None, {}, license=license)
        jobs = api.make_jobs(ctx)
        if jobs:
            jobs["chat_link"]._connect = Room(ws or FakeSocket())
            self.addCleanup(jobs["chat_link"].stop)
        ctx.jobs.update(jobs)
        router = api.make_router(ctx)
        return {r.path: r.endpoint for r in router.routes}, jobs.get("chat_link")

    def test_messages_and_only_news(self):
        ws = FakeSocket()
        r, link = self.routes(FakeLicense(), ws)
        first = r["/messages"](request())
        self.assertEqual((first["signedIn"], first["state"], first["messages"]), (True, "connecting", []))
        ws.say(type="messages", messages=MESSAGES)
        self.assertTrue(until(lambda: link.state == "live"))
        got = r["/messages"](request(first["v"]))
        self.assertEqual((got["state"], got["messages"], got["max"]), ("live", MESSAGES, 1500))
        self.assertEqual(r["/messages"](request(got["v"])), {"signedIn": True, "same": True})

    def test_a_problem_is_said_in_words(self):
        r, link = self.routes(FakeLicense())
        link._connect = Room(Refused("unavailable"))
        r["/messages"](request())
        self.assertTrue(until(lambda: link.state == "unavailable"))
        self.assertEqual(r["/messages"](request())["problem"], "Chat isn't switched on yet.")

    def test_a_copy_that_never_signed_in_is_asked_to(self):
        r, link = self.routes(FakeLicense(token=None))
        self.assertEqual(r["/messages"](request()), {"signedIn": False, "signIn": True})
        self.assertEqual(body(r["/send"]({"text": "hi"}))[0], 401)
        self.assertEqual(link.connects, 0)
        r, _ = self.routes(None)
        self.assertEqual(r["/messages"](request()), {"signedIn": False, "signIn": False})

    def test_sending(self):
        ws = FakeSocket(answer=lambda text: {"type": "sent"} if text == "hello" else {"type": "error", "code": "slow_down"})
        r, link = self.routes(FakeLicense(), ws)
        r["/messages"](request())
        ws.say(type="messages", messages=[])
        self.assertTrue(until(lambda: link.state == "live"))
        self.assertEqual(body(r["/send"]({"text": "  hello  "})), (200, {"ok": True}))
        status, answer = body(r["/send"]({"text": "more"}))
        self.assertEqual((status, answer["code"]), (429, "slow_down"))
        self.assertNotIn("slow_down", answer["error"])   # words, not the code
        for text, code in [("   ", "empty"), (None, "empty"), (5, "empty"), ("x" * 1501, "too_long")]:
            status, answer = body(r["/send"]({"text": text}))
            self.assertEqual((status, answer["code"]), (400, code))
        self.assertEqual([m["text"] for m in ws.sent], ["hello", "more"])


class Module(unittest.TestCase):
    def test_chat_is_premium_and_needs_no_connection(self):
        self.assertEqual((MODULE.error, MODULE.tier, MODULE.requires), ("", "members", []))


if __name__ == "__main__":
    unittest.main()
