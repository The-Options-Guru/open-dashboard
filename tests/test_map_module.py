"""The Map tab (modules/map/): its company list and its route against a
fake connection with made-up prices.

    python -m unittest discover -s tests -t .
"""

import json
import re
import unittest
from pathlib import Path

from connectors import ConnectorError, Connections, NotConnected
from server.modules import ModuleContext, _load_router, discover

ROOT = Path(__file__).resolve().parent.parent


class FakeBoard:
    name = title = "fake"
    board_refresh_s = 60
    board_delayed = True

    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    def capabilities(self):
        return ["quote_board"]

    def quote_board(self, symbols):
        self.calls += 1
        if self.fail:
            raise ConnectorError("timed out")
        # Every company up 2%, but one with nothing to show.
        return {s: {"last": 102.0, "prevclose": 100.0} for s in symbols[1:]}


def module():
    return next(m for m in discover(ROOT / "modules") if m.name == "map")


def board_route(conns):
    router = _load_router(module(), ModuleContext(conns, None, {}))
    return next(r.endpoint for r in router.routes if r.path == "/board")


def body(res):
    return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)


class MapList(unittest.TestCase):
    def setUp(self):
        self.body = json.loads((ROOT / "modules" / "map" / "companies.json").read_text(encoding="utf-8"))

    def test_the_list(self):
        companies = self.body["companies"]
        self.assertRegex(self.body["as_of"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(490 <= len(companies) <= 520, len(companies))
        symbols = [c[0] for c in companies]
        self.assertEqual(len(symbols), len(set(symbols)), "a company twice")
        self.assertEqual(len({c[2] for c in companies}), 11, "the sectors")
        for symbol, name, sector, size in companies:
            self.assertTrue(re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", symbol), symbol)
            self.assertTrue(name and sector, symbol)
            self.assertTrue(isinstance(size, float) and size > 0, symbol)


class MapRoute(unittest.TestCase):
    def test_module_toml(self):
        m = module()
        self.assertEqual((m.title, m.tier, m.requires), ("Map", "premium", ["quote_board"]))

    def test_board(self):
        fake = FakeBoard()
        route = board_route(Connections({"fake": fake}, {"quote_board": "fake"}))
        status, b = body(route())
        self.assertEqual(status, 200)
        self.assertEqual((b["source"], b["refresh_s"], b["delayed"], b["unpriced"]), ("fake", 60, True, 1))
        first, second = b["companies"][0], b["companies"][1]
        self.assertEqual(set(first), {"symbol", "name", "sector", "size", "last", "change"})
        self.assertEqual((first["last"], first["change"]), (None, None))
        self.assertEqual((second["last"], second["change"]), (102.0, 2.0))

    def test_a_reply_is_kept_and_a_new_connection_asked(self):
        fake = FakeBoard()
        conns = Connections({"fake": fake}, {"quote_board": "fake"})
        route = board_route(conns)
        route(), route()
        self.assertEqual(fake.calls, 1)
        other = FakeBoard()
        conns.replace(Connections({"fake": other}, {"quote_board": "fake"}))
        route()
        self.assertEqual(other.calls, 1)

    def test_a_failure_is_not_kept(self):
        fake = FakeBoard(fail=True)
        route = board_route(Connections({"fake": fake}, {"quote_board": "fake"}))
        status, b = body(route())
        self.assertEqual(status, 502)
        self.assertNotIn("timed out", b["error"])
        fake.fail = False
        self.assertEqual(body(route())[0], 200)

    def test_nothing_connected(self):
        with self.assertRaises(NotConnected):
            board_route(Connections({}, {}))()


if __name__ == "__main__":
    unittest.main()
