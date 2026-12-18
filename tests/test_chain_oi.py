"""The Chain tab's open interest change (server/chain_oi.py): figures kept
per expiration, a new settlement told by the figures changing, not the clock.

    python -m unittest discover -s tests -t .
"""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from connectors import ConnectorError, Connections
from core.recording import Combo
from core.sessions import ET
from server import chain_oi
from server.store import Store

EXP = "2030-01-18"
H = 3_600_000


def ms(day, hour, minute=0):
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").replace(tzinfo=ET).timestamp() * 1000)


def c(strike, right, oi):
    return {"strike": strike, "right": right, "open_interest": oi}


class WithStore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "t.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()


class ChainOI(WithStore):

    def see(self, contracts, at, exp=EXP, source="tradier"):
        return chain_oi.observe(self.store, source, "SPX", "SPXW", exp, contracts, at)

    def test_a_new_settlement_is_the_figures_changing(self):
        fri = [c(100.0, "call", 50), c(100.0, "put", 7)]
        self.assertIsNone(self.see(fri, ms("2030-01-11", 10)))
        # Sunday evening and Monday before the update: the same figures, nothing to set them against.
        self.assertIsNone(self.see(fri, ms("2030-01-13", 20)))
        self.assertIsNone(self.see(fri, ms("2030-01-14", 5)))
        mon = [c(100.0, "call", 80), c(100.0, "put", 7), c(105.0, "call", 3)]
        got = self.see(mon, ms("2030-01-14", 7, 30))
        self.assertEqual((got["prevSeenMs"], got["curSeenMs"]), (ms("2030-01-11", 10), ms("2030-01-14", 7, 30)))
        self.assertEqual([chain_oi.change(x, got) for x in mon], [30, 0, None])   # 105 listed since
        # Later fetches the same day keep the pair.
        self.assertEqual(self.see(mon, ms("2030-01-14", 15)), got)

    def test_earlier_figures_read_without_keeping_anything(self):
        # What another computer showing this one's recordings is sent (server/remote.py).
        self.assertIsNone(chain_oi.earlier_figures(self.store, "SPX", "SPXW", EXP))
        self.see([c(100.0, "call", 50)], ms("2030-01-11", 10), source="schwab")
        self.assertIsNone(chain_oi.earlier_figures(self.store, "SPX", "SPXW", EXP))   # no settlement change yet
        got = self.see([c(100.0, "call", 80)], ms("2030-01-14", 7), source="schwab")
        self.assertEqual(chain_oi.earlier_figures(self.store, "SPX", "SPXW", EXP), got)
        # Whichever connection saw the newest settlement.
        self.see([c(100.0, "call", 60)], ms("2030-01-12", 10))
        newer = self.see([c(100.0, "call", 90)], ms("2030-01-15", 7))
        self.assertEqual(chain_oi.earlier_figures(self.store, "SPX", "SPXW", EXP), newer)
        self.assertIsNone(chain_oi.earlier_figures(self.store, "SPX", "SPX", EXP))

    def test_a_settlement_arriving_over_a_few_fetches_is_one(self):
        self.see([c(100.0, "call", 50), c(110.0, "call", 5)], ms("2030-01-11", 10))
        self.see([c(100.0, "call", 60), c(110.0, "call", 5)], ms("2030-01-14", 7))
        got = self.see([c(100.0, "call", 60), c(110.0, "call", 9)], ms("2030-01-14", 7, 20))
        self.assertEqual(got["prev"], {"C100": 50, "C110": 5})
        self.assertEqual(got["curSeenMs"], ms("2030-01-14", 7))
        # The next morning's is a new one.
        got = self.see([c(100.0, "call", 61), c(110.0, "call", 9)], ms("2030-01-15", 7))
        self.assertEqual(got["prev"], {"C100": 60, "C110": 9})

    def test_a_futures_evening_settlement_revised_the_next_morning_is_one(self):
        # tastytrade's /ES, 2026-11-02/03: Monday's figures at 22:12 ET, a
        # small revision at 10:07 the next morning, Tuesday's at 22:12.
        see = lambda oi, at: chain_oi.observe(self.store, "tastytrade", "/ES", "ESW", EXP, oi, at)  # noqa: E731
        see([c(6550.0, "put", 1000), c(7600.0, "call", 200)], ms("2030-01-13", 18))
        see([c(6550.0, "put", 43049), c(7600.0, "call", 340)], ms("2030-01-14", 22, 12))
        got = see([c(6550.0, "put", 42949), c(7600.0, "call", 340)], ms("2030-01-15", 10, 7))
        self.assertEqual(got["prev"], {"P6550": 1000, "C7600": 200})
        self.assertEqual(got["curSeenMs"], ms("2030-01-14", 22, 12))
        got = see([c(6550.0, "put", 40000), c(7600.0, "call", 340)], ms("2030-01-15", 22, 12))
        self.assertEqual(got["prev"], {"P6550": 42949, "C7600": 340})

    def es(self, put, at, revised=0):
        """/ES with 200 contracts: P6550 at `put`, the first `revised` others moved by one."""
        oi = [c(6550.0, "put", put)] + [c(7000.0 + i, "call", 100 + (i < revised)) for i in range(199)]
        return chain_oi.observe(self.store, "tastytrade", "/ES", "ESW", EXP, oi, at)

    def test_a_futures_evening_settlement_after_a_morning_first_look_is_new(self):
        # The app opened Tuesday morning on Monday's figures; Tuesday's came
        # at 21:28 that evening, 13 hours on (2026-11-03).
        self.es(1000, ms("2030-01-15", 8), revised=0)
        got = self.es(2000, ms("2030-01-15", 21, 28), revised=50)
        self.assertEqual(got["prev"]["P6550"], 1000)
        self.assertEqual(got["curSeenMs"], ms("2030-01-15", 21, 28))
        # Wednesday morning's revision of them is the same settlement.
        got = self.es(1990, ms("2030-01-16", 10, 7), revised=50)
        self.assertEqual((got["prev"]["P6550"], got["curSeenMs"]), (1000, ms("2030-01-15", 21, 28)))

    def test_a_futures_revision_after_a_weekend_is_not_a_settlement(self):
        # Friday's figures that evening (Saturday's session date), revised Monday morning.
        self.es(1000, ms("2030-01-10", 22))
        self.es(2000, ms("2030-01-11", 21, 30), revised=50)
        got = self.es(1995, ms("2030-01-14", 10), revised=50)
        self.assertEqual((got["prev"]["P6550"], got["curSeenMs"]), (1000, ms("2030-01-11", 21, 30)))

    def test_a_futures_settlement_kept_out_of_step_comes_right(self):
        # 0.8.72 took 11-03's 10:07 revision for a settlement and 0.8.73
        # folded that evening's figures into it: the next morning's revision
        # is no settlement, and the next evening's is.
        self.es(1000, ms("2030-01-14", 22, 12))
        self.es(2000, ms("2030-01-15", 21, 28), revised=50)
        # As the old rule left it: the evening's figures dated 11:04.
        with self.store.transaction() as db:
            db.execute("UPDATE chain_oi SET cur_seen_ms = ?", (ms("2030-01-15", 11, 4),))
        got = self.es(1990, ms("2030-01-16", 10, 7), revised=50)
        self.assertEqual(got["curSeenMs"], ms("2030-01-15", 11, 4))
        got = self.es(3000, ms("2030-01-16", 21, 30), revised=120)
        self.assertEqual((got["prev"]["P6550"], got["curSeenMs"]), (1990, ms("2030-01-16", 21, 30)))

    def test_a_stocks_morning_settlement_after_an_evening_first_look_is_new(self):
        # The app opened Monday evening (the overnight recording) sees
        # Monday morning's figures; Tuesday morning's are a new settlement.
        self.see([c(100.0, "call", 50)], ms("2030-01-11", 10))
        self.see([c(100.0, "call", 60)], ms("2030-01-14", 20))
        got = self.see([c(100.0, "call", 75)], ms("2030-01-15", 6, 32))
        self.assertEqual(got["prev"], {"C100": 60})

    def test_no_open_interest_is_not_a_settlement(self):
        self.see([c(100.0, "call", 50)], ms("2030-01-11", 10))
        self.assertIsNone(self.see([c(100.0, "call", 0)], ms("2030-01-14", 7)))
        self.assertIsNone(self.see([c(100.0, "call", None)], ms("2030-01-14", 8)))
        got = self.see([c(100.0, "call", 55)], ms("2030-01-14", 9))
        self.assertEqual(got["prev"], {"C100": 50})

    def test_kept_apart_by_source_and_expiration_and_expired_ones_dropped(self):
        self.see([c(100.0, "call", 50)], ms("2030-01-11", 10))
        self.see([c(100.0, "call", 1)], ms("2030-01-11", 10), source="tasty")
        self.see([c(100.0, "call", 2)], ms("2030-01-11", 10), exp="2030-01-11")
        self.assertEqual(self.see([c(100.0, "call", 70)], ms("2030-01-14", 7))["prev"], {"C100": 50})
        self.see([c(100.0, "call", 3)], ms("2030-01-14", 7), exp="2030-01-25")   # a new row prunes
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM chain_oi WHERE expiration = '2030-01-11'"), [(0,)])


