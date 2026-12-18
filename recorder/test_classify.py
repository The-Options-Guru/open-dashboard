"""The recorder's pure parts: side classification, OCC parsing, and turning a
stream event into a row. Needs nothing running and no token.

    python -m unittest discover -s recorder      (from the repo root)
    python -m unittest test_classify             (from inside recorder/)
"""

import math
import unittest

from classify import classify_side, parse_occ, print_row, tick_row

class ClassifySide(unittest.TestCase):
    def test_at_and_through_the_quote(self):
        self.assertEqual(classify_side(7.8, 7.7, 7.8), "ask")
        self.assertEqual(classify_side(7.9, 7.7, 7.8), "ask")
        self.assertEqual(classify_side(7.7, 7.7, 7.8), "bid")
        self.assertEqual(classify_side(7.6, 7.7, 7.8), "bid")

    def test_exact_midpoint_survives_float_noise(self):
        # 7.7 + 7.8 is 15.499999... in floating point.
        self.assertEqual(classify_side(7.75, 7.7, 7.8), "mid")
        self.assertEqual(classify_side(0.15, 0.1, 0.2), "mid")

    def test_inside_the_spread(self):
        self.assertEqual(classify_side(10.35, 10.2, 10.4), "near_ask")
        self.assertEqual(classify_side(10.25, 10.2, 10.4), "near_bid")

    def test_zero_bid_is_a_real_quote(self):
        self.assertEqual(classify_side(0.05, 0, 0.05), "ask")
        self.assertEqual(classify_side(0, 0, 0.05), "bid")

    def test_unusable_quotes(self):
        self.assertEqual(classify_side(1, 0.9, 0), "none")      # no ask
        self.assertEqual(classify_side(1, 1.2, 1.1), "none")    # crossed
        self.assertEqual(classify_side(1, math.nan, 1.1), "none")
        self.assertEqual(classify_side(1, None, 1.1), "none")

    def test_locked_market_goes_to_ask(self):
        self.assertEqual(classify_side(1, 1, 1), "ask")


class ParseOcc(unittest.TestCase):
    def test_put(self):
        self.assertEqual(parse_occ("SPXW260923P07705000"),
                         {"root": "SPXW", "expiration": "2026-09-23", "right": "P", "strike": 7705})

    def test_fractional_strike(self):
        self.assertEqual(parse_occ("SPY260923C00512500")["strike"], 512.5)

    def test_junk(self):
        self.assertIsNone(parse_occ("SPX"))
        self.assertIsNone(parse_occ(None))


class Rows(unittest.TestCase):
    # How the vendor's messages become events is the connector's to test
    # (tests/test_tradier.py); here, what the recorder makes of one.
    OPTION = {"kind": "option", "symbol": "SPXW300102P05000000", "ts_ms": 1893600000001,
              "price": 1.2, "size": 2, "bid": 1.2, "ask": 1.3, "exch": "C"}

    def test_print_row(self):
        p = print_row(self.OPTION, 1893600000050)
        self.assertEqual([p["root"], p["expiration"], p["strike"], p["right"], p["price"], p["size"],
                          p["bid"], p["ask"], p["ts_ms"], p["rx_ms"], p["side"]],
                         ["SPXW", "2030-01-02", 5000, "P", 1.2, 2, 1.2, 1.3, 1893600000001,
                          1893600000050, "bid"])

    def test_print_row_needs_an_occ_symbol(self):
        self.assertIsNone(print_row({**self.OPTION, "symbol": "SPX"}, 0))

    def test_missing_quote_kept_as_none(self):
        p = print_row({**self.OPTION, "bid": None, "ask": None}, 0)
        self.assertEqual((p["side"], p["bid"]), ("none", None))

    def test_tick_row(self):
        self.assertEqual(tick_row({"kind": "tick", "symbol": "SPX", "ts_ms": 5, "price": 5000.5}, 9),
                         {"symbol": "SPX", "ts_ms": 5, "price": 5000.5, "rx_ms": 9})


if __name__ == "__main__":
    unittest.main()
