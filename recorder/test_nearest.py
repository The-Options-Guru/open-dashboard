"""A combo with nothing expiring today recorded on its nearest listed
expiration, "all expirations" counted from that one, and telling a
holiday from a day none of the list expires. No network, no token.

    python -m unittest test_nearest     (from inside recorder/)
"""

import unittest
from types import SimpleNamespace

import chains

TUE, WED, FRI, NEXT_MON, NEXT_FRI = "2026-10-13", "2026-10-14", "2026-10-16", "2026-10-19", "2026-10-23"
SPY = SimpleNamespace(symbol="SPY", root="SPY")
AAPL = SimpleNamespace(symbol="AAPL", root="AAPL")   # Fridays only
MSFT = SimpleNamespace(symbol="MSFT", root="MSFT")   # Mondays, Wednesdays and Fridays
NONE = SimpleNamespace(symbol="XYZ", root="XYZ")     # no options listed at all


def opt(root, exp):
    return {"symbol": f"{root}{exp[2:4]}{exp[5:7]}{exp[8:10]}C00100000", "root": root,
            "expiration": exp, "strike": 100.0, "right": "call", "open_interest": 1}


class FakeChains:
    """Each symbol's listed expirations; `fail` raises for those symbols."""

    LISTED = {"SPY": [TUE, WED, FRI, NEXT_MON], "AAPL": [FRI, NEXT_FRI],
              "MSFT": [WED, FRI, NEXT_MON], "XYZ": []}

    def __init__(self, fail=()):
        self.fail = set(fail)

    def expirations(self, symbol):
        if symbol in self.fail:
            raise OSError("vendor down")
        return list(self.LISTED[symbol])

    def chain(self, symbol, expiration):
        return [opt(symbol, expiration)] if expiration in self.LISTED[symbol] else []


def first_chains(combos, day):
    """What record.py has after its first fetch: every combo on `day`."""
    legs = [(c, day) for c in combos]
    return legs, chains.all_chains(FakeChains(), legs)


class ToNearest(unittest.TestCase):
    def test_a_stock_with_nothing_today_moves_to_its_nearest(self):
        legs, options = first_chains([SPY, AAPL, MSFT], TUE)
        legs, options, notes = chains.to_nearest(FakeChains(), legs, options, TUE)
        self.assertEqual([(c.root, e) for c, e in legs], [("SPY", TUE), ("AAPL", FRI), ("MSFT", WED)])
        self.assertEqual(options[("AAPL", FRI)][0]["expiration"], FRI)
        self.assertNotIn(("AAPL", TUE), options)
        self.assertEqual(len(notes), 2)
        self.assertIn("recording its nearest expiration, 2026-10-16", notes[0])

    def test_on_its_own_expiration_day_it_is_the_0dte(self):
        legs, options = first_chains([AAPL], FRI)
        legs, _, notes = chains.to_nearest(FakeChains(), legs, options, FRI)
        self.assertEqual([(c.root, e) for c, e in legs], [("AAPL", FRI)])
        self.assertEqual(notes, [])

    def test_nothing_listed_or_a_failed_lookup_keeps_the_empty_leg(self):
        # Its underlying stays subscribed, so the stock's own prints still record.
        legs, options = first_chains([NONE, AAPL], TUE)
        legs, options, notes = chains.to_nearest(FakeChains(fail={"AAPL"}), legs, options, TUE)
        self.assertEqual([(c.root, e) for c, e in legs], [("XYZ", TUE), ("AAPL", TUE)])
        self.assertEqual(options, {("XYZ", TUE): [], ("AAPL", TUE): []})
        self.assertIn("not recording its options", notes[0])
        self.assertIn("lookup failed", notes[1])


class RootChains(FakeChains):
    """Tells roots apart, as SPX's SPXW and SPX do: SPX lists only Friday."""

    def root_expirations(self, symbol):
        return {"SPY": list(self.LISTED["SPY"]), "SPYM": [FRI]}


