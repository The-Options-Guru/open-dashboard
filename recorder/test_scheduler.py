"""next_window(): which recording window is current or next. Pure, no token.

    python -m unittest test_scheduler     (from inside recorder/)
"""

import unittest
from datetime import datetime

from config import ET
from scheduler import next_window

START, UNTIL = (9, 20), (16, 5)


def et(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


class NextWindow(unittest.TestCase):
    # 2026-09-23 is a Wednesday.
    def test_before_open_is_todays_window(self):
        self.assertEqual(next_window(et(2026, 9, 23, 7, 0), START, UNTIL),
                         (et(2026, 9, 23, 9, 20), et(2026, 9, 23, 16, 5)))

    def test_mid_session_is_current_window(self):
        begin, end = next_window(et(2026, 9, 23, 13, 0), START, UNTIL)
        self.assertEqual(begin, et(2026, 9, 23, 9, 20))
        self.assertEqual(end, et(2026, 9, 23, 16, 5))

    def test_at_stop_time_moves_to_tomorrow(self):
        self.assertEqual(next_window(et(2026, 9, 23, 16, 5), START, UNTIL)[0], et(2026, 9, 24, 9, 20))

    def test_friday_evening_skips_weekend(self):
        # 2026-09-25 is a Friday.
        self.assertEqual(next_window(et(2026, 9, 25, 18, 0), START, UNTIL)[0], et(2026, 9, 28, 9, 20))

    def test_sunday_goes_to_monday(self):
        self.assertEqual(next_window(et(2026, 9, 27, 12, 0), START, UNTIL)[0], et(2026, 9, 28, 9, 20))

    def test_dst_change_keeps_wall_clock(self):
        # US DST ends 2026-11-01 (Sunday); Monday's window is still 09:20 ET.
        begin, _ = next_window(et(2026, 10, 30, 17, 0), START, UNTIL)
        self.assertEqual((begin.hour, begin.minute, begin.utcoffset().total_seconds()), (9, 20, -5 * 3600))


if __name__ == "__main__":
    unittest.main()
