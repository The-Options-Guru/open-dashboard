"""The Yahoo Finance connector against a fake Yahoo: the shared contract plus
Yahoo's own quirks (connectors/free_delayed.py's header lists them).

Every number here is made up. Real responses in the repo would be
redistribution (ROADMAP.md, boundary 1).
"""

import calendar
import time
import unittest
from datetime import date, datetime

import requests

from connectors import available, load_connections
from connectors.base import ConnectorError
from connectors.free_delayed import FreeDelayedConnector, _is_monthly
from core.sessions import ET
from tests.contract import ConnectorContract

# 2030-01-02 is a Wednesday; 2030-01-18 the month's third Friday.
LISTED = ["2030-01-02", "2030-01-03", "2030-01-18"]


def stamp(iso):
    return calendar.timegm(date.fromisoformat(iso).timetuple())


def contract(root, iso, right, strike, **over):
    d = date.fromisoformat(iso)
    c = {"contractSymbol": f"{root}{d:%y%m%d}{right[0].upper()}{int(strike * 1000):08d}",
         "strike": strike, "currency": "USD", "lastPrice": 1.2, "change": 0.1,
         "percentChange": 9.0, "volume": 40, "openInterest": 900, "bid": 1.1, "ask": 1.3,
         "contractSize": "REGULAR", "expiration": stamp(iso), "lastTradeDate": stamp(iso),
         "impliedVolatility": 0.00001, "inTheMoney": False}
    c.update(over)
    return c


def et(iso_minute):
    return int(datetime.fromisoformat(iso_minute).replace(tzinfo=ET).timestamp())


BAR_TIMES = ["2030-01-02T04:00", "2030-01-02T09:25", "2030-01-02T09:30", "2030-01-02T09:35",
             "2030-01-02T09:40", "2030-01-02T15:55", "2030-01-02T16:00", "2030-01-02T16:05"]


