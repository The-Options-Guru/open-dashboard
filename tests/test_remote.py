"""Recorded data read from another copy on the home network (server/remote.py).

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.remote import Remote, RemoteData, RemoteError, forwarded, forwards, make_router, pairing_link


class FakeResponse:
    def __init__(self, status=200, body=b'{"ok": true}', ctype="application/json", cookies=None):
        self.status_code, self.content = status, body
        self.headers = {"Content-Type": ctype, "Set-Cookie": "x=1", "Content-Length": "999"}
        self.cookies = cookies or {}

    def json(self):
        return json.loads(self.content)


class FakeSecrets:
    def __init__(self):
        self.kept = {}

    def get(self, cid, key):
        return self.kept.get((cid, key))

    def set(self, cid, key, value):
        self.kept[(cid, key)] = value

    def delete(self, cid, key):
        self.kept.pop((cid, key), None)


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response or FakeResponse(), error, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if self.error:
            raise self.error
        return self.response


async def local_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"local"})


def call(mw, path, method="GET", query=b"", body=b"", headers=()):
    sent = []

    async def receive():
        return {"type": "http.request", "body": body}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "query_string": query, "headers": list(headers)}
    asyncio.run(mw(scope, receive, send))
    start = sent[0]
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return start["status"], dict(start["headers"]), body


class RemoteDataTest(unittest.TestCase):
    def test_which_paths_go_remote(self):
        self.assertTrue(forwards("/api/m/flow/minutes"))
        self.assertTrue(forwards("/api/m/gex/gex-history"))
        self.assertTrue(forwards("/api/m/gex/gex-sessions"))
        self.assertFalse(forwards("/api/m/gex/snapshot"))     # live data stays here
        self.assertFalse(forwards("/api/m/flow/option-volume"))  # built here by /api/m/gex/refresh
        self.assertTrue(forwards("/api/m/flow/volume-history"))
        self.assertFalse(forwards("/api/m/chain/chain"))
        self.assertFalse(forwards("/api/connections"))

    def test_off_without_a_url(self):
        session = FakeSession()
        status, _, body = call(RemoteData(local_app, Remote(session=session)), "/api/m/flow/minutes")
        self.assertEqual((status, body), (200, b"local"))
        self.assertEqual(session.calls, [])

    def test_forwards_with_query_and_cookie(self):
        session = FakeSession()
        mw = RemoteData(local_app, Remote("http://recorder-pc:8788/", "tok", session=session))
        status, headers, body = call(mw, "/api/m/flow/minutes", query=b"symbol=SPX&since=5")
        self.assertEqual((status, body), (200, b'{"ok": true}'))
        self.assertEqual(headers[b"content-type"], b"application/json")
        self.assertNotIn(b"set-cookie", headers)
        method, url, kw = session.calls[0]
        self.assertEqual((method, url), ("GET", "http://recorder-pc:8788/api/m/flow/minutes?symbol=SPX&since=5"))
        self.assertEqual(kw["cookies"], {"od_phone": "tok"})

    def test_the_recorder_tab_goes_remote_changes_included(self):
        for method in ("GET", "PUT", "POST", "DELETE"):
            self.assertTrue(forwarded(method, "/api/m/recorder/symbols"), method)
            self.assertTrue(forwarded(method, "/api/m/gex/watch"), method)
        self.assertTrue(forwarded("GET", "/api/m/flow/minutes"))
        self.assertFalse(forwarded("POST", "/api/m/flow/minutes"))
        self.assertFalse(forwarded("PUT", "/api/connections"))
        self.assertFalse(forwarded("GET", "/api/m/gex/snapshot"))

    def test_a_recorder_change_is_sent_with_its_body(self):
        session = FakeSession()
        mw = RemoteData(local_app, Remote("http://recorder-pc:8788", "tok", session=session))
        status, _, _ = call(mw, "/api/m/recorder/symbols", method="PUT", body=b'{"combos": []}',
                            headers=[(b"content-type", b"application/json")])
        self.assertEqual(status, 200)
        method, url, kw = session.calls[0]
        self.assertEqual((method, url, kw["data"]), ("PUT", "http://recorder-pc:8788/api/m/recorder/symbols",
                                                     b'{"combos": []}'))
        self.assertEqual(kw["headers"]["content-type"], "application/json")
        self.assertEqual(kw["cookies"], {"od_phone": "tok"})

    def test_other_paths_and_changes_stay_local(self):
        session = FakeSession()
        mw = RemoteData(local_app, Remote("http://recorder-pc:8788", "tok", session=session))
        self.assertEqual(call(mw, "/api/m/gex/snapshot")[2], b"local")
        self.assertEqual(call(mw, "/api/m/flow/minutes", method="POST")[2], b"local")
        self.assertEqual(session.calls, [])

    def test_the_other_copys_refusal_is_passed_on(self):
        session = FakeSession(FakeResponse(401, b'{"error": "not paired"}'))
        mw = RemoteData(local_app, Remote("http://recorder-pc:8788", "old", session=session))
        self.assertEqual(call(mw, "/api/m/flow/recorded")[0], 401)

    def test_unreachable(self):
        session = FakeSession(error=requests.ConnectionError("down"))
        mw = RemoteData(local_app, Remote("http://recorder-pc:8788", "tok", session=session))
        status, _, body = call(mw, "/api/m/flow/recorded")
        self.assertEqual(status, 502)
        self.assertIn(b"reach recorder-pc", body)


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "remote.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_switched_off_reads_stay_local_and_the_choice_is_kept(self):
        session = FakeSession()
        remote = Remote("http://recorder-pc:8788", "tok", self.path, session)
        remote.set_enabled(False)
        self.assertEqual(call(RemoteData(local_app, remote), "/api/m/flow/minutes")[2], b"local")
        self.assertEqual(session.calls, [])
        self.assertFalse(Remote("http://recorder-pc:8788", "tok", self.path).enabled)   # after a restart
        remote.set_enabled(True)
        self.assertEqual(call(RemoteData(local_app, remote), "/api/m/flow/minutes")[0], 200)

    def test_routes(self):
        session = FakeSession(FakeResponse(200, b'{"phone": true}'))
        app = FastAPI()
        app.include_router(make_router(Remote("http://192.168.1.20:8788", "tok", self.path, session)))
        c = TestClient(app)
        self.assertEqual(c.get("/api/remote").json(),
                         {"configured": True, "enabled": True, "host": "192.168.1.20", "from": "settings",
                          "status": "ok"})
        self.assertFalse(c.put("/api/remote", json={"enabled": False}).json()["enabled"])
        self.assertEqual(session.calls[0][1], "http://192.168.1.20:8788/api/viewer")

    def test_status_when_not_paired_or_down(self):
        self.assertEqual(Remote("http://m", "x", session=FakeSession(FakeResponse(401))).ping(), "not_paired")
        self.assertEqual(Remote("http://m", "x", session=FakeSession(error=requests.ConnectTimeout())).ping(),
                         "unreachable")

    def test_not_configured(self):
        app = FastAPI()
        app.include_router(make_router(Remote(path=self.path)))
        c = TestClient(app)
        self.assertEqual(c.get("/api/remote").json(), {"configured": False, "enabled": True, "host": "",
                                                       "from": ""})
        self.assertEqual(c.put("/api/remote", json={"enabled": False}).status_code, 400)


class PairingTest(unittest.TestCase):
    LINK = "http://192.168.1.20:8788/pair?code=abc123"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "remote.json"
        self.secrets = FakeSecrets()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_link(self):
        self.assertEqual(pairing_link(" " + self.LINK + " "), ("http://192.168.1.20:8788", "abc123"))
        for bad in ("", "192.168.1.20:8788", "http://192.168.1.20:8788/", "http://x/pair",
                    "ftp://x/pair?code=1", "http://me:pw@x/pair?code=1"):
            with self.assertRaises(ValueError, msg=bad):
                pairing_link(bad)

    def test_pairs_as_a_computer_and_is_kept(self):
        session = FakeSession(FakeResponse(200, b'{"token": "secret"}'))
        remote = Remote(path=self.path, session=session, secrets=self.secrets)
        changed = []
        remote.on_change(lambda: changed.append(1))
        remote.pair(self.LINK, name="office-pc")
        method, url, kw = session.calls[0]
        self.assertEqual((method, url), ("GET", "http://192.168.1.20:8788/pair"))
        self.assertEqual(kw["params"], {"code": "abc123", "kind": "computer", "name": "office-pc"})
        self.assertEqual((remote.url, remote.token, remote.source, remote.active),
                         ("http://192.168.1.20:8788", "secret", "app", True))
        self.assertEqual(changed, [1])
        # The token is in the credential store, not the file.
        self.assertNotIn("secret", self.path.read_text("utf-8"))
        again = Remote(path=self.path, secrets=self.secrets)
        self.assertEqual((again.url, again.token, again.source), ("http://192.168.1.20:8788", "secret", "app"))
        again.forget()
        self.assertEqual((again.configured, self.secrets.kept, self.path.exists()), (False, {}, False))

    def test_an_older_copy_pairs_as_a_phone(self):
        session = FakeSession(FakeResponse(303, b"", cookies={"od_phone": "cookie-token"}))
        remote = Remote(path=self.path, session=session, secrets=self.secrets)
        remote.pair(self.LINK)
        self.assertEqual(remote.token, "cookie-token")

    def test_refusals_say_why(self):
        for response, error, said in ((FakeResponse(403), None, "used or has run out"),
                                      (None, requests.ConnectionError(), "Can't reach 192.168.1.20"),
                                      (FakeResponse(500, b"oops"), None, "answered 500")):
            remote = Remote(path=self.path, session=FakeSession(response, error), secrets=self.secrets)
            with self.assertRaises(ValueError) as e:
                remote.pair(self.LINK)
            self.assertIn(said, str(e.exception))
            self.assertFalse(remote.configured)
        with self.assertRaises(ValueError):
            Remote("http://recorder-pc:8788", "tok", secrets=self.secrets).pair(self.LINK)   # settings.toml wins

    def test_settings_win_over_a_pairing(self):
        Remote(path=self.path, session=FakeSession(FakeResponse(200, b'{"token": "t"}')),
               secrets=self.secrets).pair(self.LINK)
        remote = Remote("http://recorder-pc:8788", "tok", self.path, secrets=self.secrets)
        self.assertEqual((remote.url, remote.token, remote.source), ("http://recorder-pc:8788", "tok", "settings"))

    def test_routes(self):
        session = FakeSession(FakeResponse(200, b'{"token": "t"}'))
        app = FastAPI()
        app.include_router(make_router(Remote(path=self.path, session=session, secrets=self.secrets)))
        c = TestClient(app)
        self.assertEqual(c.post("/api/remote/pair", json={"link": "nope"}).status_code, 400)
        got = c.post("/api/remote/pair", json={"link": self.LINK}).json()
        self.assertEqual((got["configured"], got["from"], got["host"]), (True, "app", "192.168.1.20"))
        self.assertFalse(c.delete("/api/remote").json()["configured"])

    def test_get_json(self):
        remote = Remote("http://recorder-pc:8788", "tok", session=FakeSession(FakeResponse(200, b'{"a": 1}')))
        self.assertEqual(remote.get_json("/api/m/ai/part", {"name": "flow"}), {"a": 1})
        for response, error in ((FakeResponse(401), None), (FakeResponse(500), None),
                                (None, requests.ConnectionError())):
            with self.assertRaises(RemoteError):
                Remote("http://recorder-pc:8788", "tok", session=FakeSession(response, error)).get_json("/x")


if __name__ == "__main__":
    unittest.main()
