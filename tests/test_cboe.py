"""The Cboe connector (connectors/cboe.py) against a fake Cboe: the shared
contract plus Cboe's own quirks (the file's header lists them).

Every number here is made up. Real responses in the repo would be
redistribution (ROADMAP.md, boundary 1).

    python -m unittest discover -s tests -t .
"""

import json
import unittest

import requests

from connectors import available
from connectors.base import ConnectorError
from connectors.cboe import BASE_URL, CboeConnector, _five_minutes, _vendor_symbol
from tests.contract import ConnectorContract


def option(name, **over):
    o = {"option": name, "bid": 1.1, "bid_size": 5.0, "ask": 1.3, "ask_size": 5.0, "iv": 0.2, "open_interest": 900.0,
         "volume": 40.0, "delta": 0.5, "gamma": 0.01, "vega": 0.1, "theta": -0.2, "rho": 0.01, "theo": 1.2,
         "change": 0.0, "open": 0.0, "high": 0.0, "low": 0.0, "tick": "up", "last_trade_price": 1.2,
         "last_trade_time": "2030-01-02T10:00:00", "percent_change": 0.0, "prev_day_close": 1.0}
    o.update(over)
    return o


SPX = [option("SPXW300102C00100000"), option("SPXW300102P00100000", gamma=None, iv=None),
       option("SPXW300103C00100000"), option("SPX300118C00100000"), option("SPXW300118P00105000"),
       option("B1SPX300102C00100000"),            # adjusted: left out
       option("junk")]
INTRADAY = [{"datetime": f"2030-01-02T09:{m:02d}:00", "sequence_number": m,
             "price": {"open": 100 + m, "high": 101 + m, "low": 99 + m, "close": 100.5 + m},
             "volume": {"stock_volume": 10, "calls_volume": 1, "puts_volume": 1, "total_options_volume": 2}}
            for m in range(31, 42)]
HISTORICAL = [{"date": "1975-01-02", "volume": "0.0", "open": "0.000000", "high": "70.9", "low": "69.0", "close": "70.2"},
              {"date": "2999-01-02", "volume": "0", "open": "100.0", "high": "102.0", "low": "99.0", "close": "101.0"}]


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakeCboe:
    """Stands in for requests.Session."""

    def __init__(self, fail=None):
        self.fail, self.asked, self.headers = fail, [], {}

    def get(self, url, timeout=None):
        path = url[len(BASE_URL) + 1:]
        self.asked.append(path)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail in ("429", "500"):
            return Response(int(self.fail), "made-up refusal")
        if self.fail == "html":
            return Response(200, "<html>maintenance</html>")
        files = {"options/_SPX.json": {"options": SPX, "symbol": "^SPX", "current_price": 101.0},
                 "quotes/_SPX.json": {"symbol": "^SPX", "current_price": 101.0, "prev_day_close": 100.0},
                 "charts/intraday/_SPX.json": INTRADAY, "charts/historical/_SPX.json": HISTORICAL,
                 "options/BRK.B.json": {"options": [option("BRKB300118C00400000")]}}
        if path not in files:
            return Response(403, "<Error><Code>AccessDenied</Code></Error>")
        return Response(200, {"timestamp": "2030-01-02 15:00:00", "data": files[path]})


def connector(fail=None):
    c = CboeConnector({})
    c._http = FakeCboe(fail)
    return c


class TestCboeContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector("network")


class TestCboe(unittest.TestCase):
    def test_listed_and_keyless(self):
        self.assertIn("cboe", available())
        self.assertEqual(CboeConnector.fields, ())
        self.assertEqual(CboeConnector.capabilities(), ["bars", "option_chains", "quotes"])
        self.assertEqual(CboeConnector.second_choice, ("bars",))

    def test_symbols(self):
        for symbol, vendor in (("SPX", "_SPX"), ("spx", "_SPX"), ("NDXP", "_NDX"), ("VIX", "_VIX"), ("SPY", "SPY"),
                               ("BRK/B", "BRK.B"), ("BRK-B", "BRK.B")):
            self.assertEqual(_vendor_symbol(symbol), vendor, symbol)
        for futures in ("/ES", "/NQ", ""):
            with self.assertRaisesRegex(ConnectorError, "no futures"):
                _vendor_symbol(futures)

    def test_chain(self):
        c = connector()
        self.assertEqual(c.expirations("SPX"), ["2030-01-02", "2030-01-03", "2030-01-18"])
        rows = c.chain("SPX", "2030-01-02")
        self.assertEqual([r["symbol"] for r in rows], ["SPXW300102C00100000", "SPXW300102P00100000"])
        call, put = rows
        self.assertEqual((call["strike"], call["right"], call["vendor_gamma"], call["vendor_iv"], call["last"]),
                         (100.0, "call", 0.01, 0.2, 1.2))
        self.assertEqual((put["vendor_gamma"], put["vendor_iv"]), (None, None))
        self.assertEqual(c._http.asked, ["options/_SPX.json"], "one download serves every expiration")
        self.assertEqual(c.chain("BRK/B", "2030-01-18")[0]["root"], "BRKB")

    def test_roots(self):
        by_root = connector().root_expirations("SPX")
        self.assertEqual(by_root, {"SPXW": ["2030-01-02", "2030-01-03", "2030-01-18"], "SPX": ["2030-01-18"]})
        self.assertEqual(connector().option_roots("SPX"), ["SPXW", "SPX"])

    def test_quote(self):
        self.assertEqual(connector().quote("SPX"), {"last": 101.0, "close": None, "prevclose": 100.0})

    def test_bars(self):
        c = connector()
        one = c.bars("SPX", 1, "1min")
        self.assertEqual((one[0]["t"], one[0]["o"], one[0]["v"]), ("2030-01-02T09:30:00", 131, 10))
        five = c.bars("SPX", 1, "5min")
        self.assertEqual([b["t"] for b in five], ["2030-01-02T09:30:00", "2030-01-02T09:35:00", "2030-01-02T09:40:00"])
        self.assertEqual((five[0]["o"], five[0]["c"], five[0]["h"], five[0]["v"]), (131, 135.5, 136, 50))
        daily = c.bars("SPX", 3650, "daily")
        self.assertEqual([(b["t"], b["c"], b["v"]) for b in daily], [("2999-01-02T00:00:00", 101.0, 0)])
        with self.assertRaises(ValueError):
            c.bars("SPX", 1, "15min")

    def test_five_minutes_empty(self):
        self.assertEqual(_five_minutes([]), [])

    def test_refusals(self):
        for fail, expect in (("500", "answered 500"), ("html", "isn't JSON"), ("network", "failed")):
            with self.assertRaisesRegex(ConnectorError, expect):
                connector(fail).quote("SPX")
        with self.assertRaisesRegex(ConnectorError, "not a symbol it lists"):
            connector().quote("NOPE")

    def test_rate_limit_pauses_asking(self):
        c = connector("429")
        with self.assertRaisesRegex(ConnectorError, "pausing"):
            c.quote("SPX")
        c._http.fail = None
        with self.assertRaisesRegex(ConnectorError, "rate limited"):
            c.expirations("SPX")
        self.assertEqual(len(c._http.asked), 1)


if __name__ == "__main__":
    unittest.main()
