"""server/book_job.py: when the dashboard runs the order book recorder, with
what, and that it starts and stops a child. Made-up connections; the child
is a stand-in script, no IB Gateway.

    python -m unittest discover -s tests -t .
"""

import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from core.recording import Combo
from server import book_job as bj


class Conns:
    def __init__(self, conns: dict):
        self.conns, self.listeners = conns, []

    def describe(self):
        return {"connections": [{"id": cid, "connector": c.name} for cid, c in self.conns.items()]}

    def by_id(self, cid):
        return self.conns[cid]

    def on_change(self, fn):
        self.listeners.append(fn)


class Rec:
    def __init__(self, combos):
        self.combos, self.listeners = combos, []

    def recorded(self):
        return list(self.combos), []

    def on_change(self, fn):
        self.listeners.append(fn)


IBKR = NS(name="ibkr", _book_gateway=lambda: ("127.0.0.1", 4001, 47))
TASTY = NS(name="tastytrade")


class Plan(unittest.TestCase):
    def job(self, conns, combos=(), settings=None, allowed=None):
        return bj.BookJob(Path("."), settings or {}, Rec(list(combos)), Conns(conns),
                          Path(tempfile.mkdtemp()), allowed=allowed)

    def test_ibkr_set_up_records_the_listed_futures(self):
        args, why = self.job({"tastytrade": TASTY, "ibkr": IBKR},
                             [Combo("SPY", "SPY"), Combo("/ES", "ESW"), Combo("/NQ", "QN1"),
                              Combo("/ES", "ES")]).plan()
        self.assertEqual(why, "")
        self.assertEqual(args[:4], ["--book", "ES,NQ", "--stock-book", "SPY"])
        self.assertEqual(args[args.index("--client-id") + 1], "52")     # 47 + 5
        self.assertEqual(args[args.index("--port") + 1], "4001")
        self.assertIn("--stop-on-stdin-close", args)

    def test_no_futures_listed_records_es_and_the_listed_stocks(self):
        args, _ = self.job({"ibkr": IBKR}, [Combo("SPX", "SPXW"), Combo("QQQ", "QQQ")]).plan()
        self.assertEqual(args[:4], ["--book", "ES", "--stock-book", "QQQ"])

    def test_only_futures_listed_adds_spy(self):
        # 2026-11-25: the PC's list is /ES alone; the user wants SPY's book too.
        self.assertEqual(bj.book_symbols([Combo("/ES", "ESW")]), (["/ES"], ["SPY"]))

    def test_indexes_have_no_book(self):
        self.assertEqual(bj.book_symbols([Combo("SPX", "SPXW"), Combo("NDX", "NDXP")]), (["/ES"], ["SPY"]))

    def test_at_most_three_books_two_futures(self):
        self.assertEqual(bj.book_symbols([Combo(s, s) for s in ("/ES", "/NQ", "/RTY", "SPY", "QQQ")]),
                         (["/ES", "/NQ"], ["SPY"]))

    def test_more_lines_more_books(self):
        # IBKR: one order book per 100 market data lines, at least 3 (2026-11-30).
        combos = [Combo(s, s) for s in ("/ES", "/NQ", "/RTY", "SPY", "QQQ")]
        self.assertEqual(bj.book_symbols(combos, 5), (["/ES", "/NQ", "/RTY"], ["SPY", "QQQ"]))
        self.assertEqual(bj.book_symbols(combos, 4), (["/ES", "/NQ", "/RTY"], ["SPY"]))
        big = NS(name="ibkr", _book_gateway=lambda: ("127.0.0.1", 4001, 47), _depth_streams=lambda: 5)
        args, _ = self.job({"ibkr": big}, combos).plan()
        self.assertEqual(args[:4], ["--book", "ES,NQ,RTY", "--stock-book", "SPY,QQQ"])

    def test_off_without_ibkr_or_in_app_or_while_paused(self):
        self.assertIn("no IBKR", self.job({"tastytrade": TASTY}).plan()[1])
        self.assertIn("paused", self.job({"ibkr": IBKR}, allowed=lambda: False).plan()[1])
        self.assertIn("in_app", self.job({"ibkr": IBKR}, settings={"recorder": {"in_app": False}}).plan()[1])

    def test_frozen_command(self):
        self.assertEqual(bj.book_command(Path("x"), frozen=True)[1:], ["book"])
        self.assertTrue(bj.book_command(Path("x"), frozen=False)[-1].endswith("ibkr_live.py"))


class Child(unittest.TestCase):
    def test_starts_the_child_and_stops_it_by_closing_stdin(self):
        root = Path(tempfile.mkdtemp())
        (root / "recorder").mkdir()
        out = root / "args.txt"
        stand_in = root / "recorder" / "ibkr_live.py"
        stand_in.write_text(textwrap.dedent(f"""
            import sys
            open({str(out)!r}, "w").write(" ".join(sys.argv[1:]))
            print("book from ESZ6", flush=True)
            sys.stdin.read()
            print("stopping: the dashboard asked", flush=True)
        """), encoding="utf-8")
        job = bj.BookJob(root, {}, Rec([Combo("/ES", "ESW")]), Conns({"ibkr": IBKR}), root / "logs")
        orig = bj.book_command
        bj.book_command = lambda r, frozen=None: [sys.executable, "-u", str(r / "recorder" / "ibkr_live.py")]
        try:
            job.start()
            for _ in range(100):
                if any("book from" in line for line in job.lines):
                    break
                time.sleep(0.05)
            self.assertTrue(job.status()["running"])
            self.assertIn("--book ES --stock-book SPY", out.read_text())
            job.stop()
        finally:
            bj.book_command = orig
        self.assertFalse(job.status()["running"])
        self.assertTrue(any("stopping: the dashboard asked" in line for line in job.lines))
        self.assertTrue(list((root / "logs").glob("*.log")))


if __name__ == "__main__":
    unittest.main()
