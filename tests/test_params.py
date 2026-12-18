"""Query parameters (server/params.py): junk falls back, never errors."""

import unittest
from datetime import datetime

from core.sessions import ET
from server import params


class Symbol(unittest.TestCase):
    def test_cleans_to_letters_digits_and_dots(self):
        self.assertEqual(params.symbol(" spx ", "SPY"), "SPX")
        self.assertEqual(params.symbol("BRK.B", "SPY"), "BRK.B")
        self.assertEqual(params.symbol("<script>", "SPY"), "SCRIPT")
        self.assertEqual(params.symbol("", "SPY"), "SPY")

    def test_a_future_keeps_its_leading_slash_only(self):
        self.assertEqual(params.symbol("/es", "SPY"), "/ES")
        self.assertEqual(params.symbol("/ES:XCME", "SPY"), "/ES")   # never a colon
        self.assertEqual(params.symbol("E/S/", "SPY"), "ES")
        self.assertEqual(params.symbol("//", "SPY"), "SPY")


class Upcoming(unittest.TestCase):
    LISTED = ["2026-11-13", "2026-11-11", "2026-11-12"]

    def at(self, day, hour, symbol="/ES"):
        return params.upcoming(symbol, self.LISTED, datetime(2026, 11, day, hour, 5, tzinfo=ET))

    def test_a_futures_expired_date_goes_once_the_next_session_starts(self):
        # Wednesday afternoon: the 11th's is still the session's own.
        self.assertEqual(self.at(11, 15), ["2026-11-11", "2026-11-12", "2026-11-13"])
        # From 18:00 ET the session is Thursday's, and through the night.
        self.assertEqual(self.at(11, 18), ["2026-11-12", "2026-11-13"])
        self.assertEqual(self.at(12, 1), ["2026-11-12", "2026-11-13"])

    def test_a_stocks_list_is_left_as_listed(self):
        self.assertEqual(self.at(12, 1, "NVDA"), ["2026-11-11", "2026-11-12", "2026-11-13"])


if __name__ == "__main__":
    unittest.main()
