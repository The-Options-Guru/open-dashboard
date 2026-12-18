"""Other websites can't use the app (server/guard.py): a request must name
this machine as its Host, and a change sent from a browser must come from the
app's own page. Programs that send no Origin, like the recorder, still can.

    python -m unittest discover -s tests -t .
"""

import asyncio
import unittest

from server.guard import LocalOnly, problem

APP = "127.0.0.1:8787"


def ok(method, host, origin=None, allowed=()):
    return problem(method, host, origin, set(allowed)) == ""


class ProblemTest(unittest.TestCase):
    def test_the_apps_own_page(self):
        for host in (APP, "localhost:8787", "[::1]:8787", "192.168.1.20:8787", "127.0.0.1"):
            self.assertTrue(ok("GET", host), host)
            self.assertTrue(ok("PUT", host, f"http://{host}"), host)

    def test_programs_without_an_origin(self):
        self.assertTrue(ok("POST", APP))   # the recorder's upload

    def test_another_website_cant_change_anything(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertFalse(ok(method, APP, "https://evil.example"), method)
        self.assertFalse(ok("POST", APP, "null"))                    # sandboxed frame, file://
        self.assertFalse(ok("POST", APP, "http://127.0.0.1:9999"))   # another local app
        self.assertFalse(ok("POST", APP, "http://localhost:8787"))   # same machine, other name

    def test_a_name_pointed_at_this_machine_is_refused(self):
        # DNS rebinding: evil.example now resolves to 127.0.0.1, so to the
        # browser the request is same-origin. Only the Host header gives it away.
        self.assertFalse(ok("GET", "evil.example:8787"))
        self.assertFalse(ok("PUT", "evil.example:8787", "http://evil.example:8787"))
        self.assertFalse(ok("GET", "localhost.evil.example:8787"))
        self.assertFalse(ok("GET", None))
        self.assertFalse(ok("GET", ""))

    def test_allowed_hosts_lets_a_name_in(self):
        self.assertTrue(ok("GET", "trading-pc:8787", allowed={"trading-pc"}))
        self.assertTrue(ok("GET", "Trading-PC.:8787", allowed={"trading-pc"}))
        self.assertTrue(ok("PUT", "trading-pc:8787", "http://trading-pc:8787", allowed={"trading-pc"}))
        self.assertFalse(ok("GET", "other-pc:8787", allowed={"trading-pc"}))

    def test_another_website_cant_read_or_trigger_anything(self):
        # A GET carries no Origin, but the browser says which site asked.
        # <img src="http://127.0.0.1:8787/api/m/gex/refresh?..."> on another site:
        for mode in ("no-cors", "cors", None):
            self.assertNotEqual(problem("GET", APP, None, set(), "/api/m/gex/refresh", "cross-site", mode), "")
        # A link to the app's own pages from another site still opens them...
        self.assertEqual(problem("GET", APP, None, set(), "/", "cross-site", "navigate"), "")
        # ...but not a route: a link straight to the refresh would call the provider.
        self.assertNotEqual(problem("GET", APP, None, set(), "/api/m/gex/refresh", "cross-site", "navigate"), "")
        # The one route a link may open: the Discord sign-in coming back from
        # the license service's site (0.9.4 to 0.9.18 refused it).
        self.assertEqual(problem("GET", APP, None, set(), "/api/license/callback", "cross-site", "navigate"), "")
        self.assertNotEqual(problem("GET", APP, None, set(), "/api/license/callback", "cross-site", "no-cors"), "")
        self.assertNotEqual(problem("POST", APP, "https://evil.example", set(), "/api/license/callback",
                                    "cross-site", "navigate"), "")
        # The app's own page, the address bar, and programs that send no such header.
        for site in ("same-origin", "same-site", "none", None):
            self.assertEqual(problem("GET", APP, None, set(), "/api/m/gex/refresh", site, "cors"), "", site)

    def test_a_backslash_in_the_path_is_refused(self):
        # /%5C%5Chost%5Cshare, decoded: Windows would open the share and send
        # the user's login to that host (server/guard.py).
        for path in ("\\\\attacker.example\\share\\x", "/\\\\?\\UNC\\attacker.example\\share", "/js\\app.js"):
            self.assertNotEqual(problem("GET", APP, None, set(), path), "", path)
        self.assertEqual(problem("GET", APP, None, set(), "/m/flow/byexp.js"), "")


class MiddlewareTest(unittest.TestCase):
    def call(self, method, headers, path="/api/x"):
        reached, sent = [], []

        async def inner(scope, receive, send):
            reached.append(scope["path"])

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": method, "path": path, "query_string": b"",
                 "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
        asyncio.run(LocalOnly(inner, ["trading-pc"])(scope, receive, send))
        status = next((m["status"] for m in sent if m["type"] == "http.response.start"), None)
        return bool(reached), status

    def test_passes_the_apps_page(self):
        self.assertEqual(self.call("PUT", {"host": APP, "origin": f"http://{APP}"}), (True, None))
        self.assertEqual(self.call("GET", {"host": "trading-pc:8787"}), (True, None))

    def test_stops_others_before_any_route(self):
        self.assertEqual(self.call("PUT", {"host": APP, "origin": "https://evil.example"}), (False, 403))
        self.assertEqual(self.call("GET", {"host": "evil.example"}), (False, 403))
        self.assertEqual(self.call("GET", {"host": APP}, "/\\\\attacker.example\\share\\x"), (False, 403))
        self.assertEqual(self.call("GET", {"host": APP, "sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"}),
                         (False, 403))


if __name__ == "__main__":
    unittest.main()
