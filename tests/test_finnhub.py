"""Finnhub (connectors/finnhub.py) against a fake Finnhub with made-up
headlines, earnings and company profiles, plus its quirks: index and
class-share symbols, the earnings calendar's 1,500-row cap, its refusals,
the News tab's routes (modules/news/) and the background reading of company
profiles (server/company_profiles.py).

    python -m unittest discover -s tests -t .
"""

import json
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from starlette.requests import Request

from connectors import Connections, NotConnected
from connectors.base import ConnectorError
from connectors.finnhub import BASE_URL, CALENDAR_CAP, FinnhubConnector, _ticker
from server.company_profiles import REFRESH_DAYS, ProfileLoader
from server.modules import ModuleContext, _load_router, discover
from server.store import Store
from tests.contract import ConnectorContract

ROOT = Path(__file__).resolve().parent.parent
TODAY = date.today()
NOW = int(time.time())


def ahead(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def headline(i, related="", **kw):
    return {"category": "company", "datetime": NOW - i * 3600, "headline": f"Made-up headline {i}",
            "id": 1000 + i, "image": "https://img.example/x.png", "related": related, "source": "Example Wire",
            "summary": f"Made-up summary {i}.", "url": f"https://news.example/{i}", **kw}


COMPANY = {
    "ACME": [headline(2, "ACME"), headline(1, "ACME,WIDG"), headline(5, "ACME"),
             headline(1, "ACME,WIDG"),                                  # the same story twice
             headline(3, "ACME", url="javascript:alert(1)"),            # not a web link: dropped
             headline(4, "ACME", headline="")],                         # no headline: dropped
    "^GSPC": [headline(1, "^GSPC")],
    "BRK.B": [headline(1, "BRK.B")],
}
MARKET = {"general": [headline(1), headline(2)], "merger": [headline(3, "WIDG")]}
CALENDAR = [
    {"symbol": "WIDG", "date": ahead(2), "hour": "amc", "quarter": 3, "year": 2030, "epsEstimate": 1.5,
     "epsActual": None, "revenueEstimate": 2e9, "revenueActual": None},
    {"symbol": "ACME", "date": ahead(1), "hour": "amc", "quarter": 3, "year": 2030, "epsEstimate": 0.5,
     "epsActual": None, "revenueEstimate": 1e8, "revenueActual": None},
    {"symbol": "BETA", "date": ahead(1), "hour": "bmo", "quarter": 3, "year": 2030, "epsEstimate": None,
     "epsActual": None, "revenueEstimate": None, "revenueActual": None},
    {"symbol": "ACME", "date": ahead(40), "hour": "", "quarter": 4, "year": 2030, "epsEstimate": 0.6,
     "epsActual": None, "revenueEstimate": None, "revenueActual": None},
    {"symbol": "", "date": ahead(1)},                                   # no symbol: dropped
]
PROFILES = {
    "ACME": {"country": "US", "currency": "USD", "exchange": "MADE-UP EXCHANGE", "finnhubIndustry": "Widgets",
             "marketCapitalization": 1234.5, "name": "Acme Widgets Inc", "shareOutstanding": 10.0, "ticker": "ACME"},
    "WIDG": {"currency": "CAD", "finnhubIndustry": "N/A", "marketCapitalization": 50, "name": "Widg Fund"},
}
HISTORY = {"ACME": [
    {"symbol": "ACME", "estimate": 0.4, "actual": 0.45, "period": "2030-03-31", "surprise": 0.05,
     "surprisePercent": 12.5, "year": 2030, "quarter": 1},
    {"symbol": "ACME", "estimate": 0.42, "actual": 0.4, "period": "2030-06-30", "surprise": -0.02,
     "surprisePercent": -4.76, "year": 2030, "quarter": 2},
]}


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self.content = json.dumps(body).encode()

    def json(self):
        return json.loads(self.content)


class FakeFinnhub:
    """Stands in for requests.Session."""

    def __init__(self, fail=None, calendar=None):
        self.fail, self.headers, self.gets = fail, {}, []
        self.calendar = CALENDAR if calendar is None else calendar

    def get(self, url, params=None, timeout=None):
        self.gets.append((url, dict(params or {})))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail in (401, 403, 429):
            return Response(self.fail, {"error": "fake refusal"})
        path, q = url[len(BASE_URL):], params or {}
        if path == "/company-news":
            return Response(200, COMPANY.get(q["symbol"], []))
        if path == "/news":
            return Response(200, MARKET.get(q["category"], MARKET["general"]))
        if path == "/calendar/earnings":
            rows = [r for r in self.calendar if q["from"] <= r["date"] <= q["to"]
                    and ("symbol" not in q or r.get("symbol") == q["symbol"])]
            return Response(200, {"earningsCalendar": rows[:CALENDAR_CAP]})
        if path == "/stock/earnings":
            return Response(200, HISTORY.get(q["symbol"], []))
        if path == "/stock/profile2":
            return Response(200, PROFILES.get(q["symbol"], {}))
        return Response(404, {"error": "no such endpoint"})


def connector(fail=None, calendar=None):
    c = FinnhubConnector({"api_key": "made-up"})
    c._http = FakeFinnhub(fail, calendar)
    return c


class TestFinnhubContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector("network")


class TestFinnhub(unittest.TestCase):
    def test_needs_a_key(self):
        with self.assertRaises(ValueError):
            FinnhubConnector({"api_key": " "})
        self.assertEqual(FinnhubConnector({"api_key": "k"})._http.headers["X-Finnhub-Token"], "k")

    def test_only_news_earnings_and_profiles(self):
        # Never quotes or a stream: those would take over from the user's broker.
        self.assertEqual(FinnhubConnector.capabilities(), ["company_profiles", "earnings_calendar", "news"])

    def test_profiles(self):
        c = connector()
        self.assertEqual(c.company_profile("acme"), {"name": "Acme Widgets Inc", "industry": "Widgets",
                                                     "market_cap": 1234.5e6, "currency": "USD"})
        # A fund's "N/A" industry is no industry.
        self.assertEqual(c.company_profile("WIDG")["industry"], "")
        before = len(c._http.gets)
        self.assertIsNone(c.company_profile("NDX"))     # an index: not asked
        self.assertEqual(len(c._http.gets), before)

    def test_headlines_cleaned(self):
        items = connector().company_news("acme", 7)
        self.assertEqual([n["headline"] for n in items], ["Made-up headline 1", "Made-up headline 2",
                                                          "Made-up headline 5"])
        self.assertEqual((items[0]["id"], items[0]["symbols"]), ("1001", ["ACME", "WIDG"]))

    def test_symbols(self):
        self.assertEqual([_ticker(s) for s in ("SPX", "NDX", "/ES", "/NQ", "BRK/B", "brk-b", "/CL")],
                         ["^GSPC", "^NDX", "^GSPC", "^NDX", "BRK.B", "BRK.B", None])
        c = connector()
        self.assertEqual(len(c.company_news("SPX", 7)), 1)
        self.assertEqual(c.company_news("SPX", 7)[0]["symbols"], [])     # ^GSPC isn't a ticker to click
        self.assertEqual(len(c.company_news("BRK/B", 7)), 1)
        before = len(c._http.gets)
        self.assertEqual(c.company_news("/CL", 7), [])
        self.assertEqual(len(c._http.gets), before)                       # not asked at all

    def test_window_asked(self):
        c = connector()
        c.company_news("ACME", 3)
        q = c._http.gets[-1][1]
        self.assertEqual((q["from"], q["to"]), ((TODAY - timedelta(days=3)).isoformat(), ahead(1)))

    def test_market_categories(self):
        c = connector()
        self.assertEqual(c.market_news("merger")[0]["symbols"], ["WIDG"])
        c.market_news("nonsense")
        self.assertEqual(c._http.gets[-1][1]["category"], "general")

    def test_calendar_order_and_week_steps(self):
        c = connector()
        rows = c.earnings(TODAY, TODAY + timedelta(days=13))
        self.assertEqual([(r["symbol"], r["hour"]) for r in rows],
                         [("BETA", "bmo"), ("ACME", "amc"), ("WIDG", "amc")])   # before the open first
        self.assertEqual(len(c._http.gets), 2)                                # a week at a time
        self.assertEqual(rows[1]["revenue_estimate"], 1e8)

    def test_calendar_cap_is_split(self):
        busy = [{"symbol": f"T{i}", "date": ahead(i % 4), "hour": "bmo", "epsEstimate": 1.0}
                for i in range(CALENDAR_CAP + 100)]
        rows = connector(calendar=busy).earnings(TODAY, TODAY + timedelta(days=6))
        self.assertEqual(len(rows), CALENDAR_CAP + 100)

    def test_history(self):
        rows = connector().earnings_history("ACME")
        self.assertEqual([r["period"] for r in rows], ["2030-06-30", "2030-03-31"])
        self.assertEqual((rows[0]["eps_actual"], rows[0]["surprise_pct"]), (0.4, -4.76))

    def test_refusals_say_why(self):
        for status, words in ((401, "API key"), (403, "plan"), (429, "60 calls")):
            with self.assertRaises(ConnectorError) as e:
                connector(status).market_news("general")
            self.assertIn(words, str(e.exception))

    def test_a_429_pauses_every_call_for_a_minute(self):
        c = connector(429)
        with self.assertRaisesRegex(ConnectorError, "60 calls a minute; pausing for 60s"):
            c.market_news("general")
        asked = len(c._http.gets)
        c._http.fail = None
        with self.assertRaisesRegex(ConnectorError, "skipped: over the rate limit .* asking again in"):
            c.company_news("ACME", 7)
        self.assertEqual(len(c._http.gets), asked, "nothing asked while paused")
        c._blocked_until = 0.0     # a minute later
        self.assertTrue(c.company_news("ACME", 7))

    def test_check(self):
        self.assertEqual(connector().check(), "2 top headlines; 3 earnings reports in the next 7 days")


def request(query=""):
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [],
                    "query_string": query.encode()})


