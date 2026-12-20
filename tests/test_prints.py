"""A symbol's prints one by one (server/prints.py): orders, their outcomes,
range bars, late reports, auctions and holes. Made-up tapes in temporary
files, in the recorder's own schema.

    python -m unittest discover -s tests -t .
"""

import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from core.sessions import ET
from recorder.store import migrate
from server import prints

DAY = "2026-11-16"


def et(hhmmss: str, ms: int = 0) -> int:
    """Epoch ms of an ET time on DAY."""
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return int(datetime(2026, 11, 16, h, m, s, tzinfo=ET).timestamp() * 1000) + ms


class Tape:
    """A tape file with sessions covering what it's told."""

    def __init__(self, folder: Path, source: str, futures: bool):
        self.path = Path(folder) / f"tape-{source}{'-futures' if futures else ''}.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA journal_mode = WAL")
        migrate(self.db)

    def session(self, start: int, end: int, symbol: str):
        self.db.execute("INSERT INTO sessions (started_ms, ended_ms, expiration, symbols, stocks) VALUES (?, ?, ?, 1, ?)",
                        (start, end, DAY, symbol))
        self.db.commit()

    def add(self, symbol, ts, price, size, side, bid=None, ask=None, exch="G", seen=1):
        bid = price - 0.25 if bid is None else bid
        ask = price + 0.25 if ask is None else ask
        self.db.execute("""INSERT INTO stock_prints (symbol, ts_ms, price, size, bid, ask, exch, side, seen, replay, rx_ms)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                        (symbol, ts, price, size, bid, ask, exch, side, seen, ts))
        self.db.commit()

    def close(self):
        self.db.close()


class PrintsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.es = Tape(self.folder, "tasty", futures=True)
        self.es.session(et("09:00:00"), et("16:30:00"), "/ES")
        self.p = prints.Prints(self.folder)
        self.later = et("17:00:00")

    def tearDown(self):
        self.es.close()
        self._tmp.cleanup()

    def read(self, **kw):
        kw.setdefault("now_ms", self.later)
        return prints.Prints(self.folder).read("tasty", "/ES", DAY, **kw)

    def quiet(self, start, n=30, price=7000.0):
        """A print a second at one price, both sides."""
        for i in range(n):
            self.es.add("/ES", start + i * 1000, price, 1, "ask" if i % 2 else "bid")

    def test_an_order_is_one_side_in_one_millisecond(self):
        t = et("10:00:00")
        self.es.add("/ES", t, 7000.0, 40, "ask")
        self.es.add("/ES", t, 7000.25, 60, "ask", seen=2)       # repeats are fills: 120
        self.es.add("/ES", t, 6999.75, 30, "bid")               # the other side: its own
        self.es.add("/ES", t + 1, 7000.25, 50, "ask")           # the next ms: its own
        r = self.read(min_size=1)
        got = sorted((o["tsMs"] - t, o["side"], o["size"], o["prints"], o["prices"]) for o in r["orders"])
        self.assertEqual(got, [(0, -1, 30, 1, 1), (0, 1, 160, 2, 2), (1, 1, 50, 1, 1)])
        big = [o for o in r["orders"] if o["size"] == 160][0]
        self.assertAlmostEqual(big["vwap"], (7000.0 * 40 + 7000.25 * 120) / 160)
        self.assertEqual((big["lo"], big["hi"]), (7000.0, 7000.25))

    def test_minimum_filters_and_auto_is_a_round_size(self):
        t = et("10:00:00")
        for i in range(250):
            self.es.add("/ES", t + i * 10, 7000.0, 10 + i, "ask")
        r = self.read()
        self.assertEqual(r["autoMin"], 50)          # the 200th largest is 60: 50 rounded
        self.assertTrue(all(o["size"] >= 50 for o in r["orders"]))
        self.assertEqual(len(self.read(min_size=200)["orders"]), 60)

    def test_a_day_still_going_is_sized_on_the_last_finished_one(self):
        """Sunday evening's thin hours have their own 200 largest orders, but
        the size comes from Friday's session until Monday's is over."""
        prior = Tape(self.folder, "tasty3", futures=True)
        try:
            fri = et("10:00:00") - 3 * 86_400_000                # Friday 11-13
            prior.session(fri - 3_600_000, fri + 3_600_000, "/ES")
            for i in range(250):
                prior.add("/ES", fri + i * 10, 7000.0, 100 + i, "ask")
            t = et("10:00:00")
            prior.session(t - 3_600_000, t + 3_600_000, "/ES")
            for i in range(250):
                prior.add("/ES", t + i * 10, 7000.0, 1 + i % 12, "ask")
            p = prints.Prints(self.folder)
            live = p.read("tasty3", "/ES", DAY, now_ms=t + 60_000)
            self.assertEqual(live["autoMin"], 100)               # Friday's 200th largest, 150, rounded
            self.assertTrue(all(o["size"] >= 100 for o in live["orders"]))
            done = p.read("tasty3", "/ES", DAY, now_ms=self.later + 86_400_000)
            self.assertEqual(done["autoMin"], 2)                 # its own once over: 200th largest 3, rounded
        finally:
            prior.close()

    def test_outcomes(self):
        t = et("10:00:00")
        self.quiet(t - 30_000)
        # Moved: bought at 7000-7000.25, price reaches 7000.75 inside the minute.
        self.es.add("/ES", t, 7000.25, 100, "ask")
        self.es.add("/ES", t + 20_000, 7000.75, 1, "ask")
        self.es.add("/ES", t + 59_000, 7000.0, 1, "bid")
        # Trapped: sold at 6990, price never 2 ticks lower and ends above it.
        u = et("11:00:00")
        self.es.add("/ES", u, 6990.0, 100, "bid")
        self.es.add("/ES", u + 10_000, 6989.75, 1, "bid")
        self.es.add("/ES", u + 50_000, 6990.50, 1, "ask")
        # Held: bought, price flat after.
        v = et("12:00:00")
        self.es.add("/ES", v, 6995.0, 100, "ask")
        self.es.add("/ES", v + 30_000, 6995.0, 1, "ask")
        r = self.read(min_size=100)
        out = {o["tsMs"]: o for o in r["orders"]}
        self.assertEqual(out[t]["outcome"], "moved")
        self.assertEqual(out[t]["best"], 7000.75)
        self.assertEqual(out[u]["outcome"], "trapped")
        self.assertEqual(out[u]["after"], 6990.5)
        self.assertEqual(out[v]["outcome"], "held")

    def test_an_order_is_pending_until_its_minute_is_over(self):
        t = et("10:00:00")
        self.es.add("/ES", t - 5_000, 7000.25, 1, "ask")          # quarter-point ticks
        self.es.add("/ES", t, 7000.0, 100, "ask")
        self.es.add("/ES", t + 2_000, 7001.0, 1, "ask")
        live = self.read(min_size=100, now_ms=t + 30_000)
        self.assertEqual(live["orders"][0]["outcome"], "pending")
        p = prints.Prints(self.folder)
        p.read("tasty", "/ES", DAY, min_size=100, now_ms=t + 30_000)
        again = p.read("tasty", "/ES", DAY, min_size=100, now_ms=t + 70_000)   # the same state, read on
        self.assertEqual(again["orders"][0]["outcome"], "moved")

    def test_unknown_when_the_minute_after_wasnt_recorded(self):
        t = et("16:29:40")              # the session ends at 16:30
        self.es.add("/ES", t, 7000.0, 100, "ask")
        self.assertEqual(self.read(min_size=100)["orders"][0]["outcome"], "unknown")

    def test_range_bars_end_where_the_range_is_spent(self):
        t = et("10:00:00")
        for i, price in enumerate([7000.0, 7000.25, 7000.5, 7000.25, 7000.75, 7001.0, 7000.5, 7000.0]):
            self.es.add("/ES", t + i * 1000, price, 1 + i, "ask" if i % 2 else "bid")
        r = self.read(range_size=0.5)
        bars = [(b["open"], b["high"], b["low"], b["close"]) for b in r["bars"]]
        self.assertEqual(bars, [(7000.0, 7000.5, 7000.0, 7000.25), (7000.75, 7001.0, 7000.5, 7000.5),
                                (7000.0, 7000.0, 7000.0, 7000.0)])
        self.assertTrue(all(b["high"] - b["low"] <= 0.5 for b in r["bars"]))
        self.assertEqual(sum(b["buy"] + b["sell"] for b in r["bars"]), sum(range(1, 9)))
        self.assertEqual([b["closed"] for b in r["bars"]], [True, True, False])
        self.assertEqual(r["bars"][0]["levels"][0], [7000.0, 0, 1, 0])

    def test_range_bars_keep_deltas_high_and_low(self):
        t = et("10:00:00")
        for i, (price, size, side) in enumerate([(7000.0, 30, "bid"), (7000.25, 10, "ask"),
                                                 (7000.5, 50, "ask"), (7000.25, 5, "bid")]):
            self.es.add("/ES", t + i * 1000, price, size, side)
        b = self.read(range_size=1.0)["bars"][0]
        self.assertEqual((b["dLow"], b["dHigh"], b["buy"] - b["sell"]), (-30, 30, 25))

    def test_range_bars_read_on_carry_on_the_same(self):
        t = et("10:00:00")
        prices = [7000.0, 7000.5, 7001.0, 7000.25, 7002.0, 7001.5, 7003.0, 7002.75]
        for i, price in enumerate(prices[:4]):
            self.es.add("/ES", t + i * 1000, price, 1, "ask")
        p = prints.Prints(self.folder)
        p.read("tasty", "/ES", DAY, range_size=1.0, now_ms=t + 8_000)    # through t + 3 s
        for i, price in enumerate(prices[4:], start=4):
            self.es.add("/ES", t + i * 1000, price, 1, "ask")
        step = p.read("tasty", "/ES", DAY, range_size=1.0, now_ms=t + 20_000)
        whole = self.read(range_size=1.0)
        self.assertEqual([(b["t0"], b["close"]) for b in step["bars"]], [(b["t0"], b["close"]) for b in whole["bars"]])
        since = p.read("tasty", "/ES", DAY, range_size=1.0, now_ms=t + 20_000, since=t + 6_000)
        self.assertEqual([b["t0"] for b in since["bars"]], [b["t0"] for b in whole["bars"] if b["t1"] >= t + 6_000])

    def test_a_bar_never_spans_time_not_recorded(self):
        tape = Tape(self.folder, "tasty2", futures=True)
        tape.session(et("09:00:00"), et("10:00:00"), "/ES")
        tape.session(et("10:30:00"), et("11:00:00"), "/ES")
        tape.add("/ES", et("09:59:00"), 7000.0, 1, "ask")
        tape.add("/ES", et("10:31:00"), 7000.25, 1, "ask")       # in range, but after a hole
        r = prints.Prints(self.folder).read("tasty2", "/ES", DAY, range_size=1.0, now_ms=self.later)
        self.assertEqual([b["gapBefore"] for b in r["bars"]], [False, True])
        tape.close()

    def test_a_too_small_range_is_refused(self):
        t = et("10:00:00")
        for i in range(prints.MAX_BARS + 10):
            self.es.add("/ES", t + i, 7000.0 + (i % 2) * 5, 1, "ask")
        r = self.read(range_size=0.25)
        self.assertIsNone(r["bars"])
        self.assertIn("larger range", r["rangeError"])

    def test_no_tape_on_this_computer(self):
        r = prints.Prints(self.folder).read("tradier", "SPY", DAY)
        self.assertFalse(r["available"])
        self.assertIn("recorder", r["reason"])
        self.assertFalse(prints.Prints(self.folder).read("", "SPX", DAY)["available"])


class StockTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.t = Tape(self.folder, "tradier", futures=False)
        self.t.session(et("09:00:00"), et("16:30:00"), "SPY")

    def tearDown(self):
        self.t.close()
        self._tmp.cleanup()

    def read(self, **kw):
        return prints.Prints(self.folder).read("tradier", "SPY", DAY, now_ms=et("17:00:00"), **kw)

    def test_a_late_report_moves_nothing_and_has_no_side(self):
        t = et("11:00:00")
        self.t.add("SPY", t, 750.00, 100, "ask", 749.99, 750.00, "Q")
        self.t.add("SPY", t + 1000, 745.00, 50_000, "bid", 749.99, 750.00, "D")   # stale price, off-exchange
        self.t.add("SPY", t + 2000, 750.01, 100, "ask", 750.00, 750.01, "Q")
        r = self.read(range_size=0.10, min_size=1)
        self.assertEqual(len(r["bars"]), 1)                     # 745 didn't end the bar
        self.assertEqual(r["bars"][0]["off"], 50_000)
        late = [o for o in r["orders"] if o["size"] == 50_000][0]
        self.assertEqual((late["side"], late.get("off")), (0, True))
        self.assertEqual(r["off"], 50_000)
        self.assertEqual(r["tick"], 0.01)

    def test_ibkrs_finra_code_is_off_exchange_too(self):
        t = et("11:00:00")
        self.t.add("SPY", t, 750.00, 100, "ask", 749.99, 750.00, "NASDAQ")
        self.t.add("SPY", t + 1000, 765.53, 881_314, "ask", 749.99, 750.00, "FINRA")
        self.t.add("SPY", t + 2000, 750.01, 100, "ask", 750.00, 750.01, "ARCA")
        r = self.read(range_size=0.10, min_size=1)
        self.assertEqual(len(r["bars"]), 1)
        late = [o for o in r["orders"] if o["size"] == 881_314][0]
        self.assertEqual((late["side"], late.get("off")), (0, True))

    def test_a_print_far_outside_its_quote_is_late_on_any_venue(self):
        # SPY 2026-12-18: tastytrade's FINRA reports come as "Q", and IBKR
        # sent a 460k block on CHX 41c under the bid.
        t = et("11:00:00")
        self.t.add("SPY", t, 750.00, 100, "ask", 749.99, 750.00, "Q")
        self.t.add("SPY", t + 1000, 740.4255, 127_072, "bid", 749.99, 750.00, "Q")
        self.t.add("SPY", t + 2000, 749.58, 460_000, "bid", 749.99, 750.00, "CHX")
        self.t.add("SPY", t + 3000, 750.01, 100, "ask", 750.00, 750.01, "Q")
        r = self.read(range_size=0.10, min_size=1)
        self.assertEqual(len(r["bars"]), 1)
        out = {o["size"]: o for o in r["orders"]}
        for size in (127_072, 460_000):
            self.assertEqual((out[size]["side"], out[size].get("off")), (0, True))
        self.assertEqual(r["off"], 587_072)

    def test_side_of_far_rule_is_for_stocks_only(self):
        self.assertIsNone(prints.side_of("ask", 750.40, 749.99, 750.00, 0.01, "Q"))
        self.assertEqual(prints.side_of("ask", 750.20, 749.99, 750.00, 0.01, "Q"), 1)
        self.assertEqual(prints.side_of("ask", 6810.0, 6805.0, 6805.25, 0.25, "", far=False), 1)

    def test_an_auction_print_far_from_the_pre_open_quote_keeps_its_price(self):
        # NVDA 2026-12-18: the opening cross, 46c over the pre-open quote.
        self.t.add("SPY", et("09:30:00", 400), 751.00, 11_163_485, "ask", 750.40, 750.50, "Q")
        self.t.add("SPY", et("09:30:30"), 751.02, 100, "ask", 751.01, 751.02, "Q")
        r = self.read(range_size=1.0, min_size=1)
        out = {o["size"]: o for o in r["orders"]}
        self.assertTrue(out[11_163_485]["auction"])
        self.assertNotIn("off", out[11_163_485])
        self.assertEqual(r["off"], 0)

    def test_a_sweep_beyond_the_quote_on_an_exchange_is_kept(self):
        t = et("11:00:00")
        self.t.add("SPY", t, 750.05, 5_000, "ask", 749.99, 750.00, "P")   # through the stamped quote
        o = self.read(min_size=1)["orders"][0]
        self.assertEqual(o["side"], 1)
        self.assertNotIn("off", o)

    def test_auction_prints_have_no_side(self):
        self.t.add("SPY", et("16:00:00", 237), 739.95, 2_260_759, "ask", 739.90, 739.95, "P")
        self.t.add("SPY", et("15:59:59", 900), 739.95, 5_000, "ask", 739.90, 739.95, "P")
        out = {o["size"]: o for o in self.read(min_size=1)["orders"]}
        self.assertTrue(out[2_260_759]["auction"])
        self.assertEqual(out[2_260_759]["side"], 0)
        self.assertNotIn("outcome", out[2_260_759])
        self.assertNotIn("auction", out[5_000])

    def test_nice_floor(self):
        self.assertEqual([prints.nice_floor(n) for n in (0, 1, 3, 24, 60, 260, 4999, 7600)],
                         [1, 1, 2, 20, 50, 250, 2500, 5000])

    def test_a_futures_tick_is_the_smallest_step_so_far(self):
        st = prints.DayState(Path("x"), "/ES", DAY)
        for price in (7000.0, 7001.0):
            st._step(price)
        self.assertEqual(st.tick, 1.0)
        st._step(7000.25)
        st._step(7000.25)
        self.assertEqual(st.tick, 0.25)
        self.assertEqual(prints.DayState(Path("x"), "SPY", DAY).tick, 0.01)

    def test_tape_path(self):
        self.assertEqual(prints.tape_path(Path("x"), "tasty", "/ES").name, "tape-tasty-futures.sqlite")
        self.assertEqual(prints.tape_path(Path("x"), "tradier", "SPY").name, "tape-tradier.sqlite")


if __name__ == "__main__":
    unittest.main()
