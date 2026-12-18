"""Polymarket (connectors/polymarket.py) against a fake Gamma and CLOB API
with made-up events, the Odds tab's routes (modules/odds/api.py) and the
AI tab's odds context (core/ai/odds.py context_from_odds).

    python -m unittest discover -s tests -t .
"""

import json
import time
import unittest
from pathlib import Path

import requests
from starlette.requests import Request

from connectors import Connections
from connectors.base import ConnectorError
from connectors.polymarket import CLOB_URL, EVENT_URL, GAMMA_URL, PolymarketConnector
from core import ai
from server.modules import ModuleContext, _load_router, discover

ROOT = Path(__file__).resolve().parent.parent
NOW = int(time.time())


def market(group, yes, day=None, week=None, token="11", **kw):
    return {"question": f"Will made-up {group} happen?", "groupItemTitle": group,
            "outcomes": '["Yes", "No"]', "outcomePrices": json.dumps([str(yes), str(round(1 - yes, 4))]),
            "clobTokenIds": json.dumps([token, token + "0"]), "oneDayPriceChange": day,
            "oneWeekPriceChange": week, "active": True, "closed": False, **kw}


def event(i, markets, volume24=1000.0, **kw):
    return {"id": str(i), "slug": f"made-up-event-{i}", "title": f"Made-up event {i}?",
            "endDate": "2026-12-10T04:59:00Z", "volume24hr": volume24, "volume": volume24 * 10,
            "closed": False, "markets": markets, **kw}


EVENTS = {
    "fed-rates": [
        event(1, [market("Cut", 0.2, -0.01, 0.05, "21"), market("Hold", 0.75, 0.01, -0.06, "22"),
                  market("Gone", 0.05, closed=True)], volume24=5000),
        event(2, [market("x", 0.4, 0.02, None, "31")], volume24=9000),            # one market: "Yes"
        event(3, [{"outcomes": '["Made-up A", "Made-up B"]', "outcomePrices": '["0.6", "0.4"]',
                   "clobTokenIds": '["41", "42"]', "oneDayPriceChange": 0.1, "active": True}]),
        event(4, [market("Odd", 1.7)]),                                          # no usable price: dropped
        event(5, [market("y", 0.5)], slug="javascript:alert(1)"),                # not a slug: dropped
        event(6, [market("z", 0.5)], closed=True),                               # closed: dropped
        "not an event",
    ],
    "macro-indicators": [event(1, [market("Cut", 0.2)], volume24=5000), event(7, [market("CPI", 0.3, token="71")])],
}
HISTORY = {"21": [{"t": NOW - 60, "p": 0.25}, {"t": NOW - 120, "p": 0.2}, {"t": "x", "p": 0.1}, {"t": NOW, "p": 7}]}


class Response:
    def __init__(self, status, body, headers=None):
        self.status_code, self.headers = status, headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakePolymarket:
    """Stands in for requests.Session."""

    def __init__(self, fail=None):
        self.fail, self.headers, self.asked = fail, {}, []

    def get(self, url, params=None, timeout=None):
        self.asked.append((url, dict(params)))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail in ("429", "500"):
            return Response(int(self.fail), {"error": "made-up refusal"}, {"Retry-After": "30"})
        if self.fail == "html":
            return Response(200, "<html>maintenance</html>")
        if url == GAMMA_URL + "/events":
            return Response(200, EVENTS.get(params["tag_slug"], []))
        assert url == CLOB_URL + "/prices-history", url
        if params["market"] not in HISTORY:
            return Response(400, {"error": "made-up: no such market"})
        return Response(200, {"history": HISTORY[params["market"]]})


def connector(fail=None):
    c = PolymarketConnector({})
    c._http = FakePolymarket(fail)
    return c


class TestPolymarket(unittest.TestCase):
    def test_needs_nothing_and_offers_odds_only(self):
        self.assertEqual(PolymarketConnector.fields, ())
        self.assertEqual(PolymarketConnector.capabilities(), ["event_odds"])
        self.assertTrue(set(PolymarketConnector.context_categories) <= dict(PolymarketConnector.categories).keys())

    def test_events(self):
        c = connector()
        items = c.events("fed-rates")
        self.assertEqual([e["id"] for e in items], ["2", "1", "3"], "busiest first; bad ones dropped")
        url, asked = c._http.asked[0]
        self.assertEqual((asked["tag_slug"], asked["closed"], asked["order"]), ("fed-rates", "false", "volume24hr"))
        ladder = items[1]
        self.assertEqual(ladder["url"], EVENT_URL + "made-up-event-1")
        self.assertEqual(ladder["ends"], 1796878740)
        self.assertEqual(ladder["outcomes"], [
            {"id": "21", "label": "Cut", "chance": 0.2, "day_change": -0.01, "week_change": 0.05},
            {"id": "22", "label": "Hold", "chance": 0.75, "day_change": 0.01, "week_change": -0.06}],
            "the market's order; a closed market left out")
        self.assertEqual(items[0]["outcomes"][0]["label"], "Yes", "one Yes/No market reads as Yes")
        self.assertEqual(items[2]["outcomes"], [
            {"id": "41", "label": "Made-up A", "chance": 0.6, "day_change": 0.1, "week_change": None},
            {"id": "42", "label": "Made-up B", "chance": 0.4, "day_change": -0.1, "week_change": None}],
            "named outcomes each get a row, the second's move the first's mirror")

    def test_unknown_category_gives_the_first(self):
        c = connector()
        c.events("sports")
        self.assertEqual(c._http.asked[0][1]["tag_slug"], "fed-rates")

    def test_history(self):
        c = connector()
        self.assertEqual(c.odds_history("21", 7), [{"t": NOW - 120, "chance": 0.2}, {"t": NOW - 60, "chance": 0.25}])
        self.assertEqual(c._http.asked[0][1], {"market": "21", "interval": "1w", "fidelity": 60})
        self.assertEqual(c.odds_history("99", 1), [], "an outcome without history")
        self.assertEqual(c.odds_history("../x", 7), [])
        self.assertEqual(len(c._http.asked), 2, "a bad id asks nothing")

    def test_check(self):
        self.assertEqual(connector().check(), "3 open Fed and rates events, busiest: Made-up event 2?")

    def test_refusals(self):
        for fail, expect in (("500", "answered 500"), ("html", "not JSON"), ("network", "unreachable")):
            with self.assertRaisesRegex(ConnectorError, expect):
                connector(fail).events("fed-rates")

    def test_rate_limit_pauses_asking(self):
        c = connector("429")
        with self.assertRaisesRegex(ConnectorError, r"pausing for (29|30)s"):
            c.events("fed-rates")
        c._http.fail = None
        with self.assertRaisesRegex(ConnectorError, "skipped: over its rate limit"):
            c.odds_history("21", 7)
        self.assertEqual(len(c._http.asked), 1, "nothing asked while paused")


