"""The expected moves fixed in place (server/open_moves.py): the daily one
from the first snapshot of the open window each day, the weekly one at the
week's last close (or the week's first open, when that close was missed).

    python -m unittest discover -s tests -t .
"""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.sessions import ET
from server import open_moves
from server.store import Store


def at(day, hh, mm):
    return datetime.fromisoformat(f"{day}T{hh:02d}:{mm:02d}:00").replace(tzinfo=ET)


def moves(spot, daily_exp="2026-11-16", weekly_exp="2026-11-20", daily=40.0, weekly=90.0):
    return {"daily": {"expiration": daily_exp, "spot": spot, "ivMove": daily, "straddle": 35.0, "iv": 0.15},
            "weekly": {"expiration": weekly_exp, "spot": spot, "ivMove": weekly, "straddle": 80.0, "iv": 0.16}}


class OpenMoves(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "db.sqlite")
        self.addCleanup(self.store.close)
        open_moves.ensure(self.store)

    def keep(self, when, m, complete=True, symbol="SPX"):
        open_moves.capture(self.store, "tradier", symbol, "SPXW", m, when, complete)

    def shown(self, when, symbol="SPX"):
        return open_moves.opening(self.store, "tradier", symbol, "SPXW", when)

    def test_the_first_snapshot_after_the_open_is_kept_and_later_ones_are_not(self):
        self.keep(at("2026-11-16", 9, 29), moves(6000))      # before the open
        self.assertIsNone(self.shown(at("2026-11-16", 9, 29))["daily"])
        self.keep(at("2026-11-16", 9, 31), moves(6010))
        self.keep(at("2026-11-16", 9, 45), moves(6050, daily=30.0))
        got = self.shown(at("2026-11-16", 14, 0))
        self.assertEqual((got["daily"]["spot"], got["daily"]["ivMove"]), (6010, 40.0))
        self.assertEqual(got["weekly"]["spot"], 6010)

    def test_none_is_taken_after_the_window(self):
        self.keep(at("2026-11-16", 10, 0), moves(6010))
        self.assertEqual(self.shown(at("2026-11-16", 14, 0)), {"daily": None, "weekly": None})

    def test_the_weekly_is_the_weeks_first_open_and_the_daily_each_days(self):
        self.keep(at("2026-11-16", 9, 31), moves(6010))                          # Monday
        self.keep(at("2026-11-17", 9, 31), moves(6100, daily_exp="2026-11-17", daily=35.0))
        tue = self.shown(at("2026-11-17", 12, 0))
        self.assertEqual(tue["daily"]["spot"], 6100)
        self.assertEqual(tue["weekly"]["spot"], 6010, "Monday's stands all week")
        fri = self.shown(at("2026-11-20", 15, 0))
        self.assertEqual(fri["weekly"]["spot"], 6010)

    def test_fridays_daily_stands_over_the_weekend_until_mondays_open(self):
        self.keep(at("2026-11-20", 9, 31), moves(6200, daily_exp="2026-11-20"))
        sun = self.shown(at("2026-11-22", 20, 0))
        self.assertEqual(sun["daily"]["spot"], 6200)
        self.assertIsNone(sun["weekly"], "the week's open weekly is over at Friday's close")
        self.keep(at("2026-11-23", 9, 32), moves(6300, daily_exp="2026-11-23", weekly_exp="2026-11-27"))
        mon = self.shown(at("2026-11-23", 10, 0))
        self.assertEqual((mon["daily"]["spot"], mon["weekly"]["spot"]), (6300, 6300))
        self.assertEqual(mon["weekly"]["basis"], "open")

    def friday(self, spot, when, nxt=95.0, this_exp="2026-11-20", next_exp="2026-11-27"):
        m = moves(spot, daily_exp=this_exp, weekly_exp=this_exp)
        m["nextWeekly"] = {"expiration": next_exp, "spot": spot, "ivMove": nxt, "straddle": 85.0, "iv": 0.17}
        self.keep(when, m)

    def test_the_weekly_is_fixed_at_fridays_close_the_last_one_before_the_bell(self):
        self.friday(6200, at("2026-11-20", 15, 40))          # before the window
        self.friday(6210, at("2026-11-20", 15, 46))
        self.friday(6220, at("2026-11-20", 15, 58), nxt=97.0)
        self.friday(6230, at("2026-11-20", 16, 5))           # after the bell
        sat = self.shown(at("2026-11-21", 12, 0))["weekly"]
        self.assertEqual((sat["spot"], sat["ivMove"], sat["expiration"], sat["basis"]),
                         (6220, 97.0, "2026-11-27", "close"))

    def test_the_close_weekly_wins_over_mondays_open_all_week(self):
        self.friday(6220, at("2026-11-20", 15, 58))
        self.keep(at("2026-11-23", 9, 32), moves(6300, daily_exp="2026-11-23", weekly_exp="2026-11-27"))
        wed = self.shown(at("2026-11-25", 12, 0))
        self.assertEqual((wed["weekly"]["spot"], wed["weekly"]["basis"]), (6220, "close"))
        self.assertEqual(wed["daily"]["spot"], 6300)

    def test_this_weeks_weekly_stands_until_fridays_close(self):
        self.keep(at("2026-11-16", 9, 31), moves(6010))
        self.friday(6220, at("2026-11-20", 15, 50))
        self.assertEqual(self.shown(at("2026-11-20", 15, 55))["weekly"]["spot"], 6010)
        self.assertEqual(self.shown(at("2026-11-20", 16, 0))["weekly"]["spot"], 6220)

    def test_only_the_weeks_last_expiration_day_takes_a_close_weekly(self):
        # Thursday: the week's weekly is Friday's, so not the week's close.
        m = moves(6100, daily_exp="2026-11-19", weekly_exp="2026-11-20")
        m["nextWeekly"] = {"expiration": "2026-11-27", "spot": 6100, "ivMove": 95.0}
        self.keep(at("2026-11-19", 15, 55), m)
        self.assertIsNone(self.shown(at("2026-11-21", 12, 0))["weekly"])
        # A background reading's (one expiration) isn't taken here either.
        self.keep(at("2026-11-20", 15, 55), dict(m, weekly={**m["weekly"], "expiration": "2026-11-20"}),
                  complete=False)
        self.assertIsNone(self.shown(at("2026-11-21", 12, 0))["weekly"])

    def test_a_holiday_friday_closes_the_week_on_thursday(self):
        # Good Friday 2027-03-26: the week's last expiration is Thursday's.
        self.friday(5900, at("2027-03-25", 15, 55), this_exp="2027-03-25", next_exp="2027-04-02")
        got = self.shown(at("2027-03-27", 12, 0))["weekly"]
        self.assertEqual((got["spot"], got["expiration"]), (5900, "2027-04-02"))

    def test_the_day_after_thanksgiving_closes_at_13(self):
        self.friday(6400, at("2026-11-27", 15, 55), this_exp="2026-11-27", next_exp="2026-12-04")
        self.assertIsNone(self.shown(at("2026-11-28", 12, 0))["weekly"], "after a 13:00 close")
        self.friday(6410, at("2026-11-27", 12, 50), this_exp="2026-11-27", next_exp="2026-12-04")
        self.assertEqual(self.shown(at("2026-11-27", 13, 0))["weekly"]["spot"], 6410)

    def test_close_minutes(self):
        from datetime import date
        self.assertEqual(open_moves.close_minute(date(2026, 11, 27)), 13 * 60)   # after Thanksgiving
        self.assertEqual(open_moves.close_minute(date(2027, 11, 26)), 13 * 60)
        self.assertEqual(open_moves.close_minute(date(2026, 12, 24)), 13 * 60)   # Thursday
        self.assertEqual(open_moves.close_minute(date(2027, 12, 24)), 16 * 60)   # a Friday: a holiday
        self.assertEqual(open_moves.close_minute(date(2026, 7, 3)), 16 * 60)     # a Friday: a holiday
        self.assertEqual(open_moves.close_minute(date(2029, 7, 3)), 13 * 60)     # Tuesday
        self.assertEqual(open_moves.close_minute(date(2026, 11, 20)), 16 * 60)

    def test_old_ranges_are_not_shown(self):
        self.keep(at("2026-11-16", 9, 31), moves(6010))
        later = self.shown(at("2026-11-25", 12, 0))
        self.assertEqual(later, {"daily": None, "weekly": None})

    def test_a_background_readings_weekly_is_not_kept(self):
        # One expiration fetched: its "weekly" is Monday's 0DTE.
        self.keep(at("2026-11-16", 9, 31), moves(6010, weekly_exp="2026-11-16"), complete=False)
        got = self.shown(at("2026-11-16", 12, 0))
        self.assertIsNotNone(got["daily"])
        self.assertIsNone(got["weekly"])

    def test_symbols_are_kept_apart_and_futures_use_the_cash_open(self):
        self.keep(at("2026-11-16", 9, 31), moves(6030), symbol="/ES")
        self.keep(at("2026-11-15", 18, 5), moves(5990), symbol="/ES")   # the futures open: not it
        self.assertIsNone(self.shown(at("2026-11-16", 12, 0))["daily"])
        self.assertEqual(self.shown(at("2026-11-16", 12, 0), symbol="/ES")["daily"]["spot"], 6030)

    def test_a_weekend_takes_none(self):
        self.keep(at("2026-11-21", 9, 31), moves(6010))
        self.assertIsNone(self.shown(at("2026-11-21", 12, 0))["daily"])


if __name__ == "__main__":
    unittest.main()
