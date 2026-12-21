"""core/saleconds.py: both feeds' spellings of a print's sale conditions.

    python -m unittest discover -s tests -t .
"""

import unittest

from core.saleconds import kind


class SaleConditionTests(unittest.TestCase):
    def test_tastytrade_and_ibkr_spellings_agree(self):
        # The pairs seen for the same prints on 2026-12-21.
        for tasty, ibkr, want in (("@   ", None, None), ("@F  ", "F", "sweep"), ("@F o", "F I", "sweep"),
                                  ("@7 V", "7 V", "package"), ("@4 W", "4 W", "avg"), ("@ UW", "UB", "avg"),
                                  ("@ TW", "TW", "avg"), ("@4  ", "4", "priced"), ("@ Z ", "Z", "late"),
                                  ("@ U ", "U", "late"), ("@ T ", "T", None), ("@  o", "I", None),
                                  ("@  Q", "O X", "auction"), ("C T ", "C T", None)):
            self.assertEqual(kind(tasty), want, tasty)
            self.assertEqual(kind(ibkr), want, ibkr)

    def test_a_contingent_trade_alone_is_a_package(self):
        self.assertEqual(kind("7"), "package")      # IBKR's CHX prints

    def test_an_odd_lot_is_not_an_opening_print(self):
        self.assertIsNone(kind("@ To"))
        self.assertEqual(kind("O"), "auction")    # IBKR's Arca opening print

    def test_none_and_empty(self):
        self.assertIsNone(kind(None))
        self.assertIsNone(kind(""))


if __name__ == "__main__":
    unittest.main()
