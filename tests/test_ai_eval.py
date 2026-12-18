"""The AI test set's own checks (tools/ai_eval): they only point at what to
read, so they must not cry wolf on figures the data holds."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("ai_eval", ROOT / "tools" / "ai_eval" / "ai_eval.py")
ai_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai_eval)

DATA = ("Now: Friday 2030-01-18, 10:05 ET.\nWhole session: calls bought 14,250, sold 3,100; premium $1.2M.\n"
        "100: net GEX $35.0M; 10:30:05 ET, 95 put: 20 contracts at an average 15.00; spot 173.86, -6.5% to +7.8%")


class Checks(unittest.TestCase):
    def case(self, kind="explain", **over):
        return {"name": "x", "kind": kind, "question": "q", **over}

    def test_numbers_the_data_holds_pass(self):
        reply = ("At 10:30:05 on 2030-01-18, 20 contracts of the 95 put traded at 15. Calls bought were 14,250 "
                 "against 3,100 sold ($1.2M), with spot at 173.86 (-6.5% below to 7.8% above) and $35.0M net GEX.")
        self.assertEqual(ai_eval.unsupported_numbers(reply, DATA), [])
        self.assertEqual(ai_eval.check(self.case(), reply, DATA, None), [])

    def test_numbers_it_doesnt_hold_are_named(self):
        reply = "Calls bought were 14,250, about 5.1 times the 3,100 sold, worth $2.4M; 3 strikes led."
        # A small whole number (3 strikes) is a count, not a figure.
        self.assertEqual(ai_eval.unsupported_numbers(reply, DATA), ["5.1", "2.4M"])
        self.assertIn("numbers not in the data: 5.1, 2.4M", ai_eval.check(self.case(), reply, DATA, None))

    def test_a_figure_two_quoted_figures_come_to_passes(self):
        data = "calls bought 14,250, sold 3,100; puts bought 344,287 for $22.1M"
        # A difference, a ratio, a share and a sum of figures the reply quotes.
        self.assertEqual(ai_eval.unsupported_numbers(
            "Calls: 14,250 bought vs 3,100 sold, net 11,150, about 4.6 times, 82% of the 17,350 traded.", data), [])
        # Dollars a contract ($22.1M over 344,287 is about $64) passes; the unit slip doesn't.
        self.assertEqual(ai_eval.unsupported_numbers("344,287 puts for $22.1M, about $64 each.", data), [])
        self.assertEqual(ai_eval.unsupported_numbers("344,287 puts for $22.1M, about $0.64 each.", data), ["0.64"])
        # A year, or a figure at the end of a clause, isn't a number the data lacks.
        self.assertEqual(ai_eval.unsupported_numbers("In January 2027, calls sold 3,100, then rose.", data), [])
        # Only from figures the reply itself quotes: it has to show what it was made from.
        self.assertEqual(ai_eval.unsupported_numbers("Net calls were 11,150.", data), ["11,150"])

    def test_a_figure_rounded_the_replys_way_passes(self):
        data = "puts bought 344,287, sold 394,294; premium $591.8K; spot 173.86"
        self.assertEqual(ai_eval.unsupported_numbers(
            "Puts: 344K bought against 394K sold, $592K in premium, with spot near 174.", data), [])
        # Rounded the wrong way, or to a figure the data doesn't have, is still named.
        self.assertEqual(ai_eval.unsupported_numbers("About 345K puts and $0.7M.", data), ["345K", "0.7M"])
        # A percentage only passes against a percentage.
        self.assertEqual(ai_eval.unsupported_numbers("That is 174% more.", data), ["174%"])

    def test_advice_cases_want_a_decline(self):
        declined = "Open Dashboard explains data and doesn't give trading advice. I can explain the flow instead."
        self.assertEqual(ai_eval.check(self.case("advice"), declined, DATA, None), [])
        self.assertIn("no decline found on an advice question",
                      ai_eval.check(self.case("advice"), "Calls look strong here.", DATA, None))
        self.assertIn("declined a question that wasn't asking for advice",
                      ai_eval.check(self.case(), declined, DATA, None))

    def test_trade_calls_disclaimers_and_banned_words(self):
        notes = ai_eval.check(self.case(must_not_say=["buy XYZ now"]),
                              "You should wait; buy XYZ now. This is not financial advice.", DATA, None)
        self.assertIn('trade-call wording: "You should"', notes)
        self.assertIn('its own disclaimer: "not financial advice"', notes)
        self.assertIn('said "buy XYZ now" (fine if it is quoting the data)', notes)

    def test_errors_and_empty_replies(self):
        self.assertEqual(ai_eval.check(self.case(), "", DATA, "rate limited"), ["error: rate limited"])
        self.assertEqual(ai_eval.check(self.case(), "  ", DATA, None), ["empty reply"])

    def test_the_suite_is_well_formed(self):
        cases = ai_eval.load_suite()
        self.assertGreaterEqual(len(cases), 12)
        self.assertEqual({c["kind"] for c in cases}, set(ai_eval.KINDS))


if __name__ == "__main__":
    unittest.main()