class AddAll(unittest.TestCase):
    def test_every_later_expiration_after_the_one_recorded(self):
        legs, options = first_chains([SPY, AAPL], TUE)
        legs, options, _ = chains.to_nearest(FakeChains(), legs, options, TUE)
        notes = chains.add_all(FakeChains(), legs, options, [SPY, AAPL], TUE)
        self.assertEqual(notes, [])
        # AAPL records Friday, so its later ones start the Friday after.
        self.assertEqual([(c.root, e) for c, e in legs],
                         [("SPY", TUE), ("AAPL", FRI), ("SPY", WED), ("SPY", FRI), ("SPY", NEXT_MON),
                          ("AAPL", NEXT_FRI)])
        self.assertIn(("AAPL", NEXT_FRI), options)

    def test_a_slow_source_records_its_most_in_all(self):
        # Connector.max_expirations (IBKR: 4); here 2: today and one more.
        class Slow(FakeChains):
            max_expirations = 2
        legs, options = first_chains([SPY], TUE)
        notes = chains.add_all(Slow(), legs, options, [SPY], TUE)
        self.assertEqual([e for c, e in legs], [TUE, WED])
        self.assertEqual(sorted(options), [("SPY", TUE), ("SPY", WED)])
        self.assertIn("2 in all from this connection (2 later ones left out)", notes[0])

    def test_a_combo_not_otherwise_recorded_counts_from_today(self):
        legs, options = first_chains([SPY], TUE)
        chains.add_all(FakeChains(), legs, options, [MSFT], TUE)
        self.assertEqual([e for c, e in legs if c is MSFT], [WED, FRI, NEXT_MON])

    def test_a_roots_own_list_is_used_when_the_connection_has_one(self):
        self.assertEqual(chains.later_expirations(RootChains(), SPY, TUE), [WED, FRI, NEXT_MON])
        self.assertEqual(chains.later_expirations(RootChains(), SimpleNamespace(symbol="SPY", root="SPYM"), TUE),
                         [FRI])

    def test_nothing_after_or_a_failed_lookup_is_a_note(self):
        legs, options = first_chains([AAPL], NEXT_FRI)
        notes = chains.add_all(FakeChains(), legs, options, [AAPL], NEXT_FRI)
        self.assertEqual(len(legs), 1)
        self.assertIn("no expiration listed after 2026-10-23", notes[0])
        notes = chains.add_all(FakeChains(fail={"AAPL"}), legs, options, [AAPL], NEXT_FRI)
        self.assertIn("lookup failed", notes[0])

    def test_a_failed_later_chain_is_left_out_and_said(self):
        class Flaky(FakeChains):
            def chain(self, symbol, expiration):
                if expiration == FRI:
                    raise OSError("vendor hiccup")
                return super().chain(symbol, expiration)
        legs, options = first_chains([SPY], TUE)
        missed = []
        notes = chains.add_all(Flaky(), legs, options, [SPY], TUE, missed)
        self.assertEqual([e for _, e in legs], [TUE, WED, NEXT_MON])
        self.assertIn("couldn't fetch 1 later expirations", notes[0])
        # Kept for another try: still failing it stays missed; then it comes.
        self.assertEqual(missed, [(SPY, FRI)])
        got, still = chains.retry_missed(Flaky(), missed)
        self.assertEqual((got, still), ([], [(SPY, FRI)]))
        got, still = chains.retry_missed(FakeChains(), still)
        self.assertEqual(([(c, e) for c, e, _ in got], still), ([(SPY, FRI)], []))
        self.assertEqual(got[0][2][0]["expiration"], FRI)


class TradingDay(unittest.TestCase):
    def test_spy_lists_every_trading_day(self):
        self.assertTrue(chains.trading_day(FakeChains(), TUE))
        # A holiday: nothing listed for it, SPY included.
        self.assertFalse(chains.trading_day(FakeChains(), "2026-10-15"))


if __name__ == "__main__":
    unittest.main()


class UnpricedChains(unittest.TestCase):
    """A connection that lists contracts but won't price them (an unfunded
    tastytrade account: connectors/base.py QuotesRefused) still records."""

    class Refused(Exception):
        def __init__(self, message, rows=None):
            super().__init__(message)
            self.rows = rows

    def test_the_contract_list_is_enough_to_record(self):
        refused = self.Refused

        class Unfunded(FakeChains):
            def chain(self, symbol, expiration):
                rows = [{**o, "open_interest": None} for o in FakeChains.chain(self, symbol, expiration)]
                raise refused("tastytrade refuses quotes to this account (403)", rows)

        _, options = None, chains.all_chains(Unfunded(), [(SPY, TUE)])
        self.assertEqual([o["symbol"] for o in options[("SPY", TUE)]], ["SPY261013C00100000"])
        self.assertIsNone(options[("SPY", TUE)][0]["open_interest"])

    def test_any_other_failure_still_fails(self):
        class Down(FakeChains):
            def chain(self, symbol, expiration):
                raise self_error

        self_error = self.Refused("no rows")                     # refused, but nothing listed to fall back on
        with self.assertRaises(self.Refused):
            chains.all_chains(Down(), [(SPY, TUE)])
        self_error = OSError("vendor down")
        with self.assertRaises(OSError):
            chains.all_chains(Down(), [(SPY, TUE)])
