"""The Flow tab's order-flow and order-book AI parts (core/ai/orderflow.py,
core/ai/orderbook.py, modules/flow/api.py make_ai_parts): what the text
says, read from a store, a tape file and a book file written as the
recorders write them. Made-up data, temporary files.

    python -m unittest discover -s tests -t .
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "recorder"))

from core import ai  # noqa: E402
from core.sessions import ET  # noqa: E402
from modules.flow import api as flow_api  # noqa: E402
from server.store import Store  # noqa: E402
from tests.test_flow_stock import put  # noqa: E402
import ibkr_live  # noqa: E402
from store import Store as TapeStore  # noqa: E402

DAY = "2026-01-15"                      # a Thursday; winter, so 10:00 ET is 15:00 UTC
MIN = 60_000


def utc(hhmm: str, sec: int = 0) -> int:
    return int(datetime.fromisoformat(f"{DAY}T{hhmm}:{sec:02d}").replace(tzinfo=timezone.utc).timestamp() * 1000)


class Conns:
    def serving(self, capability, symbol=None):
        return "ibkr"


class OrderFlowText(unittest.TestCase):
    def minutes(self):
        # [price, ask, near_ask, mid, near_bid, bid, none]
        return [
            {"minuteMs": utc("15:00"), "levels": [[731.00, 100, 0, 10, 0, 300, 0]], "prints": 3, "last": 731.0},
            {"minuteMs": utc("15:01"), "levels": [[731.05, 500, 100, 0, 0, 50, 0],
                                                  [731.10, 900, 0, 0, 0, 0, 0]], "prints": 4, "last": 731.1},
            {"minuteMs": utc("16:20"), "levels": [[731.20, 0, 0, 0, 200, 100, 40]], "prints": 2, "last": 731.2},
        ]

    def test_totals_delta_blocks_prices_and_source(self):
        text = ai.context_from_order_flow("SPY", DAY, "ibkr", self.minutes(), None,
                                          {"date": "2026-01-14", "volume": 90_000})
        self.assertIn("Order flow: SPY's own shares, from ibkr, session 2026-01-15. IBKR's tick-by-tick tape", text)
        self.assertIn("Recorded 10:00 to 11:21 ET, 3 minutes with prints.", text)
        # Bought 100+500+100+900 = 1,600; sold 300+50+200+100 = 650; other 50.
        self.assertIn("Session: 2,300 shares traded; bought 1,600 (70%), sold 650 (28%), at mid or unknown 50. "
                      "Delta +950.", text)
        self.assertIn("Price: first 731.00, low 731.00, high 731.20, last 731.20.", text)
        self.assertIn("Session before (2026-01-14): 90,000 shares traded in all", text)
        self.assertIn("Running delta: highest +1,250 at 10:01, lowest -200 at 10:00, ending +950.", text)
        self.assertIn("Last 30 minutes recorded (10:51-11:21): 340 shares, bought 0, sold 300, delta -300", text)
        self.assertIn("- 10:00: 1,960, delta +1,250, 731.10", text)
        self.assertIn("- 11:00: 340, delta -300, 731.20", text)
        self.assertIn("- 731.10: 900, bought 900, sold 0, delta +900", text)
        self.assertIn("Large orders: not available on this computer (not read).", text)

    def test_large_orders_largest_in_time_order_with_outcome(self):
        orders = {"available": True, "min": 500, "orders": [
            {"tsMs": utc("15:01", 5), "side": 1, "size": 900, "vwap": 731.1, "lo": 731.1, "hi": 731.1,
             "prints": 3, "outcome": "moved"},
            {"tsMs": utc("15:00", 9), "side": -1, "size": 600, "vwap": 731.0, "lo": 730.98, "hi": 731.0,
             "prints": 1, "outcome": "trapped"},
            {"tsMs": utc("15:59", 59), "side": 0, "size": 5_000, "vwap": 731.2, "lo": 731.2, "hi": 731.2,
             "prints": 1, "auction": True}]}
        text = ai.context_from_order_flow("SPY", DAY, "tradier", self.minutes(), orders,
                                          detail=ai.STANDARD)
        self.assertIn("Tradier's tape: about nine in ten of the shares", text)
        self.assertIn("at least 500 shares: 3 this session; the 3 largest", text)
        lines = text.splitlines()
        i = lines.index(next(x for x in lines if x.startswith("Large orders")))
        self.assertEqual(lines[i + 1:], [
            "- 10:00:09 sold 600 shares at 731.00 (730.98-731.00, 1 print): price then went against it "
            "(those traders were losing a minute later)",
            "- 10:01:05 bought 900 shares at 731.10 (3 prints): price then moved its way",
            "- 10:59:59 5,000 shares at 731.20: an auction cross, no side (1 print)"])

    def test_no_source_and_no_prints(self):
        self.assertIn("An index doesn't trade", ai.context_from_order_flow("SPX", None, None, []))
        self.assertEqual(ai.context_from_order_flow("/ES", DAY, "ibkr", []),
                         "Order flow: no prints of /ES were recorded on 2026-01-15 (ibkr).")

    def test_a_future_is_contracts_and_no_source_note(self):
        text = ai.context_from_order_flow("/ES", DAY, "tastytrade", self.minutes())
        self.assertIn("/ES's own contracts, from tastytrade, session 2026-01-15.\n", text)


class OrderBookText(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        b = ibkr_live.BookStore(self.dir / "book-ibkr.sqlite")
        b.db.execute("INSERT INTO book_sessions (symbol, contract, started_ms, ended_ms) VALUES ('/ES','ESH6',?,?)",
                     (utc("15:00"), utc("15:31")))
        b.db.commit()
        for i in range(31):
            wall = 900 if i < 20 else 0          # a 900-lot bid that left after 20 minutes
            bids = [[6000.0, 40], [5999.75, 60]] + ([[5999.5, wall]] if wall else [])
            asks = [[6000.25, 35], [6000.5, 300]]
            b.add(("/ES", utc("15:00") + i * MIN + 500, json.dumps(bids), json.dumps(asks)))
        b.close()

    def read(self, now_ms=None):
        latest = flow_api.book.latest_ms(self.dir, "/ES")
        data = flow_api.book.read(self.dir, "/ES", latest + 1, ai.BOOK_WINDOW_MS, ai.BOOK_COLUMNS)
        return ai.context_from_book("/ES", data, latest, now_ms or latest + 1000)

    def test_the_book_now_its_half_hour_and_what_left(self):
        text = self.read()
        self.assertIn("CME's book for the front month", text)
        self.assertIn("Newest snapshot 10:30:00 ET.", text)
        self.assertIn("Best bid 6,000.00 x 40, best ask 6,000.25 x 35, spread 0.25.", text)
        self.assertIn("Bids, best first: 6,000.00 x 40; 5,999.75 x 60.", text)
        self.assertIn("Size resting: bids 100, asks 335 (bid share 23%).", text)
        self.assertIn("- bid 5,999.50: 900, 19, not among the levels shown now", text)
        self.assertIn("- ask 6,000.50: 300, 30, 300 now", text)
        self.assertIn(": 1,000, 335, 75%, 6,000.00/6,000.25", text)   # while the wall stood

    def test_an_old_book_says_it_isnt_live(self):
        latest = flow_api.book.latest_ms(self.dir, "/ES")
        self.assertIn("10 minutes old: the book isn't live now", self.read(latest + 10 * MIN))

    def test_no_book_here_or_for_this_symbol(self):
        self.assertIn("none is recorded on this computer", ai.context_from_book("/ES", {"recorder": False}, None, 0))
        self.assertIn("none recorded for SPX", ai.context_from_book("SPX", {"recorder": True}, None, 0))


class Parts(unittest.TestCase):
    """The Flow tab's parts, end to end: its store's minutes, the tape
    file's large orders, the book file."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.store = Store(self.folder / "db.sqlite")
        self.addCleanup(self.store.close)
        put(self.store, "ibkr", "SPY", utc("15:00"), [[731.0, 1000, 0, 0, 0, 10, 0]], last=731.0)
        tape = TapeStore(str(self.folder / "tape-ibkr.sqlite"))
        for i in range(5):    # one 1,000-share order, five prints in one millisecond
            tape.add_stock({"symbol": "SPY", "ts_ms": utc("15:00", 10), "price": 731.0, "size": 200,
                            "bid": 730.99, "ask": 731.0, "exch": "ARCA", "side": "ask", "rx_ms": 0}, False)
        tape.add_stock({"symbol": "SPY", "ts_ms": utc("15:00", 30), "price": 730.99, "size": 10,
                        "bid": 730.99, "ask": 731.0, "exch": "ARCA", "side": "bid", "rx_ms": 0}, False)
        tape.flush(final=True, now_ms=0)
        tape.db.close()
        clock = mock.patch.object(flow_api, "now_et", return_value=datetime(2026, 1, 15, 10, 45, tzinfo=ET))
        clock.start()
        self.addCleanup(clock.stop)
        parts = flow_api.make_ai_parts(NS(store=self.store, connections=Conns()), tape_folder=self.folder)
        self.parts = {p.name: p for p in parts}

    def ask(self, name, symbol):
        return self.parts[name].build(ai.Ask(symbol=symbol, root=symbol, expiration="2026-01-16"))

    def test_order_flow_reads_the_minutes_and_the_tapes_orders(self):
        text = self.ask("order_flow", "SPY")
        self.assertIn("SPY's own shares, from ibkr, session 2026-01-15", text)
        self.assertIn("bought 1,000 (99%), sold 10", text)
        self.assertIn("Recorded 10:00 to 10:01 ET, 1 minute with prints.", text)
        self.assertIn("- 10:00:10 bought 1,000 shares at 731.00 (1 print)", text)   # repeats are one print

    def test_order_book_without_a_book_file(self):
        self.assertIn("none is recorded on this computer", self.ask("order_book", "/ES"))

    def test_both_on_the_tabs_ask_box_with_their_rules(self):
        for name in ("order_flow", "order_book"):
            p = self.parts[name]
            self.assertTrue(p.ask and p.default and p.starters)
            self.assertEqual(p.rules, ai.PART_RULES[name])


if __name__ == "__main__":
    unittest.main()