class FakeChains:
    name = title = "fake"

    def __init__(self):
        self.oi, self.calls, self.fail = 50, [], False
        self.listed = ["2030-01-10", "2030-01-14"] + [f"2030-02-{d:02d}" for d in range(1, 15)]

    def capabilities(self):
        return ["option_chains"]

    def root_expirations(self, symbol):
        return {"SPXW": self.listed}

    def chain(self, symbol, expiration):
        if self.fail:
            raise ConnectorError("timed out")
        self.calls.append(expiration)
        return [{"root": "SPXW", "strike": 100.0, "right": "call", "open_interest": self.oi},
                {"root": "SPX", "strike": 100.0, "right": "call", "open_interest": 1}]


class Keeper(WithStore):
    """OIKeeper: the GEX background list's nearest ten expirations, hourly
    until the day's settlement is seen."""

    def setUp(self):
        super().setUp()
        self.fake = FakeChains()
        self.now = ms("2030-01-14", 5) / 1000
        watch = type("W", (), {"active": lambda _: [Combo("SPX", "SPXW")]})()
        self.keeper = chain_oi.OIKeeper(watch, Connections({"a": self.fake}, {"option_chains": "a"}),
                                        self.store, clock=lambda: self.now)

    def test_the_nearest_ten_from_today_hourly_until_the_settlement(self):
        self.assertEqual(self.keeper.keep_once(), 10)
        self.assertEqual(self.fake.calls[:2], ["2030-01-14", "2030-02-01"])   # not 01-10, gone
        self.assertEqual(self.keeper.keep_once(), 0)      # not yet an hour
        self.now += 3600
        self.assertEqual(self.keeper.keep_once(), 10)     # same figures: still looking
        self.fake.oi, self.now = 80, self.now + 3600 * 5
        self.assertEqual(self.keeper.keep_once(), 10)     # the settlement: seen
        got = chain_oi.observe(self.store, "a", "SPX", "SPXW", "2030-01-14", [c(100.0, "call", 80)],
                               int(self.now * 1000))
        self.assertEqual(got["prev"], {"C100": 50})
        self.now += 3600
        self.assertEqual(self.keeper.keep_once(), 0)      # done for the day
        self.now = ms("2030-01-15", 5) / 1000
        self.assertEqual(self.keeper.keep_once(), 10)     # a new day

    def test_a_slow_source_keeps_fewer(self):
        # Connector.max_expirations (IBKR: 4), 2026-11-24.
        self.fake.max_expirations = 4
        self.assertEqual(self.keeper.keep_once(), 4)
        self.assertEqual(self.fake.calls, ["2030-01-14", "2030-02-01", "2030-02-02", "2030-02-03"])

    def test_a_failure_waits_its_hour(self):
        self.fake.fail = True
        with self.assertLogs("open-dashboard", "WARNING"):
            self.assertEqual(self.keeper.keep_once(), 0)
        self.fake.fail = False
        self.assertEqual(self.keeper.keep_once(), 0)
        self.now += 3600
        self.assertEqual(self.keeper.keep_once(), 10)

    def test_nothing_without_a_chain_source(self):
        self.keeper.connections = Connections({}, {})
        self.assertEqual(self.keeper.keep_once(), 0)


if __name__ == "__main__":
    unittest.main()
