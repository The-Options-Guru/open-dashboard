"""quote_board (connectors/base.py QuoteBoard), the Map tab's prices: how
each connector that offers it asks its vendor for hundreds of stocks, against
the fakes of the connectors' own tests. Every number is made up.

    python -m unittest discover -s tests -t .
"""

import unittest

from connectors import connector_class
from connectors.base import ConnectorError, board_checked, board_row, board_symbols
from tests import test_free_delayed, test_schwab, test_tastytrade, test_tradier

MANY = [f"S{i:03d}" for i in range(450)]


class Helpers(unittest.TestCase):
    def test_board_row(self):
        self.assertEqual(board_row(102, 100.0), {"last": 102.0, "prevclose": 100.0})
        for last, prev in ((None, 100.0), (102.0, None), (0, 100.0), (102.0, -1), (float("nan"), 100.0), (True, 1.0)):
            self.assertIsNone(board_row(last, prev), (last, prev))

    def test_board_symbols(self):
        self.assertEqual(board_symbols(["AAPL", "BRK.B"], "/"), {"AAPL": "AAPL", "BRK/B": "BRK.B"})

    def test_too_few_is_a_failure(self):
        self.assertEqual(board_checked({"A": 1}, ["A", "B"], "x"), {"A": 1})
        with self.assertRaisesRegex(ConnectorError, "only 1 of 3"):
            board_checked({"A": 1}, ["A", "B", "C"], "x")


class Tradier(unittest.TestCase):
    def test_share_classes_and_unknown_symbols(self):
        c, fake = test_tradier.tradier()
        rows = c.quote_board(["AAPL", "BRK.B", "NOPE"])
        self.assertEqual(rows, {"AAPL": {"last": 102.0, "prevclose": 100.0},
                                "BRK.B": {"last": 102.0, "prevclose": 100.0}})
        self.assertEqual(fake.requests[-1][1]["symbols"], "AAPL,BRK/B,NOPE")

    def test_a_few_calls_for_hundreds(self):
        c, fake = test_tradier.tradier()
        self.assertEqual(len(c.quote_board(MANY)), 450)
        self.assertEqual([len(p["symbols"].split(",")) for _, p in fake.requests], [200, 200, 50])


class Tastytrade(unittest.TestCase):
    def test_the_regular_session_last(self):
        c, fake = test_tastytrade.tasty()
        rows = c.quote_board(["AAPL", "BRK.B", "NOPE"])
        self.assertEqual(rows, {"AAPL": {"last": 102.0, "prevclose": 100.0},
                                "BRK.B": {"last": 102.0, "prevclose": 100.0}})
        self.assertEqual(fake.gets[-1][1], {"equity": "AAPL,BRK/B,NOPE"})

    def test_a_hundred_a_call(self):
        c, fake = test_tastytrade.tasty()
        self.assertEqual(len(c.quote_board(MANY)), 450)
        self.assertEqual([len(p["equity"].split(",")) for _, p, _ in fake.gets], [100, 100, 100, 100, 50])


class Schwab(unittest.TestCase):
    def test_the_regular_session_last(self):
        c = test_schwab.connector()
        rows = c.quote_board(["AAPL", "BRK.B", "NOPE"])
        self.assertEqual(rows, {"AAPL": {"last": 102.0, "prevclose": 100.0},
                                "BRK.B": {"last": 102.0, "prevclose": 100.0}})
        self.assertEqual(c._http.gets[-1][1]["symbols"], "AAPL,BRK/B,NOPE")


class Yahoo(unittest.TestCase):
    def test_market_value_comes_too(self):
        c, fake = test_free_delayed.free_delayed()
        rows = c.quote_board(["AAPL", "BRK.B", "NOPE"])
        self.assertEqual(rows, {"AAPL": {"last": 102.0, "prevclose": 100.0, "market_cap": 5e9},
                                "BRK.B": {"last": 102.0, "prevclose": 100.0, "market_cap": 5e9}})
        self.assertEqual(fake.calls[-1][1]["symbols"], "AAPL,BRK-B,NOPE")
        self.assertTrue(c.board_delayed)


class NotForEveryone(unittest.TestCase):
    def test_one_at_a_time_sources_dont_offer_it(self):
        # IBKR and TOS RTD count each symbol against a limit of open lines;
        # Cboe needs a download a symbol and refuses after about 65.
        for name in ("ibkr", "tos_rtd", "cboe"):
            self.assertNotIn("quote_board", connector_class(name).capabilities(), name)


if __name__ == "__main__":
    unittest.main()
