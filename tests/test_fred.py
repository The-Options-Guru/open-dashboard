"""FRED (connectors/fred.py) against a fake FRED with made-up dates and
numbers, the Fed's meetings (core/fomc.py), and the News tab's economic
calendar route (modules/news/).

    python -m unittest discover -s tests -t .
"""

import json
import unittest
from datetime import date, datetime
from unittest import mock

import requests

from connectors import Connections, NotConnected
from connectors.base import ConnectorError
from connectors.fred import BASE_URL, NOTICE, RELEASES, FredConnector, _passed
from core import fomc
from core.sessions import ET
from tests.contract import ConnectorContract
from tests.test_finnhub import ROOT, body, request
from server.modules import ModuleContext, _load_router, discover

NOW = datetime(2026, 11, 10, 10, 0, tzinfo=ET)       # a Tuesday, after 8:30
# release id -> its made-up dates
DATES = {10: ["2026-11-10", "2026-12-10"], 180: ["2026-11-12", "2026-11-19"], 46: ["2026-11-13"],
         50: ["2026-11-06"]}
# series -> (realtime_start of the newest, [(period, value), ...] newest first)
SERIES = {"CPIAUCSL": ("2026-11-10", [("2026-10-01", "0.31"), ("2026-09-01", "0.42")]),
          "CPILFESL": ("2026-11-10", [("2026-10-01", "."), ("2026-09-01", "0.22")]),   # a gap
          "ICSA": ("2026-11-06", [("2026-10-31", "201000"), ("2026-10-24", "199000")]),
          "PPIFIS": ("2026-10-15", [("2026-09-01", "0.10"), ("2026-08-01", "-0.20")]),
          "PAYEMS": ("2026-11-06", [("2026-10-01", "121"), ("2026-09-01", "88")]),
          "UNRATE": ("2026-11-06", [("2026-10-01", "4.1")])}


class Response:
    def __init__(self, status, body, headers=None):
        self.status_code, self.headers = status, headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakeFred:
    """Stands in for requests.Session."""

    def __init__(self, fail=None):
        self.fail, self.asked = fail, []

    def get(self, url, params=None, timeout=None):
        path = url[len(BASE_URL) + 1:]
        self.asked.append((path, dict(params)))
        if self.fail == "network":
            raise requests.ConnectionError(f"fake: unreachable with url: /fred/{path}?api_key={params['api_key']}")
        if self.fail == "key":
            return Response(400, {"error_code": 400, "error_message": "Bad Request.  The value for variable "
                                  "api_key is not registered.  Read https://fred.stlouisfed.org/docs/api/api_key.html"})
        if self.fail in ("429", "500"):
            return Response(int(self.fail), {"error_message": "made-up refusal"}, {"Retry-After": "30"})
        if self.fail == "html":
            return Response(200, "<html>maintenance</html>")
        if path == "release/dates":
            days = [d for d in DATES.get(params["release_id"], [])
                    if params["realtime_start"] <= d <= params["realtime_end"]]
            return Response(200, {"release_dates": [{"release_id": params["release_id"], "date": d} for d in days]})
        assert path == "series/observations", path
        took, rows = SERIES.get(params["series_id"], ("", []))
        units = params["units"]
        return Response(200, {"observations": [
            {"realtime_start": took, "realtime_end": took, "date": p,
             "value": "." if units == "pc1" and params["series_id"] == "CPIAUCSL" else v}
            for p, v in rows[:params["limit"]]]})


def connector(fail=None):
    c = FredConnector({"api_key": "made-up-key"})
    c._http = FakeFred(fail)
    return c


def events(c, start=date(2026, 11, 9), end=date(2026, 11, 23), now=NOW):
    with mock.patch("connectors.fred.datetime") as dt:
        dt.now.return_value = now
        return c.economic_events(start, end)


class TestFredContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector("network")


