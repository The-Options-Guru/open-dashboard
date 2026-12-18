"""server/book.py: the order-book heatmap's columns and trades, from a book
file and a tape written as the recorders write them. Made-up data.

    python -m unittest discover -s tests -t .
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "recorder"))

from server import book  # noqa: E402
import ibkr_live  # noqa: E402
from store import Store  # noqa: E402

T0 = 1_900_000_000_000


class Columns(unittest.TestCase):
    def test_last_snapshot_per_slice_carried_while_covered(self):
        snaps = [(T0 - 5, [[1, 1]], []), (T0 + 1500, [[2, 2]], [])]
        cols = book.columns_of(snaps, [[T0 - 10_000, T0 + 4000]], T0, T0 + 4000, 4)
        self.assertEqual([c["bids"][0][0] for c in cols], [1, 2, 2, 2])

    def test_a_gap_is_empty_and_not_carried_past(self):
        snaps = [(T0, [[1, 1]], [])]
        cols = book.columns_of(snaps, [[T0, T0 + 1000], [T0 + 3000, T0 + 4000]], T0, T0 + 4000, 4)
        self.assertIsNotNone(cols[0])
        self.assertEqual(cols[1:], [None, None, None])

    def test_trades_summed_by_slice_price_side(self):
        prints = [(T0 + 10, 5.0, 3, "ask"), (T0 + 20, 5.0, 2, "near_bid"), (T0 + 30, 5.0, 1, "mid"),
                  (T0 + 2500, 5.25, 4, "bid"), (T0 + 9999, 1, 1, "ask")]
        self.assertEqual(book.trades_of(prints, T0, T0 + 4000, 4),
                         [[0, 5.0, 3, 2, 1, 3], [2, 5.25, 0, 4, 0, 1]])


class Read(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_no_book_file(self):
        out = book.read(self.dir, "/ES", T0, 60_000)
        self.assertFalse(out["available"])
        self.assertFalse(out["recorder"])

    def test_book_with_futures_trades(self):
        b = ibkr_live.BookStore(self.dir / "book-ibkr.sqlite")
        b.db.execute("INSERT INTO book_sessions (symbol, contract, started_ms, ended_ms) VALUES ('/ES','ESZ6',?,?)",
                     (T0 - 120_000, T0 + 1))
        b.db.commit()
        b.add(("/ES", T0 - 30_000, json.dumps([[6000.0, 40], [5999.75, 900]]), json.dumps([[6000.25, 35]])))
        b.close()
        s = Store(str(self.dir / "tape-tastytrade-futures.sqlite"))
        s.add_stock({"symbol": "/ES", "ts_ms": T0 - 10_000, "price": 6000.25, "size": 7, "bid": 6000.0,
                     "ask": 6000.25, "exch": "XCME", "side": "ask", "rx_ms": 0}, is_replay=False)
        s.flush(now_ms=0)
        s.close()
        out = book.read(self.dir, "/ES", T0, 60_000, columns=60, trade_source="tastytrade")
        self.assertTrue(out["available"])
        self.assertEqual(out["tick"], 0.25)
        self.assertEqual(out["columns"][-1]["bids"][1], [5999.75, 900])
        self.assertEqual(out["trades"], [[50, 6000.25, 7, 0, 0, 1]])   # 1 print
        self.assertEqual(out["tradeSource"], "tastytrade")
        self.assertEqual(book.latest_ms(self.dir, "/ES"), T0 - 30_000)
        self.assertIsNone(book.latest_ms(self.dir, "/ES", before=T0 - 40_000))

    def test_windows_go_down_to_ten_seconds(self):
        out = book.read(self.dir, "/ES", T0, 15_000)
        self.assertEqual(out["end"] - out["start"], 15_000)
        out = book.read(self.dir, "/ES", T0, 1_000)
        self.assertEqual(out["end"] - out["start"], book.MIN_WINDOW_MS)
        self.assertEqual(book.MIN_WINDOW_MS, 10_000)


if __name__ == "__main__":
    unittest.main()