class Response:
    def __init__(self, status, body="", text=None):
        self.status_code, self._body = status, body
        self.ok = 200 <= status < 300
        self.text = text if text is not None else repr(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not JSON")
        return self._body


class FakeYahoo:
    """Stands in for requests.Session: Yahoo's cookie page, crumb, quote,
    options and chart endpoints, in Yahoo's own shapes."""

    def __init__(self, fail=None):
        self.fail = fail            # None | "http" | "network" | "rate"
        self.headers = {}
        self.calls = []
        self.crumbs_given = 0
        self.stale_once = False     # refuse the first crumb as Yahoo does a stale one
        self.nearest_for_unlisted = False

    @property
    def crumb(self):
        return f"crumb{self.crumbs_given}"

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.calls.append((url, params))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if url == "https://fc.yahoo.com":
            return Response(404, text="<html>not found</html>")
        if self.fail == "http":
            return Response(500, text="fake: internal error")
        if self.fail == "rate":
            return Response(429, text="Too Many Requests")
        path = url.split("finance.yahoo.com", 1)[1]
        if path == "/v1/test/getcrumb":
            self.crumbs_given += 1
            return Response(200, text=self.crumb)
        if path.startswith("/v8/finance/chart/"):
            return Response(200, self._chart(path.rsplit("/", 1)[1]))
        if params.get("crumb") != self.crumb or self.stale_once:
            self.stale_once = False
            return Response(401, {"finance": {"result": None, "error": {
                "code": "Unauthorized", "description": "Invalid Crumb"}}})
        if path == "/v7/finance/quote" and "," in params["symbols"]:
            # A board: BRK.B is spelled BRK-B; one Yahoo doesn't know is left out.
            return Response(200, {"quoteResponse": {"result": [
                {"symbol": s, "regularMarketPrice": 102.0, "regularMarketPreviousClose": 100.0,
                 "marketCap": 5_000_000_000} for s in params["symbols"].split(",") if s != "NOPE"],
                "error": None}})
        if path == "/v7/finance/quote":
            return Response(200, {"quoteResponse": {"result": [
                {"symbol": params["symbols"], "regularMarketPrice": 5000.0,
                 "regularMarketPreviousClose": 4990.0, "marketState": "REGULAR"}], "error": None}})
        if path.startswith("/v7/finance/options/"):
            return Response(200, self._options(path.rsplit("/", 1)[1], params.get("date")))
        raise AssertionError(f"unexpected Yahoo call {url}")

    def _options(self, vs, when):
        if vs == "NOPE":
            return {"optionChain": {"result": [], "error": None}}
        iso = LISTED[0] if when is None else next(
            (e for e in LISTED if stamp(e) == when), LISTED[0] if self.nearest_for_unlisted else None)
        groups = []
        if iso:
            roots = ["SPXW", "SPX"] if iso == "2030-01-18" else ["SPXW"]
            calls = [contract(r, iso, "call", k) for r in roots for k in (4990.0, 5000.0)]
            puts = [contract(r, iso, "put", k) for r in roots for k in (4990.0, 5000.0)]
            # A quiet contract: Yahoo leaves fields out rather than sending null.
            calls.append({"contractSymbol": f"SPXW{date.fromisoformat(iso):%y%m%d}C05020000",
                          "strike": 5020.0, "expiration": stamp(iso)})
            groups = [{"expirationDate": stamp(iso), "hasMiniOptions": False,
                       "calls": calls, "puts": puts}]
        return {"optionChain": {"result": [{
            "underlyingSymbol": vs, "expirationDates": [stamp(e) for e in LISTED],
            "strikes": [4990.0, 5000.0, 5020.0], "hasMiniOptions": False,
            "quote": {"symbol": vs, "regularMarketPrice": 5000.0}, "options": groups}],
            "error": None}}

    def _chart(self, vs):
        n = len(BAR_TIMES)
        quote = {"open": [5000.25] * n, "high": [5002.5] * n, "low": [4998.0] * n,
                 "close": [5001.00000001] * n, "volume": [123456] * n}
        for k in quote:
            quote[k][4] = None   # 09:40: nothing traded
        return {"chart": {"result": [{
            "meta": {"symbol": vs, "instrumentType": "INDEX" if vs.startswith("^") else "ETF"},
            "timestamp": [et(t) for t in BAR_TIMES],
            "indicators": {"quote": [quote]}}], "error": None}}


def free_delayed(fail=None):
    c = FreeDelayedConnector({})
    fake = FakeYahoo(fail)
    c._http = fake
    return c, fake


class FreeDelayedContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return free_delayed()[0]

    def failing_connector(self):
        return free_delayed("http")[0]


class FreeDelayedQuirks(unittest.TestCase):
    def test_no_fields_and_loads_without_settings(self):
        self.assertEqual(FreeDelayedConnector.fields, ())
        self.assertIn("free_delayed", available())
        conns = load_connections({"connections": [{"connector": "free_delayed"}]})
        self.assertEqual(conns.serving("option_chains"), "free_delayed")

    def test_network_failure_is_clean(self):
        c, _ = free_delayed("network")
        with self.assertRaises(ConnectorError):
            c.quote("SPY")

    def test_stale_crumb_is_fetched_again_once(self):
        c, fake = free_delayed()
        fake.stale_once = True
        self.assertEqual(c.quote("SPY")["last"], 5000.0)
        self.assertEqual(fake.crumbs_given, 2)

    def test_crumb_is_kept_between_calls(self):
        c, fake = free_delayed()
        c.quote("SPY")
        c.expirations("SPY")
        self.assertEqual(fake.crumbs_given, 1)

    def test_rate_limit_stops_calls(self):
        c, fake = free_delayed()
        c.quote("SPY")
        fake.fail = "rate"
        with self.assertRaises(ConnectorError):
            c.bars("SPY", 1)
        fake.fail, before = None, len(fake.calls)
        with self.assertRaises(ConnectorError):
            c.bars("SPY", 1)
        self.assertEqual(len(fake.calls), before, "called Yahoo while rate limited")
        c._blocked_until = time.time() - 1
        self.assertTrue(c.bars("SPY", 1))

    def test_indices_get_a_caret(self):
        c, fake = free_delayed()
        c.quote("SPX")
        self.assertEqual(fake.calls[-1][1]["symbols"], "^SPX")

    def test_futures_are_refused(self):
        c, fake = free_delayed()
        with self.assertRaises(ConnectorError):
            c.expirations("/ES")
        self.assertEqual(fake.calls, [])

    def test_bars_trim_extended_hours_and_empty_bars(self):
        bars = free_delayed()[0].bars("SPY", 1)
        self.assertEqual([b["t"][11:16] for b in bars], ["09:30", "09:35", "15:55", "16:00"])
        self.assertEqual(bars[0]["c"], 5001.0)
        self.assertEqual(bars[0]["v"], 123456)

    def test_extended_hours_bars(self):
        c, fake = free_delayed()
        bars = c.bars("SPY", 1, extended=True)
        self.assertEqual(fake.calls[-1][1]["includePrePost"], "true")
        self.assertEqual([b["t"][11:16] for b in bars], ["04:00", "09:25", "09:30", "09:35", "15:55",
                                                         "16:00", "16:05"])
        c.bars("SPY", 400, "daily", extended=True)
        self.assertEqual(fake.calls[-1][1]["includePrePost"], "false")

    def test_daily_bars(self):
        c, fake = free_delayed()
        bars = c.bars("SPY", 400, "daily")
        self.assertEqual(fake.calls[-1][1]["interval"], "1d")
        self.assertTrue(bars and all(b["t"].endswith("T00:00:00") for b in bars))
        c.bars("SPY", 400, "1min")   # Yahoo keeps 7 days of these
        self.assertGreaterEqual(fake.calls[-1][1]["period1"], time.time() - 7 * 86400 - 60)

    def test_index_bars_have_no_volume(self):
        self.assertTrue(all(b["v"] == 0 for b in free_delayed()[0].bars("SPX", 1)))

    def test_chain_asks_by_utc_midnight(self):
        c, fake = free_delayed()
        c.chain("SPX", "2030-01-03")
        self.assertEqual(fake.calls[-1][1]["date"], stamp("2030-01-03"))

    def test_unlisted_date_is_empty_even_when_another_is_sent(self):
        c, fake = free_delayed()
        fake.nearest_for_unlisted = True
        self.assertEqual(c.chain("SPX", "2030-01-04"), [])

    def test_vendor_iv_is_dropped_and_missing_fields_are_zero(self):
        chain = free_delayed()[0].chain("SPX", "2030-01-02")
        self.assertTrue(all(o["vendor_iv"] is None and o["vendor_gamma"] is None for o in chain))
        quiet = next(o for o in chain if o["strike"] == 5020.0)
        self.assertEqual((quiet["bid"], quiet["ask"], quiet["last"], quiet["volume"],
                          quiet["open_interest"]), (0.0, 0.0, None, 0, 0))

    def test_monthly_holds_both_roots(self):
        chain = free_delayed()[0].chain("SPX", "2030-01-18")
        self.assertEqual({o["root"] for o in chain}, {"SPX", "SPXW"})

    def test_spx_roots_by_expiration(self):
        by_root = free_delayed()[0].root_expirations("SPX")
        self.assertEqual(by_root, {"SPXW": LISTED, "SPX": ["2030-01-18"]})

    def test_stock_has_one_root(self):
        self.assertEqual(free_delayed()[0].option_roots("SPY"), ["SPY"])

    def test_no_options_listed(self):
        with self.assertRaises(ConnectorError):
            free_delayed()[0].expirations("NOPE")

    def test_monthly_rules(self):
        d = date.fromisoformat
        # Third Friday, and the Thursday before a third-Friday holiday.
        self.assertTrue(_is_monthly("SPX", d("2030-01-18"), set()))
        self.assertTrue(_is_monthly("RUT", d("2027-06-17"), {d("2027-06-17")}))
        self.assertFalse(_is_monthly("SPX", d("2027-06-17"), {d("2027-06-17"), d("2027-06-18")}))
        self.assertFalse(_is_monthly("SPX", d("2030-01-11"), set()))
        # VIX: the Wednesday 30 days before the next third Friday, or the Tuesday.
        self.assertTrue(_is_monthly("VIX", d("2026-11-18"), set()))
        self.assertTrue(_is_monthly("VIX", d("2027-05-18"), set()))
        self.assertFalse(_is_monthly("VIX", d("2026-11-04"), set()))


if __name__ == "__main__":
    unittest.main()
