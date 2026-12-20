"""recorder/ibkr_live.py's pieces that need no IB Gateway: book rows, trade
events, error naming and the book file. Made-up values.

    python -m unittest discover -s recorder      (from the repo root)
"""

import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace as NS

import ibkr_live as L
from classify import stock_row


def lv(price, size):
    return NS(price=price, size=size, marketMaker="")


class BookRows(unittest.TestCase):
    def test_bids_high_first_asks_low_first_and_junk_dropped(self):
        row = L.book_row("/ES", 5, [lv(100.0, 3), lv(100.25, 7), lv(99.75, 0), lv(float("nan"), 2)],
                         [lv(100.75, 4), lv(100.5, 9), lv(-1, 5)])
        self.assertEqual(row[:2], ("/ES", 5))
        self.assertEqual(json.loads(row[2]), [[100.25, 7], [100.0, 3]])
        self.assertEqual(json.loads(row[3]), [[100.5, 9], [100.75, 4]])

    def test_an_unchanged_book_gives_the_same_row(self):
        a = L.book_row("/ES", 1, [lv(1.0, 2)], [lv(1.25, 3)])
        b = L.book_row("/ES", 2, [lv(1.0, 2.0)], [lv(1.25, 3)])
        self.assertEqual(a[2:], b[2:])


class Depth(unittest.TestCase):
    INS, UPD, DEL = 0, 1, 2

    def test_insert_pushes_down_and_delete_closes_the_gap(self):
        side = []
        for pos, price in enumerate([100.0, 99.75, 99.5]):
            L.apply_depth(side, self.INS, pos, price, 10 + pos)
        # A new best bid: everything below moves down a row.
        L.apply_depth(side, self.INS, 0, 100.25, 4)
        self.assertEqual([p for p, _ in side], [100.25, 100.0, 99.75, 99.5])
        # The old best is taken out: the rows below move up.
        L.apply_depth(side, self.DEL, 1, 0, 0)
        self.assertEqual([p for p, _ in side], [100.25, 99.75, 99.5])
        L.apply_depth(side, self.UPD, 0, 100.25, 9)
        self.assertEqual(side[0], [100.25, 9])
        self.assertEqual(len({p for p, _ in side}), len(side))

    def test_rows_past_the_limit_fall_off_and_bad_positions_are_harmless(self):
        side = [[float(100 - i), 1] for i in range(3)]
        L.apply_depth(side, self.INS, 0, 101.0, 1, max_rows=3)
        self.assertEqual([p for p, _ in side], [101.0, 100.0, 99.0])
        L.apply_depth(side, self.DEL, 7, 0, 0)
        L.apply_depth(side, self.UPD, -1, 5.0, 5)
        self.assertEqual(len(side), 3)
        L.apply_depth(side, self.UPD, 3, 98.0, 2)
        self.assertEqual(side[-1], [98.0, 2])

    def test_book_row_takes_pairs(self):
        row = L.book_row("/ES", 1, [[100.0, 2], [100.25, 3]], [[100.5, 1]])
        self.assertEqual(json.loads(row[2]), [[100.25, 3], [100.0, 2]])

    def test_one_row_per_price_sizes_added(self):
        # Smart depth: IEX and ARCA each with a row at 600.00.
        row = L.book_row("SPY", 1, [[600.0, 100], [600.0, 300], [599.99, 5]], [[600.01, 2], [600.01, 1]])
        self.assertEqual(json.loads(row[2]), [[600.0, 400], [599.99, 5]])
        self.assertEqual(json.loads(row[3]), [[600.01, 3]])

    def test_stock_book_args(self):
        a = L.parse_args(["--stock-book", "spy,qqq", "--data-dir", tempfile.mkdtemp()])
        self.assertEqual((a.book, a.stock_book), ([], ["SPY", "QQQ"]))
        live = L.Live(a)      # stocks alone still open the book file
        try:
            self.assertIsNotNone(live.books)
        finally:
            live.close()

    def test_a_resent_book_on_top_of_the_old_one_is_crossed(self):
        # 2026-11-25: after IB Gateway got its IBKR link back, IBKR sent the
        # book again as inserts on top of the old rows (20 levels, not 10).
        bids, asks = [], []
        for i in range(3):
            L.apply_depth(bids, self.INS, i, 7160.5 - i * 0.25, 5)
            L.apply_depth(asks, self.INS, i, 7160.75 + i * 0.25, 5)
        self.assertFalse(L.crossed(bids, asks))
        for i in range(3):      # the market moved 4 points down meanwhile
            L.apply_depth(bids, self.INS, i, 7156.5 - i * 0.25, 5)
            L.apply_depth(asks, self.INS, i, 7156.75 + i * 0.25, 5)
        self.assertTrue(L.crossed(bids, asks))
        self.assertFalse(L.crossed([], asks))
        self.assertFalse(L.crossed([[100.0, 1]], [[100.25, 1]]))
        self.assertTrue(L.crossed([[100.25, 1]], [[100.25, 1]]))