class TestFred(unittest.TestCase):
    def test_needs_a_key(self):
        with self.assertRaises(ValueError):
            FredConnector({"api_key": " "})

    def test_offers_the_economic_calendar_only(self):
        self.assertEqual(FredConnector.capabilities(), ["economic_calendar"])
        self.assertEqual(FredConnector.notice, NOTICE)
        self.assertIn("not endorsed or certified by the Federal Reserve Bank of St. Louis", NOTICE)

    def test_events(self):
        rows = events(connector())
        self.assertEqual([(r["date"], r["id"].split(":")[0], r["status"]) for r in rows], [
            ("2026-11-10", "cpi", "out"), ("2026-11-12", "claims", "due"),
            ("2026-11-13", "ppi", "due"), ("2026-11-19", "claims", "due")])
        cpi = rows[0]
        self.assertEqual((cpi["name"], cpi["time"], cpi["impact"]), ("CPI (consumer prices)", "08:30", "high"))
        # The y/y readings have no value for October (a gap) and are left out.
        self.assertEqual([(r["label"], r["value"], r["previous"], r["unit"], r["period"]) for r in cpi["readings"]],
                         [("CPI m/m", 0.31, 0.42, "%", "2026-10-01")])
        self.assertEqual(rows[1]["readings"][0]["value"], 201.0)    # claims in thousands
        self.assertEqual(rows[3]["readings"], [], "only the next of a release carries last time's numbers")

    def test_late_until_fred_has_it(self):
        later = datetime(2026, 11, 13, 9, 0, tzinfo=ET)          # PPI's 8:30 passed, FRED still has September
        ppi = next(r for r in events(connector(), now=later) if r["id"].startswith("ppi"))
        self.assertEqual((ppi["status"], ppi["readings"][0]["period"]), ("late", "2026-09-01"))
        before = datetime(2026, 11, 10, 8, 0, tzinfo=ET)          # before CPI's 8:30
        self.assertEqual(events(connector(), now=before)[0]["status"], "due")

    def test_dates_are_kept(self):
        c = connector()
        events(c)
        before = sum(1 for p, _ in c._http.asked if p == "release/dates")
        events(c)
        self.assertEqual(sum(1 for p, _ in c._http.asked if p == "release/dates"), before)
        self.assertEqual(before, len(RELEASES))

    def test_passed(self):
        self.assertTrue(_passed("2026-11-09", "08:30", NOW))
        self.assertTrue(_passed("2026-11-10", "08:30", NOW))
        self.assertFalse(_passed("2026-11-10", "10:30", NOW))
        self.assertFalse(_passed("2026-11-11", "", NOW))

    def test_refusals_never_show_the_key(self):
        for fail, expect in (("key", "refused the API key"), ("500", "answered 500"), ("html", "not JSON"),
                             ("network", "unreachable")):
            with self.assertRaisesRegex(ConnectorError, expect) as e:
                events(connector(fail))
            self.assertNotIn("made-up-key", str(e.exception))

    def test_rate_limit_pauses_asking(self):
        c = connector("429")
        with self.assertRaisesRegex(ConnectorError, r"pausing for (29|30)s"):
            events(c)
        c._http.fail = None
        with self.assertRaisesRegex(ConnectorError, "skipped: over its rate limit"):
            events(c)
        self.assertEqual(len(c._http.asked), 1, "nothing asked while paused")


class TestFomc(unittest.TestCase):
    def test_decisions_and_minutes(self):
        rows = fomc.events(date(2026, 10, 26), date(2026, 11, 30), NOW)
        self.assertEqual([(r["date"], r["name"], r["status"]) for r in rows], [
            ("2026-10-28", "FOMC rate decision", "out"),
            ("2026-11-18", "FOMC minutes (the Oct 28 meeting)", "due")])
        self.assertEqual(fomc.events(date(2026, 12, 9), date(2026, 12, 9), NOW)[0]["name"],
                         "FOMC rate decision, with projections")

    def test_minutes_match_the_feds_dates(self):
        # The minutes dates the Fed lists for 2026's first six meetings.
        listed = ["2026-02-18", "2026-04-08", "2026-05-20", "2026-07-08", "2026-08-19", "2026-10-07"]
        rows = fomc.events(date(2026, 1, 1), date(2026, 10, 31), NOW)
        self.assertEqual([r["date"] for r in rows if r["id"].startswith("fomc-minutes")], listed)

    def test_decisions_in_order(self):
        days = [d for d, _ in fomc.DECISIONS]
        self.assertEqual(days, sorted(days))
        self.assertTrue(all(d.weekday() == 2 for d in days), "decisions are on Wednesdays")


def route(conns):
    m = next(m for m in discover(ROOT / "modules") if m.name == "news")
    router = _load_router(m, ModuleContext(conns, None, {}, {"default_symbol": "ACME"}))
    return next(r.endpoint for r in router.routes if r.path == "/economic")


class TestNewsEconomic(unittest.TestCase):
    def test_route(self):
        with mock.patch("core.sessions.now_et", return_value=NOW), \
                mock.patch("connectors.fred.datetime") as dt:
            dt.now.return_value = NOW
            status, res = body(route(Connections({"fred": connector()}, {"economic_calendar": "fred"}))(
                request("days=14")))
        self.assertEqual((status, res["source"], res["days"], res["from"], res["to"]),
                         (200, "fred", 14, "2026-11-09", "2026-11-23"))
        self.assertEqual(res["notice"], NOTICE)
        self.assertFalse(res["fomc_missing"])
        names = [r["name"] for r in res["rows"]]
        self.assertIn("FOMC minutes (the Oct 28 meeting)", names)
        self.assertEqual([r["date"] for r in res["rows"]], sorted(r["date"] for r in res["rows"]))

    def test_failure_and_not_connected(self):
        with mock.patch("core.sessions.now_et", return_value=NOW):
            status, res = body(route(Connections({"fred": connector("network")},
                                                 {"economic_calendar": "fred"}))(request()))
            self.assertEqual((status, res["days"]), (502, 7))
            self.assertNotIn("unreachable", res["error"])
            with self.assertRaises(NotConnected):
                route(Connections({}, {}))(request())


if __name__ == "__main__":
    unittest.main()