def get(query):
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": query.encode()})


def odds_routes(conn):
    conns = Connections({"pm": conn}, {"event_odds": "pm"})
    m = next(m for m in discover(ROOT / "modules") if m.name == "odds")
    router = _load_router(m, ModuleContext(conns, None, {}, {}))
    return {r.path: r.endpoint for r in router.routes}


class TestOddsRoutes(unittest.TestCase):
    def test_manifest(self):
        m = next(m for m in discover(ROOT / "modules") if m.name == "odds")
        self.assertEqual((m.tier, m.requires), ("premium", ["event_odds"]))

    def test_events_kept_a_while(self):
        c = connector()
        r = odds_routes(c)
        body = r["/events"](get("category=macro-indicators"))
        self.assertEqual((body["category"], body["source"]), ("macro-indicators", "pm"))
        self.assertEqual(body["categories"][0], {"id": "fed-rates", "label": "Fed and rates"})
        self.assertEqual([e["id"] for e in body["items"]], ["1", "7"])
        r["/events"](get("category=macro-indicators"))
        self.assertEqual(len(c._http.asked), 1, "asked again within two minutes: kept")
        self.assertEqual(r["/events"](get("category=nope"))["category"], "fed-rates")

    def test_events_failing(self):
        res = odds_routes(connector("500"))["/events"](get(""))
        self.assertEqual(res.status_code, 502)

    def test_history(self):
        r = odds_routes(connector())
        body = r["/history"](get("id=21&days=30"))
        self.assertEqual((body["days"], len(body["points"])), (30, 2))
        self.assertEqual(r["/history"](get("id=21&days=5"))["days"], 7)
        self.assertEqual(r["/history"](get("id=abc")).status_code, 400)


class TestOddsContext(unittest.TestCase):
    def test_context(self):
        events = connector().events("fed-rates")
        text = ai.context_from_odds([("Fed and rates", events)])
        self.assertIn("not a forecast by the app", text)
        self.assertIn(chr(10) + "Fed and rates:" + chr(10), text)
        self.assertIn("- Made-up event 1? (ends 2026-12-09; $5.0K traded in 24h): Cut 20% (day -1, week +5); "
                      "Hold 75% (day +1, week -6).", text)
        self.assertLess(text.index("Made-up event 2"), text.index("Made-up event 1"))

    def test_each_group_gets_its_own_share(self):
        def ev(name, volume):
            return {"title": name, "ends": None, "volume_24h": volume,
                    "outcomes": [{"id": name, "label": "Yes", "chance": 0.5, "day_change": None, "week_change": None}]}
        crypto = [ev(f"Coin {i}", 1e9) for i in range(5)]
        fed = [ev("Fed cut", 10)]
        text = ai.context_from_odds([("Fed and rates", fed), ("Treasury yields", []), ("Crypto", crypto)])
        self.assertIn("Fed cut", text, "a quiet group isn't crowded out by a busy one")
        self.assertNotIn("Treasury yields:", text, "an empty group has no heading")
        self.assertIn("Coin 2", text)
        self.assertNotIn("Coin 3", text, "three a group by default")
        self.assertIn("Coin 4", ai.context_from_odds([("Crypto", crypto)], detail=ai.FULL))

    def test_outcomes_cut_to_the_likeliest(self):
        many = [{"id": str(i), "label": f"Step {i}", "chance": i / 100, "day_change": None, "week_change": None}
                for i in range(12)]
        ladder = [("Group", [{"title": "Ladder", "ends": None, "volume_24h": 0, "outcomes": many}])]
        text = ai.context_from_odds(ladder)
        self.assertIn("Step 4 4%; Step 5 5%", text, "the likeliest 8, in the market's order")
        self.assertNotIn("Step 3 ", text)
        self.assertIn("4 unlikelier outcomes left out", text)
        self.assertIn("Step 0", ai.context_from_odds(ladder, detail=ai.FULL))

    def test_none(self):
        self.assertEqual(ai.context_from_odds(None, "no connection."), "Event odds: no connection.")
        self.assertIn("No open events", ai.context_from_odds([]))
        self.assertIn("No open events", ai.context_from_odds([("Fed and rates", [])]))
        from tests.test_ai import DEFAULT_PARTS, PARTS
        self.assertIn("odds", PARTS)
        self.assertNotIn("odds", DEFAULT_PARTS, "about the wider market, not the symbol: asked for")

    def test_the_ai_reads_every_group(self):
        self.assertEqual(PolymarketConnector.context_categories,
                         tuple(c for c, _ in PolymarketConnector.categories))


if __name__ == "__main__":
    unittest.main()