def route(conns, path):
    m = next(m for m in discover(ROOT / "modules") if m.name == "news")
    router = _load_router(m, ModuleContext(conns, None, {}, {"default_symbol": "ACME"}))
    return next(r.endpoint for r in router.routes if r.path == path)


def body(res):
    return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)


def both(c):
    return Connections({"fh": c}, {"news": "fh", "earnings_calendar": "fh"})


def every(c):
    return Connections({"fh": c}, {"news": "fh", "earnings_calendar": "fh", "company_profiles": "fh"})


class TempStore:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()


def drain(loader):
    """Wait for the background reading to finish."""
    with loader.lock:
        thread = loader.thread
    if thread is not None:
        thread.join(5)


class TestProfileLoader(TempStore, unittest.TestCase):
    def loader(self):
        return ProfileLoader(self.store, sleep=lambda s: None)

    def test_reads_in_order_and_keeps(self):
        c, loader = connector(), self.loader()
        kept, state = loader.ask("fh", c, ["WIDG", "ACME", "NOPE", "ACME"])
        self.assertEqual((kept, state["left"]), ({}, 3))
        drain(loader)
        asked = [q["symbol"] for url, q in c._http.gets if url.endswith("/stock/profile2")]
        self.assertEqual(asked, ["WIDG", "ACME", "NOPE"])
        kept, state = loader.ask("fh", c, ["ACME", "NOPE"])
        self.assertEqual(state, {"left": 0, "error": ""})
        self.assertEqual(kept["ACME"]["name"], "Acme Widgets Inc")
        self.assertIsNone(kept["NOPE"])        # no company: kept too, not asked again

    def test_read_again_after_a_week(self):
        c, loader = connector(), self.loader()
        old = datetime.now() - timedelta(days=REFRESH_DAYS + 1)
        self.store.keep_company_profile("fh", "ACME", {"name": "Old"}, now=old)
        kept, state = loader.ask("fh", c, ["ACME"])
        self.assertEqual((kept["ACME"]["name"], state["left"]), ("Old", 1))   # shown until read again
        drain(loader)
        self.assertEqual(loader.ask("fh", c, ["ACME"])[0]["ACME"]["name"], "Acme Widgets Inc")

    def test_kept_per_source(self):
        loader = self.loader()
        self.store.keep_company_profile("other", "ACME", {"name": "Elsewhere"})
        self.assertEqual(loader.ask("fh", connector(), ["ACME"])[1]["left"], 1)
        drain(loader)

    def test_failures_say_so_and_skip(self):
        c, loader = connector(429), self.loader()
        loader.ask("fh", c, ["ACME"])
        drain(loader)
        kept, state = loader.ask("fh", c, ["ACME"])
        self.assertEqual(kept, {})
        self.assertEqual(state["left"], 0)                  # left alone for a while after two tries
        self.assertIn("failed or refused", state["error"])
        self.assertNotIn("429", state["error"])            # the reason stays in the log


