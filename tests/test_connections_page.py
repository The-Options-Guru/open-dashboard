"""The Connections page's routes (server/connections_api.py) and the saved
list (connectors/saved.py): keys go into the credential store and never come
back out, a key left out is the one already saved, a list that can't be built
is never saved, and the saved list replaces settings.toml's. Uses a made-up
connector and a credential store in memory.

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from starlette.requests import Request

from connectors import Connections, Connector, ConnectorError, Field, register, saved
from connectors.base import BrowserLogin, Quotes, TradeStream
from server import connections_api

KEY = "sk-very-secret-1"


class FakeVendor(Connector, Quotes):
    name = "fake_vendor"
    title = "Fake vendor"
    website = "https://example.com"
    notes = ("Volume counts the regular session only.",)
    fields = (Field("token", "API token", secret=True), Field("base_url", "Address", default="https://x"))

    def __init__(self, settings):
        if not settings["token"]:
            raise ValueError("fake_vendor token is empty")
        self.settings = settings

    def quote(self, symbol):
        if self.settings["token"] == "bad":
            raise ConnectorError("refused (401)")
        return {"last": 1.0, "close": None, "prevclose": None}


class FakeStream(FakeVendor, TradeStream):
    name = "fake_stream"

    def open_stream(self, symbols):
        raise NotImplementedError


class FakeLogin(Connector, Quotes, BrowserLogin):
    """Logs in through the browser: the pasted address must carry code=good."""
    name = "fake_login"
    title = "Fake login"
    fields = (Field("app_key", "App key", secret=True), Field("login", "Login", secret=True, login=True))

    def __init__(self, settings):
        if not settings["app_key"]:
            raise ValueError("fake_login app key is empty")
        self.settings = settings

    def login_url(self, state):
        return f"https://vendor.example/login?state={state}"

    def finish_login(self, address, state):
        if "code=good" not in address:
            raise ValueError("no code in that address")
        if f"state={state}" not in address:
            raise ValueError("from an earlier login")
        return '{"issued": 100}'

    @classmethod
    def login_expires(cls, value):
        return 100 + 7 * 86400 if value else None

    def quote(self, symbol):
        if not self.settings["login"]:
            raise ConnectorError("not logged in")
        return {"last": 1.0, "close": None, "prevclose": None}


register(FakeVendor)
register(FakeStream)
register(FakeLogin)


def request(method, body):
    data = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}

    return Request({"type": "http", "method": method, "path": "/", "query_string": b"",
                    "headers": [(b"content-type", b"application/json")]}, receive)


def run(result):
    return asyncio.run(result) if asyncio.iscoroutine(result) else result


def payload(res):
    if hasattr(res, "body"):
        return res.status_code, json.loads(res.body)
    return 200, res


class PageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "config" / "connections.json"
        self.toml = {"connections": [{"connector": "fake_vendor", "token": KEY}]}
        patcher = mock.patch.object(connections_api, "read_settings", lambda: self.toml)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.secrets = saved.MemorySecrets()
        self.live = Connections({}, {})
        self.state = connections_api.ConnectionsState(self.live, self.path, self.secrets)
        routes = connections_api.make_router(self.state).routes
        self.route = {(r.path, m): r.endpoint for r in routes for m in r.methods}

    def call(self, method, path, body=None):
        fn = self.route[(path, method)]
        return payload(run(fn(request(method, body)) if body is not None else fn()))

    def setup_page(self):
        return self.call("GET", "/api/connections/setup")[1]

    def put(self, connections, capabilities=None):
        return self.call("PUT", "/api/connections",
                         {"connections": connections, "capabilities": capabilities or {}})

    # -- keys never come back out ------------------------------------------

    def test_setup_says_a_key_is_set_but_never_what_it_is(self):
        page = self.setup_page()
        self.assertNotIn(KEY, json.dumps(page))
        c = page["connections"][0]
        self.assertEqual((c["id"], c["keys"], c["values"]), ("fake_vendor", {"token": "saved"},
                                                             {"base_url": "https://x"}))
        self.assertFalse(page["saved"])
        offered = {v["name"]: v for v in page["connectors"]}["fake_vendor"]
        self.assertEqual([f["key"] for f in offered["fields"] if f["secret"]], ["token"])
        self.assertEqual(offered["website"], "https://example.com")
        self.assertEqual(offered["notes"], ["Volume counts the regular session only."])

    def test_saving_puts_keys_in_the_store_not_the_file(self):
        status, page = self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "new-key"}}])
        self.assertEqual(status, 200)
        self.assertNotIn("new-key", self.path.read_text(encoding="utf-8"))
        self.assertNotIn("new-key", json.dumps(page))
        self.assertEqual(self.secrets.values, {("mine", "token"): "new-key"})
        self.assertTrue(page["saved"])

    # -- saving --------------------------------------------------------------

    def test_saving_switches_the_app_over_at_once(self):
        self.put([{"id": "mine", "connector": "fake_stream", "values": {"token": "k"}}])
        self.assertEqual(self.live.serving("trade_stream"), "mine")
        self.assertEqual(self.live.get("quotes").settings["token"], "k")

    def test_a_key_left_out_is_the_one_saved_and_the_first_save_copies_settings_toml(self):
        # settings.toml's key moves into the store without the page ever seeing it.
        self.put([{"id": "fake_vendor", "connector": "fake_vendor", "values": {"base_url": "https://x"}}])
        self.assertEqual(self.secrets.values, {("fake_vendor", "token"): KEY})
        self.assertEqual(self.live.get("quotes").settings, {"token": KEY, "base_url": "https://x"})
        # And again, now from the store.
        self.put([{"id": "fake_vendor", "connector": "fake_vendor", "values": {}}])
        self.assertEqual(self.live.get("quotes").settings["token"], KEY)

    def test_a_key_box_of_spaces_keeps_the_saved_key(self):
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "k"}}])
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "  "}}])
        self.assertEqual(self.secrets.values, {("mine", "token"): "k"})
        self.assertEqual(self.live.get("quotes").settings["token"], "k")

    def test_a_pasted_key_is_trimmed(self):
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": " new-key\n"}}])
        self.assertEqual(self.secrets.values, {("mine", "token"): "new-key"})

    def test_a_list_that_cant_be_built_is_not_saved(self):
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "k"}}])
        before = self.path.read_text(encoding="utf-8")
        status, res = self.put([{"id": "b", "connector": "fake_vendor", "values": {}}])  # no key
        self.assertEqual(status, 400)
        self.assertIn("token is empty", res["error"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.live.serving("quotes"), "a")

    def test_a_store_that_wont_save_says_so(self):
        # Cancel on the Mac's Keychain prompt: a message, not a server error.
        from unittest import mock
        with mock.patch.object(self.secrets, "set", side_effect=RuntimeError("cancelled")), \
                self.assertLogs("open-dashboard", "WARNING"):
            status, res = self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "k"}}])
        self.assertEqual(status, 400)
        self.assertIn("couldn't be saved", res["error"])

    def test_removing_a_connection_removes_its_keys(self):
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}},
                  {"id": "b", "connector": "fake_vendor", "values": {"token": "kb"}}])
        self.put([{"id": "b", "connector": "fake_vendor", "values": {}}])
        self.assertEqual(self.secrets.values, {("b", "token"): "kb"})

    def test_forget_removes_the_list_and_every_key(self):
        # Uninstalling with the user's data (packaging/launch.py forget).
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}},
                  {"id": "b", "connector": "fake_stream", "values": {"token": "kb"}}])
        self.secrets.set("other-app", "token", "theirs")
        self.assertEqual(saved.forget(self.path, self.secrets), 2)
        self.assertEqual(self.secrets.values, {("other-app", "token"): "theirs"})
        self.assertFalse(self.path.exists())
        self.assertEqual(saved.forget(self.path, self.secrets), 0)   # nothing saved: nothing to do

    def test_forget_goes_on_past_a_refused_key(self):
        # Deny on a Mac's Keychain prompt while removing: the rest still go.
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}},
                  {"id": "b", "connector": "fake_vendor", "values": {"token": "kb"}}])
        delete = self.secrets.delete

        def refuse_a(cid, key):
            if cid == "a":
                raise RuntimeError("denied")
            delete(cid, key)
        with mock.patch.object(self.secrets, "delete", refuse_a), self.assertLogs("open-dashboard", "WARNING"):
            self.assertEqual(saved.forget(self.path, self.secrets), 2)
        self.assertEqual(self.secrets.values, {("a", "token"): "ka"})
        self.assertFalse(self.path.exists())

    def test_a_key_isnt_carried_to_another_vendor(self):
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}}])
        status, res = self.put([{"id": "a", "connector": "fake_stream", "values": {}}])
        self.assertEqual(status, 400)

    def test_a_saved_key_never_follows_a_changed_address(self):
        # Anything able to reach the app could otherwise point a connection at
        # its own server and collect the key on the next call.
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}}])
        moved = {"id": "a", "connector": "fake_vendor", "values": {"base_url": "https://evil.example"}}
        status, res = self.put([moved])
        self.assertEqual(status, 400)
        self.assertIn("enter API token again", res["error"])
        self.assertEqual(self.live.get("quotes").settings["base_url"], "https://x")
        _, tested = self.call("POST", "/api/connections/test", moved)
        self.assertFalse(tested["ok"])
        # With the key typed again, the new address is fine.
        status, _ = self.put([{**moved, "values": {**moved["values"], "token": "ka"}}])
        self.assertEqual(status, 200)

    def test_keys_only_go_over_https(self):
        for address in ("http://example.com", "ftp://example.com", "example.com", "https://"):
            status, res = self.put([{"id": "a", "connector": "fake_vendor",
                                     "values": {"token": "k", "base_url": address}}])
            self.assertEqual(status, 400, address)
            self.assertIn("https://", res["error"])
        for address in ("https://api.example.com/v1", "http://127.0.0.1:9000", "http://localhost"):
            status, _ = self.put([{"id": "a", "connector": "fake_vendor",
                                   "values": {"token": "k", "base_url": address}}])
            self.assertEqual(status, 200, address)

    def test_routing_is_saved(self):
        self.put([{"id": "a", "connector": "fake_vendor", "values": {"token": "ka"}},
                  {"id": "b", "connector": "fake_stream", "values": {"token": "kb"}}], {"quotes": "b"})
        self.assertEqual(self.live.serving("quotes"), "b")
        self.assertEqual(self.setup_page()["capabilities"], {"quotes": "b"})
        status, res = self.put([{"id": "a", "connector": "fake_vendor", "values": {}}], {"quotes": "nobody"})
        self.assertEqual(status, 400)

    def test_bad_lists_are_refused(self):
        for conns, says in (([{"id": "Bad Name", "connector": "fake_vendor"}], "can't be a name"),
                            ([{"id": "a", "connector": "nope"}], "unknown connector"),
                            ([{"id": "a", "connector": "fake_vendor", "values": {"token": "k"}}] * 2, "two")):
            status, res = self.put(conns)
            self.assertEqual(status, 400, conns)
            self.assertIn(says, res["error"])
        self.assertFalse(self.path.exists())

    # -- testing a connection ------------------------------------------------

    def test_test_reports_what_the_vendor_said(self):
        _, ok = self.call("POST", "/api/connections/test",
                          {"id": "x", "connector": "fake_vendor", "values": {"token": "k"}})
        self.assertEqual(ok, {"ok": True, "detail": "SPY last 1.0"})
        _, bad = self.call("POST", "/api/connections/test",
                           {"id": "x", "connector": "fake_vendor", "values": {"token": "bad"}})
        self.assertEqual(bad, {"ok": False, "error": "refused (401)"})
        _, empty = self.call("POST", "/api/connections/test",
                             {"id": "x", "connector": "fake_vendor", "values": {}})
        self.assertFalse(empty["ok"])

    def test_a_windows_only_connection_is_kept_on_a_mac_but_not_offered(self):
        from unittest import mock
        with mock.patch("sys.platform", "darwin"):
            status, _ = self.put([{"id": "tos_rtd", "connector": "tos_rtd", "values": {}}])
            self.assertEqual(status, 200)
            page = self.setup_page()
            tos = next(c for c in page["connectors"] if c["name"] == "tos_rtd")
            self.assertEqual((tos["here"], tos["platforms"]), (False, "Windows only"))
            self.assertEqual([c["id"] for c in page["connections"]], ["tos_rtd"])
            self.assertFalse(page["connections"][0]["live"])
            _, tested = self.call("POST", "/api/connections/test",
                                  {"id": "tos_rtd", "connector": "tos_rtd", "values": {}})
            self.assertEqual(tested, {"ok": False, "error": "TOS RTD: Windows only"})

    def test_test_uses_the_saved_key_when_left_out(self):
        _, res = self.call("POST", "/api/connections/test",
                           {"id": "fake_vendor", "connector": "fake_vendor", "values": {}})
        self.assertTrue(res["ok"])

    # -- the saved list wins ------------------------------------------------------

    def test_saved_list_replaces_settings_toml(self):
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "k"}}])
        eff = saved.effective(self.toml, self.path, self.secrets)
        # Only what was given: a default left alone stays the connector's.
        self.assertEqual(eff["connections"], [{"token": "k", "connector": "fake_vendor", "id": "mine"}])
        no_keys = saved.effective(self.toml, self.path, None)
        self.assertNotIn("token", no_keys["connections"][0])
        self.live.replace(Connections({}, {}))
        self.call("POST", "/api/connections/reload")
        self.assertEqual(self.live.serving("quotes"), "mine")

    def test_without_a_saved_list_settings_toml_is_used(self):
        self.assertIs(saved.effective(self.toml, self.path, self.secrets), self.toml)

    # -- a field made secret after it was saved ---------------------------------

    def write_old_file(self):
        """Saved when fake_vendor's token was an ordinary field."""
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"connections": [
            {"id": "mine", "connector": "fake_vendor", "values": {"token": "old", "base_url": "https://x"}}],
            "capabilities": {}}), encoding="utf-8")

    def test_a_key_still_in_the_file_works_until_moved(self):
        self.write_old_file()
        eff = saved.effective(self.toml, self.path, self.secrets)
        self.assertEqual(eff["connections"][0]["token"], "old")
        self.assertNotIn("token", saved.effective(self.toml, self.path, None)["connections"][0])

    def test_move_keys_takes_it_out_of_the_file(self):
        self.write_old_file()
        self.assertEqual(saved.move_keys(self.path, self.secrets), 1)
        self.assertNotIn("old", self.path.read_text(encoding="utf-8"))
        self.assertEqual(self.secrets.values, {("mine", "token"): "old"})
        self.assertEqual(saved.effective(self.toml, self.path, self.secrets)["connections"][0]["token"], "old")
        self.assertEqual(saved.move_keys(self.path, self.secrets), 0)

    def test_move_keys_keeps_a_key_already_in_the_store(self):
        self.write_old_file()
        self.secrets.set("mine", "token", "newer")
        saved.move_keys(self.path, self.secrets)
        self.assertEqual(self.secrets.values, {("mine", "token"): "newer"})
        self.assertNotIn("old", self.path.read_text(encoding="utf-8"))



