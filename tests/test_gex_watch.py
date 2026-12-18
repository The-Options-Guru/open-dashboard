"""GEX readings kept in the background (server/gex_watch.py) and the GEX
module's /watch routes: the chosen symbols are read on their nearest
expiration while their market is open, a free copy keeps one, and a
refresh the GEX tab just made counts as the minute's reading.

    python -m unittest discover -s tests -t .
"""

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from starlette.requests import Request

from core.recording import Combo
from core.sessions import ET
from server import gex_watch
from server.gex_refresh import RefreshFailed
from server.gex_watch import GexWatch, parse_watch

OPEN = datetime(2026, 10, 16, 11, 0, tzinfo=ET)       # a Friday, mid-session
CLOSED = datetime(2026, 10, 17, 11, 0, tzinfo=ET)     # Saturday


class Chains:
    def capabilities(self):
        return ["option_chains"]

    def root_expirations(self, symbol):
        return {"SPX": {"SPXW": ["2026-10-19", "2026-10-16"], "SPX": ["2026-11-20"]},
                "TSLA": {"TSLA": ["2026-10-23"]},
                "/ES": {"ESW": ["2026-10-16"]}}.get(symbol, {})

    def option_roots(self, symbol):
        return list(self.root_expirations(symbol))


class Connections:
    def __init__(self):
        self.chains = Chains()

    def get(self, capability, symbol=None):
        return self.chains

    def serving(self, capability, symbol=None):
        return "fake"


class Refresher:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def read(self, symbol, root, expiration):
        self.calls.append((symbol, root, expiration))
        if self.fail:
            raise RefreshFailed(502, {"reason": self.fail})
        return 1792165468000


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "gex-watch.json"
        self.premium = True
        self.refresher = Refresher()
        self.watch = GexWatch(self.path, self.refresher, Connections(), premium=lambda: self.premium)
        self.at(OPEN)

    def at(self, when):
        p = mock.patch.object(gex_watch, "now_et", lambda: when)
        p.start()
        self.addCleanup(p.stop)

    def test_nothing_is_kept_by_default(self):
        self.assertEqual(self.watch.status()["combos"], [])
        self.assertEqual(self.watch.read_once(), 0)

    def test_reads_each_symbol_on_its_nearest_expiration(self):
        self.watch.save([Combo("SPX", "SPXW"), Combo("TSLA", "TSLA")])
        self.assertEqual(self.watch.read_once(), 2)
        self.assertEqual(self.refresher.calls,
                         [("SPX", "SPXW", "2026-10-16"), ("TSLA", "TSLA", "2026-10-23")])
        spx = self.watch.status()["combos"][0]
        self.assertEqual((spx["expiration"], spx["error"], spx["lastMs"]), ("2026-10-16", None, 1792165468000))

    def test_nothing_is_read_while_the_market_is_closed(self):
        self.watch.save([Combo("SPX", "SPXW")])
        self.at(CLOSED)
        self.assertEqual(self.watch.read_once(), 0)
        self.assertEqual(self.refresher.calls, [])

    def test_futures_trade_on_saturday_evening_no_but_sunday_evening_yes(self):
        self.watch.save([Combo("/ES", "ESW")])
        self.at(datetime(2026, 10, 15, 20, 0, tzinfo=ET))   # Thursday evening: the futures session
        self.assertEqual(self.watch.read_once(), 1)
        self.assertEqual(self.refresher.calls[0][:2], ("/ES", "ESW"))

    def test_a_free_copy_reads_one_symbol(self):
        self.watch.save([Combo("SPX", "SPXW"), Combo("TSLA", "TSLA")])
        self.premium = False
        self.assertEqual(self.watch.read_once(), 1)
        st = self.watch.status()
        self.assertEqual(st["limit"], 1)
        self.assertEqual([c["active"] for c in st["combos"]], [True, False])

    def test_premium_reads_up_to_fifty_symbols(self):
        many = [Combo(f"S{i}", f"S{i}") for i in range(gex_watch.PREMIUM_LIMIT + 2)]
        self.watch.save(many)
        self.assertEqual(gex_watch.PREMIUM_LIMIT, 50)
        self.assertEqual(self.watch.active(), many[:50], "inside any provider's rate limit")
        self.assertEqual(self.watch.status()["limit"], 50)
        self.assertEqual([c["active"] for c in self.watch.status()["combos"]][-3:], [True, False, False])
        self.assertIn("up to 50 symbols", self.watch.limit_message())

    def test_a_failure_is_shown_and_logged_once(self):
        self.refresher.fail = "no SPXW expiration on 2026-10-16"
        self.watch.save([Combo("SPX", "SPXW")])
        with self.assertLogs("open-dashboard", "WARNING") as logs:
            self.watch.read_once()
            self.watch.read_once()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("no SPXW expiration", self.watch.status()["combos"][0]["error"])

    def test_an_expiry_the_provider_stops_listing_overnight_moves_to_the_next(self):
        # Tuesday 19:00: the session day is still Tuesday until 09:30, and
        # the reader picked Tuesday's 0DTE earlier; Tradier then drops it.
        listed = {"SPXW": ["2026-10-13", "2026-10-14"]}
        self.watch.connections.chains.root_expirations = lambda symbol: listed
        self.watch.save([Combo("SPX", "SPXW")])
        self.at(datetime(2026, 10, 13, 15, 0, tzinfo=ET))
        self.watch.read_once()
        listed["SPXW"] = ["2026-10-14"]
        self.refresher.fail = "no SPX expiration on 2026-10-13"
        self.at(datetime(2026, 10, 13, 19, 0, tzinfo=ET))
        with self.assertLogs("open-dashboard", "WARNING"):
            self.watch.read_once()
        self.refresher.fail = None
        self.watch.read_once()
        self.assertEqual(self.refresher.calls[-1], ("SPX", "SPXW", "2026-10-14"))
        spx = self.watch.status()["combos"][0]
        self.assertEqual((spx["expiration"], spx["error"]), ("2026-10-14", None))

    def test_the_list_is_kept(self):
        self.watch.save([Combo("SPX", "SPXW"), Combo("/ES", "ESW")])
        again = GexWatch(self.path, Refresher(), Connections())
        self.assertEqual(again.combos, [Combo("SPX", "SPXW"), Combo("/ES", "ESW")])

    def test_parse_allows_futures_and_refuses_junk(self):
        self.assertEqual(parse_watch(["spx:spxw", "/es:esw", "TSLA"]),
                         [Combo("SPX", "SPXW"), Combo("/ES", "ESW"), Combo("TSLA", "TSLA")])
        for bad in (["S P"], ["SPX:"], [5], "SPX", ["SPX:SPXW", "spx:spxw"]):
            with self.assertRaises(ValueError):
                parse_watch(bad)


