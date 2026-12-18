"""A symbol's own prints (server/tape.py stock_flow): which connection's are
read, and the earlier day the order-flow card sizes its bias shift on.
Made-up data, temporary files.

    python -m unittest discover -s tests -t .
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from server import tape
from server.store import Store

MIN = 60_000


def at(day, hhmm="14:30"):
    """Epoch ms of `hhmm` UTC on `day` (14:30 UTC is 09:30 ET in summer)."""
    return int(datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=timezone.utc).timestamp() * 1000)


def put(store, source, symbol, minute_ms, levels, last=None):
    prints = sum(1 for r in levels if sum(r[1:]))
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO stock_flow VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (source, symbol, minute_ms, json.dumps(levels), prints, last, minute_ms))


class StockTape(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "db.sqlite")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_source_is_one_holding_the_symbols_own_prints(self):
        """SPY's shares from Tradier and /ES's contracts from tastytrade:
        each is read from the connection that has it, whichever serves the
        trade stream, and whatever its options' tape came from."""
        put(self.store, "tradier", "SPY", at("2026-11-16"), [[750.0, 10, 0, 0, 0, 5, 0]])
        put(self.store, "tastytrade", "/ES", at("2026-11-16"), [[7440.0, 3, 0, 0, 0, 1, 0]])
        self.assertEqual(tape.choose_stock_source(self.store, "SPY", None, "tastytrade"), ("tradier", ["tradier"]))
        self.assertEqual(tape.choose_stock_source(self.store, "/ES", None, "tradier"),
                         ("tastytrade", ["tastytrade"]))

    def test_preferred_wins_when_it_has_prints_and_asked_wins_over_it(self):
        put(self.store, "tradier", "SPY", at("2026-11-16"), [[750.0, 10, 0, 0, 0, 5, 0]])
        put(self.store, "ibkr", "SPY", at("2026-11-16", "15:00"), [[750.0, 1, 0, 0, 0, 1, 0]])
        self.assertEqual(tape.stock_sources(self.store, "SPY"), ["ibkr", "tradier"])   # newest first
        self.assertEqual(tape.choose_stock_source(self.store, "SPY", None, "tradier")[0], "tradier")
        self.assertEqual(tape.choose_stock_source(self.store, "SPY", None, None)[0], "ibkr")
        self.assertEqual(tape.choose_stock_source(self.store, "SPY", "tradier", "ibkr")[0], "tradier")
        self.assertEqual(tape.choose_stock_source(self.store, "SPY", "not a source!", "ibkr")[0], "ibkr")

    def test_no_prints_anywhere(self):
        self.assertEqual(tape.choose_stock_source(self.store, "SPX", None, "tradier"), ("tradier", []))
        self.assertEqual(tape.choose_stock_source(self.store, "SPX", None, None), ("", []))
        self.assertIsNone(tape.read_stock_prior(self.store, "tradier", "SPX", "2026-11-16"))

    def test_prior_is_the_newest_earlier_day_and_all_its_volume(self):
        # Thursday and Friday, then Monday (the day asked about).
        put(self.store, "tradier", "SPY", at("2026-11-12"), [[740.0, 1, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-13"), [[745.0, 10, 2, 3, 4, 5, 6], [745.01, 100, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-13", "15:00"), [[746.0, 0, 0, 0, 0, 70, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-16"), [[750.0, 999, 0, 0, 0, 0, 0]])
        put(self.store, "other", "SPY", at("2026-11-13"), [[745.0, 5000, 0, 0, 0, 0, 0]])   # another source: not counted
        self.assertEqual(tape.read_stock_prior(self.store, "tradier", "SPY", "2026-11-16"),
                         {"date": "2026-11-13", "volume": 200})
        self.assertEqual(tape.read_stock_prior(self.store, "tradier", "SPY", "2026-11-13"),
                         {"date": "2026-11-12", "volume": 1})
        self.assertIsNone(tape.read_stock_prior(self.store, "tradier", "SPY", "2026-11-12"))

    def test_prior_skips_a_day_that_only_recorded_silence(self):
        put(self.store, "tradier", "SPY", at("2026-11-12"), [[740.0, 7, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-13"), [])
        self.assertEqual(tape.read_stock_prior(self.store, "tradier", "SPY", "2026-11-16"),
                         {"date": "2026-11-12", "volume": 7})

    def test_earlier_days_skip_days_without_prints_and_run_oldest_first(self):
        put(self.store, "tradier", "SPY", at("2026-11-11"), [[735.0, 1, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-12"), [[740.0, 2, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-12", "15:00"), [[741.0, 3, 0, 0, 0, 0, 0]])
        put(self.store, "tradier", "SPY", at("2026-11-13"), [])                       # silence only
        put(self.store, "tradier", "SPY", at("2026-11-16"), [[750.0, 9, 0, 0, 0, 0, 0]])
        r = tape.read_stock_earlier(self.store, "tradier", "SPY", "2026-11-16", 2)
        self.assertEqual(r["days"], ["2026-11-11", "2026-11-12"])
        self.assertEqual([m["minuteMs"] for m in r["minutes"]],
                         [at("2026-11-11"), at("2026-11-12"), at("2026-11-12", "15:00")])
        self.assertEqual(tape.read_stock_earlier(self.store, "tradier", "SPY", "2026-11-16", 5)["days"],
                         ["2026-11-11", "2026-11-12"])          # only what there is
        self.assertEqual(tape.read_stock_earlier(self.store, "tradier", "SPY", "2026-11-16", 0),
                         {"days": [], "minutes": []})

    def test_a_futures_prior_day_is_its_session(self):
        """Sunday 23:30 UTC (18:30 ET) is Monday's session, and Monday
        15:00 UTC the same one; Friday's session is the one before."""
        put(self.store, "tastytrade", "/ES", at("2026-11-13", "15:00"), [[7500.0, 4, 0, 0, 0, 0, 0]])
        put(self.store, "tastytrade", "/ES", at("2026-11-15", "23:30"), [[7440.0, 30, 0, 0, 0, 0, 0]])
        put(self.store, "tastytrade", "/ES", at("2026-11-16", "15:00"), [[7445.0, 0, 0, 0, 0, 12, 0]])
        put(self.store, "tastytrade", "/ES", at("2026-11-16", "23:30"), [[7450.0, 1, 0, 0, 0, 0, 0]])   # Tuesday's
        self.assertEqual(tape.read_stock_prior(self.store, "tastytrade", "/ES", "2026-11-17"),
                         {"date": "2026-11-16", "volume": 42})
        self.assertEqual(tape.read_stock_prior(self.store, "tastytrade", "/ES", "2026-11-16"),
                         {"date": "2026-11-13", "volume": 4})
        day = tape.read_stock_minutes(self.store, "tastytrade", "/ES", "2026-11-16", 0)
        self.assertEqual([m["minuteMs"] for m in day], [at("2026-11-15", "23:30"), at("2026-11-16", "15:00")])


class StockLevelCap(unittest.TestCase):
    """A stock minute is a row per traded cent: a fast move passes 1,000
    (NVDA 2026-11-23 08:55 ET, 1,271), which option strikes never do."""

    def test_a_wide_stock_minute_passes_and_strikes_keep_their_cap(self):
        rows = [[100 + i / 100, 1, 0, 0, 0, 0, 0] for i in range(1271)]
        tape._check_rows(rows, "levels", tape.STOCK_ROW_LEN, limit=tape.MAX_STOCK_LEVELS_PER_MINUTE)
        with self.assertRaises(tape.Invalid):
            tape._check_rows(rows + rows * 8, "levels", tape.STOCK_ROW_LEN, limit=tape.MAX_STOCK_LEVELS_PER_MINUTE)
        with self.assertRaises(tape.Invalid):
            tape._check_rows([[r[0]] + [0] * (tape.FLOW_ROW_LEN - 1) for r in rows], "strikes")


if __name__ == "__main__":
    unittest.main()