class GatewayLink(unittest.TestCase):
    def test_lost_or_restored_link_starts_the_connection_over(self):
        live = L.Live(L.parse_args(["--book", "es", "--data-dir", tempfile.mkdtemp()]))
        try:
            live.on_error(-1, 2104, "Market data farm connection is OK")
            self.assertIsNone(live.restart)
            for code in (1100, 1102, 1102):     # every time, not once per connection
                live.restart = None
                live.on_error(-1, code, "Connectivity between IBKR and Trader Workstation has been lost.")
                self.assertIn(str(code), live.restart)
        finally:
            live.books.close()


class Trades(unittest.TestCase):
    def test_event_classifies_against_the_quote(self):
        ev = L.trade_event("NVDA", NS(price=150.02, size=200.0, exchange="NASDAQ"), 150.0, 150.02, 1000)
        self.assertEqual(stock_row(ev, 1000)["side"], "ask")
        self.assertEqual((ev["size"], ev["exch"], ev["ts_ms"]), (200, "NASDAQ", 1000))

    def test_finra_is_d_and_bad_quotes_are_none(self):
        ev = L.trade_event("NVDA", NS(price=150.0, size=5, exchange="FINRA"), float("nan"), 0, 1)
        self.assertEqual((ev["exch"], ev["bid"], ev["ask"]), ("D", None, None))
        self.assertEqual(stock_row(ev, 1)["side"], "none")

    def test_empty_ticks_are_dropped(self):
        self.assertEqual(L.trade_event("NVDA", NS(price=150.0, size=5, exchange="FINRA", specialConditions="4 W"),
                                       150.0, 150.02, 1)["cond"], "4 W")
        self.assertNotIn("cond", L.trade_event("NVDA", NS(price=150.0, size=5, exchange="NASDAQ",
                                                          specialConditions=""), 150.0, 150.02, 1))
        self.assertIsNone(L.trade_event("X", NS(price=-1, size=0, exchange=""), 1, 2, 1))
        self.assertIsNone(L.trade_event("X", NS(price=None, size=3, exchange=""), 1, 2, 1))


class Naming(unittest.TestCase):
    def test_contract_symbol(self):
        self.assertEqual(L.contract_symbol(NS(symbol="ES", secType="FUT")), "/ES")
        self.assertEqual(L.contract_symbol(NS(symbol="ES", secType="CONTFUT")), "/ES")
        self.assertEqual(L.contract_symbol(NS(symbol="NVDA", secType="STK")), "NVDA")
        self.assertEqual(L.contract_symbol(None), "")

    def test_args(self):
        a = L.parse_args(["--book", "es,/nq", "--tape", "nvda", "--data-dir", tempfile.mkdtemp()])
        self.assertEqual((a.book, a.tape), (["/ES", "/NQ"], ["NVDA"]))
        with self.assertRaises(SystemExit):
            L.parse_args(["--data-dir", "x"])


class BookFile(unittest.TestCase):
    def test_write_touch_prune(self):
        path = os.path.join(tempfile.mkdtemp(), "book-ibkr.sqlite")
        b = L.BookStore(path)
        sid = b.start("/ES", "ESZ6")
        now = int(time.time() * 1000)
        b.add(L.book_row("/ES", now - 20 * 86_400_000, [lv(1, 1)], []))
        b.add(L.book_row("/ES", now, [lv(1, 1)], [lv(1.25, 2)]))
        self.assertEqual(b.flush(), 2)
        b.touch([sid])
        b.prune(now)
        self.assertEqual(b.db.execute("SELECT COUNT(*) FROM book").fetchone()[0], 1)
        self.assertEqual(b.db.execute("SELECT contract FROM book_sessions").fetchone()[0], "ESZ6")
        b.close()


if __name__ == "__main__":
    unittest.main()