class TestNewsTab(unittest.TestCase):
    def test_module_toml(self):
        m = next(m for m in discover(ROOT / "modules") if m.name == "news")
        self.assertEqual((m.error, m.tier, m.requires), ("", "premium", ["news"]))

    def test_symbol_with_earnings(self):
        status, res = body(route(both(connector()), "/symbol")(request("symbol=acme&days=3")))
        self.assertEqual((status, res["symbol"], res["days"], res["source"]), (200, "ACME", 3, "fh"))
        self.assertEqual(len(res["items"]), 3)
        e = res["earnings"]
        self.assertEqual((e["next"]["date"], e["next"]["eps_estimate"]), (ahead(1), 0.5))
        self.assertEqual(len(e["history"]), 2)

    def test_symbol_without_earnings_and_odd_days(self):
        conns = Connections({"fh": connector()}, {"news": "fh"})
        status, res = body(route(conns, "/symbol")(request("days=5")))
        self.assertEqual((status, res["symbol"], res["days"], res["earnings"]), (200, "ACME", 7, None))

    def test_earnings_failing_keeps_the_headlines(self):
        conns = Connections({"fh": connector(), "bad": connector("network")},
                            {"news": "fh", "earnings_calendar": "bad"})
        status, res = body(route(conns, "/symbol")(request("symbol=ACME")))
        self.assertEqual((status, len(res["items"])), (200, 3))
        self.assertIn("error", res["earnings"])

    def test_replies_are_kept(self):
        c = connector()
        r = route(both(c), "/symbol")
        r(request("symbol=ACME"))
        before = len(c._http.gets)
        r(request("symbol=ACME"))
        self.assertEqual(len(c._http.gets), before)

    def test_market_and_categories(self):
        status, res = body(route(both(connector()), "/market")(request("category=merger")))
        self.assertEqual((status, res["category"], len(res["items"])), (200, "merger", 1))
        self.assertEqual(res["categories"][0], {"id": "general", "label": "Top headlines"})
        self.assertEqual(body(route(both(connector()), "/market")(request("category=junk")))[1]["category"],
                         "general")

    def test_calendar(self):
        status, res = body(route(both(connector()), "/earnings")(request("days=14")))
        self.assertEqual((status, res["days"], len(res["rows"])), (200, 14, 3))
        self.assertEqual(body(route(both(connector()), "/earnings")(request("days=3")))[1]["days"], 7)

    def test_calendar_with_profiles(self):
        tmp = tempfile.TemporaryDirectory()
        store = Store(Path(tmp.name) / "test.db")
        try:
            store.keep_company_profile("fh", "ACME", {"name": "Acme Widgets Inc", "industry": "Widgets",
                                                     "market_cap": 1.2e9, "currency": "USD"})
            store.keep_company_profile("fh", "BETA", None)
            loader = ProfileLoader(store, sleep=lambda s: None)
            m = next(m for m in discover(ROOT / "modules") if m.name == "news")
            router = _load_router(m, ModuleContext(every(connector()), store, {}, {"default_symbol": "ACME"},
                                                   jobs={"company_profiles": loader}))
            calendar = next(r.endpoint for r in router.routes if r.path == "/earnings")
            status, res = body(calendar(request()))
            rows = {r["symbol"]: r for r in res["rows"]}
            self.assertEqual(rows["ACME"]["profile"]["market_cap"], 1.2e9)
            self.assertIsNone(rows["BETA"]["profile"])         # read: no company
            self.assertNotIn("profile", rows["WIDG"])          # not read yet
            self.assertEqual((res["profiles"]["source"], res["profiles"]["left"]), ("fh", 1))
            drain(loader)
        finally:
            store.close()
            tmp.cleanup()

    def test_calendar_without_profiles(self):
        status, res = body(route(both(connector()), "/earnings")(request()))
        self.assertIsNone(res["profiles"])
        self.assertTrue(all("profile" not in r for r in res["rows"]))

    def test_failure_and_not_connected(self):
        status, res = body(route(both(connector("network")), "/symbol")(request("symbol=ACME")))
        self.assertEqual(status, 502)
        self.assertNotIn("unreachable", res["error"])   # the reason stays in the log
        self.assertEqual(body(route(both(connector("network")), "/market")(request()))[0], 502)
        with self.assertRaises(NotConnected):
            route(Connections({}, {}), "/symbol")(request("symbol=ACME"))
        with self.assertRaises(NotConnected):
            route(Connections({"fh": connector()}, {"news": "fh"}), "/earnings")(request())


if __name__ == "__main__":
    unittest.main()