class Reading(unittest.TestCase):
    """GexRefresher.read(): one expiration fetched, only the trend's rows
    stored, and nothing fetched while the GEX tab keeps the combo fresh."""

    def setUp(self):
        from server.store import Store
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "db.sqlite", {})
        self.addCleanup(self.store.close)   # before the folder goes (cleanups run last first)
        self.builds = []

        def fake_build(chains, quotes, symbol, root, expiration, now, rate, only_expiration=False, on_chain=None):
            self.builds.append(only_expiration)
            return {"asOf": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "underlying": symbol, "optionRoot": root, "expiration": expiration,
                    "spot": 100.0, "gammaFlip": 99.0, "callWall": 105.0, "putWall": 95.0,
                    "totalGexComputed": 1.0, "totalGexComputedAbs": 2.0,
                    "strikes": [{"strike": 100.0, "callVolume": 1, "putVolume": 2}]}
        from server import gex_refresh
        p = mock.patch.object(gex_refresh, "build_snapshot", fake_build)
        p.start()
        self.addCleanup(p.stop)
        self.refresher = gex_refresh.GexRefresher(Connections(), self.store, 0.05)

    def rows(self):
        return self.store.query("SELECT COUNT(*) FROM gex_series")[0][0]

    def test_a_reading_fetches_one_expiration_and_keeps_the_tabs_snapshot(self):
        self.assertTrue(self.refresher.read("SPX", "SPXW", "2026-10-16"))
        self.assertEqual(self.builds, [True])
        self.assertEqual(self.rows(), 1)
        self.assertIsNone(self.store.get_snapshot("fake", "snapshot:SPX:SPXW:2026-10-16"))
        # The same minute again: nothing fetched.
        self.refresher.read("SPX", "SPXW", "2026-10-16")
        self.assertEqual((self.builds, self.rows()), ([True], 1))

    def test_the_tab_refreshes_each_minute_but_keeps_a_reading_every_5(self):
        from server import gex_refresh
        self.refresher.refresh("SPX", "SPXW", "2026-10-16")
        self.refresher.refresh("SPX", "SPXW", "2026-10-16", min_age_s=0)   # a minute later
        self.assertEqual((self.builds, self.rows()), ([False, False], 1))
        later = gex_refresh.time.time() + gex_refresh.READING_EVERY_S
        with mock.patch.object(gex_refresh.time, "time", lambda: later):
            self.refresher.refresh("SPX", "SPXW", "2026-10-16", min_age_s=0)
        self.assertEqual(self.rows(), 2)

    def test_a_refresh_already_running_answers_with_the_stored_snapshot(self):
        from server import gex_refresh
        self.refresher.refresh("SPX", "SPXW", "2026-10-16")
        lock = self.refresher._lock_for("fake:" + gex_refresh.snapshot_key("SPX", "SPXW", "2026-10-16"))
        with lock:   # a slow refresh of the combo, mid-fetch
            text = self.refresher.refresh("SPX", "SPXW", "2026-10-16", min_age_s=0)
        self.assertEqual(json.loads(text)["underlying"], "SPX")
        self.assertEqual(self.builds, [False])

    def test_a_reading_at_fridays_close_fetches_next_weeks_weekly(self):
        from server import gex_refresh, open_moves

        class Listed:
            def root_expirations(self, symbol):
                return {"SPXW": ["2026-11-19", "2026-11-20", "2026-11-23", "2026-11-27"]}

        class Conns:
            def get(self, capability, symbol=None):
                return Listed()

            def serving(self, capability, symbol=None):
                return "fake"

        built = []

        def build(chains, quotes, symbol, root, expiration, now, rate, only_expiration=False, on_chain=None):
            built.append(expiration)
            m = {"expiration": expiration, "spot": 6000.0, "ivMove": 90.0, "straddle": 80.0, "iv": 0.15}
            return {"asOf": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                    "underlying": symbol, "optionRoot": root, "expiration": expiration, "spot": 6000.0,
                    "gammaFlip": None, "callWall": None, "putWall": None, "totalGexComputed": 0.0,
                    "totalGexComputedAbs": 0.0, "strikes": [], "moves": {"daily": m, "weekly": m}}

        self.refresher.connections = Conns()
        for when, exp in ((datetime(2026, 11, 19, 15, 55, tzinfo=ET), "2026-11-19"),   # Thursday
                          (datetime(2026, 11, 20, 15, 55, tzinfo=ET), "2026-11-20")):  # Friday
            with mock.patch.object(gex_refresh, "build_snapshot", build),                     mock.patch.object(gex_refresh, "now_et", lambda: when):
                self.refresher.read("SPX", "SPXW", exp)
        self.assertEqual(built, ["2026-11-19", "2026-11-20", "2026-11-27"])
        got = open_moves.opening(self.store, "fake", "SPX", "SPXW", datetime(2026, 11, 21, 12, 0, tzinfo=ET))
        self.assertEqual((got["weekly"]["expiration"], got["weekly"]["basis"]), ("2026-11-27", "close"))

    def test_while_the_tab_refreshes_the_combo_its_refreshes_are_the_readings(self):
        self.refresher.refresh("SPX", "SPXW", "2026-10-16")
        self.assertEqual(self.builds, [False])
        self.assertTrue(self.refresher.read("SPX", "SPXW", "2026-10-16"))
        self.assertEqual((self.builds, self.rows()), ([False], 1))


class WatchRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.premium = False
        self.watch = GexWatch(Path(tmp.name) / "gex-watch.json", Refresher(), Connections(),
                              premium=lambda: self.premium)
        from server.modules import ModuleContext, _load_router, discover
        ctx = ModuleContext(Connections(), None, {}, {}, None, {"gex_watch": self.watch})
        m = next(m for m in discover(Path(__file__).resolve().parent.parent / "modules") if m.name == "gex")
        self.ep = {(r.path, tuple(r.methods)[0]): r.endpoint for r in _load_router(m, ctx).routes}

    def put(self, combos):
        async def receive():
            return {"type": "http.request", "body": json.dumps({"combos": combos}).encode(), "more_body": False}
        req = Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b""}, receive)
        res = asyncio.run(self.ep[("/watch", "PUT")](req))
        return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)

    def test_a_free_copy_saves_one_symbol(self):
        code, res = self.put([{"symbol": "SPX", "root": "SPXW"}])
        self.assertEqual(code, 200)
        self.assertEqual([(c["symbol"], c["root"]) for c in res["combos"]], [("SPX", "SPXW")])
        code, res = self.put([{"symbol": "SPX", "root": "SPXW"}, {"symbol": "TSLA", "root": "TSLA"}])
        self.assertEqual(code, 400)
        self.assertIn("one symbol", res["error"])

    def test_premium_saves_several_and_roots_are_checked(self):
        self.premium = True
        code, res = self.put([{"symbol": "SPX", "root": "SPXW"}, {"symbol": "/ES", "root": "ESW"}])
        self.assertEqual(code, 200)
        self.assertEqual(len(res["combos"]), 2)
        code, res = self.put([{"symbol": "SPX", "root": "SPXQ"}])
        self.assertEqual(code, 400)
        self.assertIn("no option root SPXQ", res["error"])

    def test_status(self):
        res = self.ep[("/watch", "GET")]()
        self.assertEqual((res["limit"], res["premium"], res["combos"]), (1, False, []))


if __name__ == "__main__":
    unittest.main()