class LoginTest(unittest.TestCase):
    setUp, call, setup_page, put = PageTest.setUp, PageTest.call, PageTest.setup_page, PageTest.put

    def start(self, cid):
        return payload(self.route[("/api/connections/{cid}/login", "POST")](cid))

    def finish(self, cid, address):
        fn = self.route[("/api/connections/{cid}/login/finish", "POST")]
        return payload(run(fn(cid, request("POST", {"address": address}))))

    def logged_in(self, cid="lg"):
        self.put([{"id": cid, "connector": "fake_login", "values": {"app_key": "ak"}}])
        state = self.start(cid)[1]["url"].split("state=")[1]
        return self.finish(cid, f"https://127.0.0.1/?code=good&state={state}")

    def test_the_page_never_gets_a_box_for_the_login(self):
        offered = {v["name"]: v for v in self.setup_page()["connectors"]}["fake_login"]
        self.assertTrue(offered["login"])
        self.assertEqual([f["key"] for f in offered["fields"]], ["app_key"])

    def test_a_connection_can_be_saved_before_logging_in(self):
        status, page = self.put([{"id": "lg", "connector": "fake_login", "values": {"app_key": "ak"}}])
        self.assertEqual(status, 200)
        c = page["connections"][0]
        self.assertEqual((c["keys"], c["login"]), ({"app_key": "saved"}, {"expires": None}))

    def test_logging_in_keeps_the_login_and_uses_it_at_once(self):
        status, page = self.logged_in()
        self.assertEqual(status, 200)
        self.assertEqual(self.secrets.values[("lg", "login")], '{"issued": 100}')
        self.assertEqual(page["connections"][0]["login"], {"expires": 100 + 7 * 86400})
        self.assertNotIn("issued", json.dumps(page))
        self.assertEqual(self.live.get("quotes").quote("SPY")["last"], 1.0)

    def test_saving_again_keeps_the_login(self):
        self.logged_in()
        self.put([{"id": "lg", "connector": "fake_login", "values": {}}])
        self.assertEqual(self.secrets.values[("lg", "login")], '{"issued": 100}')

    def test_the_page_cant_send_a_login(self):
        self.put([{"id": "lg", "connector": "fake_login",
                   "values": {"app_key": "ak", "login": "planted"}}])
        self.assertNotIn(("lg", "login"), self.secrets.values)

    def test_removing_the_connection_removes_its_login(self):
        self.logged_in()
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "k"}}])
        self.assertNotIn(("lg", "login"), self.secrets.values)

    def test_a_wrong_address_or_an_old_one_is_refused(self):
        self.put([{"id": "lg", "connector": "fake_login", "values": {"app_key": "ak"}}])
        self.start("lg")
        status, res = self.finish("lg", "https://127.0.0.1/")
        self.assertEqual((status, res["error"]), (400, "no code in that address"))
        status, res = self.finish("lg", "https://127.0.0.1/?code=good&state=old")
        self.assertEqual(status, 400)
        self.assertNotIn(("lg", "login"), self.secrets.values)

    def test_logging_in_needs_a_saved_connection_that_logs_in(self):
        self.assertEqual(self.start("nothing")[0], 400)
        self.put([{"id": "mine", "connector": "fake_vendor", "values": {"token": "k"}}])
        self.assertEqual(self.start("mine")[0], 400)

    def test_settings_toml_connections_find_their_login_too(self):
        self.toml = {"connections": [{"connector": "fake_login", "id": "lg", "app_key": "ak"}]}
        state = self.start("lg")[1]["url"].split("state=")[1]
        self.finish("lg", f"https://127.0.0.1/?code=good&state={state}")
        self.assertFalse(self.path.exists())    # logging in doesn't save the page's list
        self.assertEqual(self.live.get("quotes").settings["login"], '{"issued": 100}')


if __name__ == "__main__":
    unittest.main()


class KeyStoreTest(unittest.TestCase):
    def test_a_refused_key_reads_as_missing(self):
        # Deny on a Mac's Keychain prompt: the app opens without that key
        # rather than stopping.
        from keyring.errors import KeyringLocked

        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch("keyring.get_password", side_effect=KeyringLocked("denied")), \
                self.assertLogs("open-dashboard", "WARNING") as logs:
            self.assertIsNone(saved.Secrets("test").get("tastytrade", "token"))
        self.assertIn("test/tastytrade/token", logs.output[0])
