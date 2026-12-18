"""The recorder as a background job (server/recorder_job.py) and the symbol
list the app saves (core/recording.py). A tiny fake recorder stands in for
record.py, so no account or network is needed.

    python -m unittest discover -s tests -t .
"""

import json
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import server.recorder_job as rj
from core.recording import (ET, PRESETS, Combo, futures_window, next_window, recorded_combos, schedule,
                            write_hours)

# A Wednesday noon: inside a 09:20-16:05 window.
NOON = datetime(2026, 10, 7, 12, 0, tzinfo=ET)

FAKE = textwrap.dedent("""
    import sys
    mode = sys.argv[1]
    print("fake recorder up", mode, flush=True)
    if mode.startswith("exit"):
        sys.exit(int(mode[4:]))
    sys.stdin.read()          # until the job closes stdin
    print("fake recorder stopping cleanly", flush=True)
""")


RECORDS_SPX = {"recorder": {"combos": "SPX:SPXW"}}


class Job(rj.RecorderJob):
    """The real job, launching the fake recorder in `modes` order."""

    def __init__(self, root, modes, settings=None, source="tradier", allowed=None):
        settings = RECORDS_SPX if settings is None else settings
        self.recording_ = rj.Recording(settings, root / "data" / "recording.json")
        super().__init__(root, settings, self.recording_, source, allowed=allowed)
        self.modes = list(modes)
        self.launches = []
        self.sources = []   # the connection each launch recorded from

    def _command(self, end):
        mode = self.modes.pop(0) if len(self.modes) > 1 else self.modes[0]
        self.launches.append(mode)
        self.sources.append(self.source)
        return [sys.executable, "-u", str(self.root / "fake.py"), mode]


def wait_for(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class JobTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "recorder").mkdir()
        (self.root / "fake.py").write_text(FAKE, encoding="utf-8")
        patches = [mock.patch.object(rj, "_now", lambda: NOON),
                   mock.patch.object(rj, "RETRY_MIN_S", 0.05),
                   mock.patch.object(rj, "BLOCKED_RETRY_S", 0.05)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.jobs = []

    def tearDown(self):
        for job in self.jobs:
            job.stop()
        self._tmp.cleanup()

    def job(self, modes, **kw):
        job = Job(self.root, modes, **kw)
        self.jobs.append(job)
        return job

    def test_records_in_the_window_and_stops_cleanly_with_the_dashboard(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        self.assertEqual(job.status()["state"], "recording")
        self.assertTrue(wait_for(lambda: any("fake recorder up" in l for l in job.status()["log"])))
        job.stop()
        self.assertIn("fake recorder stopping cleanly", job.status()["log"])   # stdin closed, not killed
        self.assertEqual(job.status()["lastExit"], 0)
        self.assertEqual(job.status()["state"], "off")
        # The day's log file has the lines too.
        logs = list((self.root / "recorder" / "logs").glob("*.log"))
        self.assertIn("fake recorder up", logs[0].read_text(encoding="utf-8"))

    def test_new_hours_restart_only_a_recorder_whose_window_moved(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        job.recording_.set_hours("08:00", "16:05")    # same stop: left recording
        time.sleep(0.3)
        self.assertEqual(job.launches, ["wait"])
        self.assertEqual(job.status()["start"], "08:00")
        job.recording_.set_hours("09:20", "15:00")    # a new stop: restarted with it
        self.assertTrue(wait_for(lambda: len(job.launches) == 2 and job.status()["pid"]))
        job.recording_.set_hours("13:00", "16:00")    # starts after noon: waits for it
        self.assertTrue(wait_for(lambda: job.status()["state"] == "waiting"))
        self.assertIsNone(job.status()["pid"])
        self.assertEqual(json.loads(job.recording_.hours_path.read_text())["start"], "13:00")

    def test_nothing_chosen_records_nothing_until_a_symbol_is_saved(self):
        job = self.job(["wait"], settings={})
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["detail"] == rj.NOTHING_CHOSEN))
        self.assertEqual(job.launches, [])
        job.recording_.save([Combo("SPY", "SPY")], [])
        job.restart()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        self.assertEqual(job.status()["state"], "recording")
        # And back to nothing: it stops.
        job.recording_.save([], [])
        job.restart()
        self.assertTrue(wait_for(lambda: job.status()["detail"] == rj.NOTHING_CHOSEN))

    def test_a_free_copy_records_nothing_until_premium(self):
        premium = [False]
        job = self.job(["wait"], allowed=lambda: premium[0])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["detail"] == rj.LOCKED))
        time.sleep(0.2)
        self.assertEqual(job.launches, [])
        premium[0] = True   # signed in
        job.restart("premium changed")
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        premium[0] = False  # signed out: the running recorder stops
        job.restart("premium changed")
        self.assertTrue(wait_for(lambda: job.status()["detail"] == rj.LOCKED))
        self.assertIsNone(job.status()["pid"])
        self.assertEqual(job.launches, ["wait"])

    def test_a_clean_exit_is_done_for_the_day(self):
        job = self.job(["exit0"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["state"] == "done"))
        time.sleep(0.2)
        self.assertEqual(job.launches, ["exit0"])   # not relaunched

    def test_a_crash_is_restarted(self):
        job = self.job(["exit1", "exit1", "wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.launches[-1:] == ["wait"] and job.status()["pid"]))
        self.assertEqual(job.launches, ["exit1", "exit1", "wait"])

    def test_another_recorder_on_the_connection_is_reported_and_retried(self):
        job = self.job(["exit3", "wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.launches == ["exit3", "wait"]))
        # Retried as "blocked", not as a crash.
        self.assertFalse(any("exited with code 3" in l for l in job.status()["log"]))

    def test_outside_the_window_it_waits(self):
        with mock.patch.object(rj, "_now", lambda: datetime(2026, 10, 10, 12, 0, tzinfo=ET)):  # Saturday
            job = self.job(["wait"])
            job.start()
            self.assertTrue(wait_for(lambda: job.status()["state"] == "waiting"))
            self.assertEqual(job.status()["nextStartMs"],
                             int(datetime(2026, 10, 12, 9, 20, tzinfo=ET).timestamp() * 1000))
            self.assertEqual(job.launches, [])

    def test_saving_symbols_restarts_a_running_recorder(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        first = job.status()["pid"]
        job.recording_.save([Combo("IWM", "IWM")], [])
        self.assertTrue(wait_for(lambda: job.status()["pid"] not in (None, first)))
        self.assertEqual(len(job.launches), 2)
        self.assertIn("fake recorder stopping cleanly", job.status()["log"])

    def test_off_when_disabled_or_nothing_to_record_from(self):
        job = self.job(["wait"], settings={"recorder": {"in_app": False}})
        job.start()
        self.assertEqual(job.status()["state"], "off")
        self.assertIn("in_app", job.status()["detail"])
        job = self.job(["wait"], source=None)
        job.start()
        self.assertIn("trade_stream", job.status()["detail"])
        self.assertEqual(job.launches, [])

    def test_a_new_connection_restarts_the_recorder_on_it(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        first = job.status()["pid"]
        job.set_source("tastytrade")
        self.assertTrue(wait_for(lambda: job.status()["pid"] not in (None, first)))
        self.assertEqual(job.sources, ["tradier", "tastytrade"])
        self.assertEqual(job.status()["source"], "tastytrade")
        self.assertIn("fake recorder stopping cleanly", job.status()["log"])   # stopped, not killed

    def test_losing_the_connection_stops_it_and_a_new_one_starts_it(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        job.set_source(None)
        self.assertTrue(wait_for(lambda: job.status()["state"] == "off" and not job.status()["pid"]))
        self.assertIn("trade_stream", job.status()["detail"])   # off for want of one, not done
        self.assertEqual(job.sources, ["tradier"])
        job.set_source("tastytrade")
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        self.assertEqual(job.sources, ["tradier", "tastytrade"])

    def test_starting_with_no_connection_waits_for_one(self):
        job = self.job(["wait"], source=None)
        job.start()
        self.assertEqual(job.status()["state"], "off")
        job.set_source("tradier")
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        self.assertEqual(job.sources, ["tradier"])

    def test_the_same_connection_again_changes_nothing(self):
        job = self.job(["wait"])
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        job.set_source("tradier")
        time.sleep(0.3)
        self.assertEqual(job.sources, ["tradier"])


    def test_a_new_stream_count_restarts_it(self):
        """The recorder reads "Recorder streams" only when it launches, so a
        change on the same connection restarts it; the same count doesn't."""
        job = self.job(["wait"])
        job.streams = 6
        job.start()
        self.assertTrue(wait_for(lambda: job.status()["pid"]))
        first = job.status()["pid"]
        job.set_source("tradier", 6)
        time.sleep(0.3)
        self.assertEqual(job.status()["pid"], first)
        job.set_source("tradier", 8)
        self.assertTrue(wait_for(lambda: job.status()["pid"] not in (None, first)))
        self.assertEqual(job.sources, ["tradier", "tradier"])
        self.assertTrue(any("recorder streams now 8" in line for line in job.status()["log"]))


class SavedList(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "data" / "recording.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_apps_list_wins_and_forgetting_it_goes_back(self):
        settings = {"recorder": {"combos": ["SPY"], "all_combos": []}}
        rec = rj.Recording(settings, self.path)
        self.assertEqual((rec.combos, rec.from_app), ([Combo("SPY", "SPY")], False))
        heard = []
        rec.on_change(lambda why: heard.append(why))
        rec.save([Combo("SPX", "SPXW"), Combo("IWM", "IWM")], [Combo("SPX", "SPXW")])
        self.assertEqual(recorded_combos(settings, self.path),
                         ([Combo("SPX", "SPXW"), Combo("IWM", "IWM")], [Combo("SPX", "SPXW")]))
        self.assertTrue(rec.from_app)
        rec.forget()
        self.assertFalse(self.path.exists())
        self.assertEqual(rec.combos, [Combo("SPY", "SPY")])
        self.assertEqual(heard, ["symbols changed", "symbols changed"])
        self.assertTrue(rec.in_settings)

    def test_a_member_has_no_settings_list_to_go_back_to(self):
        self.assertFalse(rj.Recording({}, self.path).in_settings)
        self.assertFalse(rj.Recording({"recorder": {"in_app": True}}, self.path).in_settings)

    def test_a_free_copy_records_the_first_symbol_and_premium_every_one(self):
        limit = [rj.FREE_LIMIT]
        rec = rj.Recording({}, self.path, limit=lambda: limit[0])
        spx, iwm, qqq = Combo("SPX", "SPXW"), Combo("IWM", "IWM"), Combo("QQQ", "QQQ")
        rec.save([spx, iwm, qqq], [spx, qqq])
        self.assertEqual(rec.recorded(), ([spx], [spx]))
        self.assertEqual(rec.combos, [spx, iwm, qqq], "the rest stay on the list")
        limit[0] = None
        self.assertEqual(rec.recorded(), ([spx, iwm, qqq], [spx, qqq]))

    def test_the_recorder_is_told_what_to_record(self):
        rec = rj.Recording({}, self.path, limit=lambda: 1)
        rec.save([Combo("SPX", "SPXW"), Combo("IWM", "IWM")], [Combo("IWM", "IWM")])
        job = rj.RecorderJob(self.path.parent, {}, rec, "tradier")
        cmd = job._command(NOON)
        self.assertEqual(cmd[cmd.index("--combos") + 1], "SPX:SPXW")
        self.assertEqual(cmd[cmd.index("--all-combos") + 1], "")

    def test_each_job_records_its_own_kind(self):
        """The main job records the stocks and indices; the futures job the
        futures, over the futures session, told the session's date."""
        rec = rj.Recording({}, self.path)
        spx, es = Combo("SPX", "SPXW"), Combo("/ES", "ESW")
        rec.save([spx, es], [es])
        main = rj.RecorderJob(self.path.parent, {}, rec, "tastytrade")
        fut = rj.RecorderJob(self.path.parent, {}, rec, "tastytrade", futures=True)
        cmd = main._command(NOON)
        self.assertEqual((cmd[cmd.index("--combos") + 1], cmd[cmd.index("--all-combos") + 1]), ("SPX:SPXW", ""))
        self.assertNotIn("--futures", cmd)
        end = datetime(2026, 10, 19, 17, 0, tzinfo=ET)
        cmd = fut._command(end)
        self.assertEqual(cmd[cmd.index("--combos") + 1], "/ES:ESW")
        self.assertEqual(cmd[cmd.index("--all-combos") + 1], "/ES:ESW")
        self.assertEqual(cmd[cmd.index("--until") + 1], "17:00")
        self.assertEqual(cmd[cmd.index("--expiration") + 1], "2026-10-19")
        self.assertIn("--futures", cmd)
        self.assertEqual((fut.status()["start"], fut.status()["until"], fut.status()["futures"]),
                         ("18:00", "17:00", True))

    def test_the_futures_run_has_its_lines_to_itself_unless_stocks_share_them(self):
        # IBKR: a futures run records /ES's options only when no stocks run
        # records from the same connection (record.py --own-lines, 2026-11-24).
        rec = rj.Recording({}, self.path)
        spy, es = Combo("SPY", "SPY"), Combo("/ES", "ESW")
        main = rj.RecorderJob(self.path.parent, {}, rec, "ibkr")
        fut = rj.RecorderJob(self.path.parent, {}, rec, "ibkr", futures=True)
        main.sibling, fut.sibling = fut, main
        own = lambda: "--own-lines" in fut._command(datetime(2026, 10, 19, 17, 0, tzinfo=ET))  # noqa: E731
        rec.save([spy, es], [])
        self.assertFalse(own())                     # SPY's run holds IBKR's lines
        self.assertNotIn("--own-lines", main._command(NOON))
        rec.save([es], [])
        self.assertTrue(own())                      # nothing else on IBKR
        rec.save([spy, es], [])
        main.source = "tradier"
        self.assertTrue(own())                      # SPY records from Tradier
        main.source, main.enabled = "ibkr", False
        self.assertTrue(own())                      # the stocks' recorder is off
        restarted = []
        fut.restart = lambda why="": restarted.append(why)
        main.enabled = True
        main.set_source("tradier")
        self.assertEqual(len(restarted), 1)         # it decides again

    def test_the_stock_trades_job(self):
        # 2026-12-10: options from tastytrade, NVDA's own prints from IBKR
        rec = rj.Recording({}, self.path)
        nvda, es = Combo("NVDA", "NVDA"), Combo("/ES", "ESW")
        rec.save([nvda, es], [nvda])
        main = rj.RecorderJob(self.path.parent, {}, rec, "tastytrade")
        stocks = rj.RecorderJob(self.path.parent, {}, rec, "ibkr", tag="stocks", stock_trades_only=True)
        fut = rj.RecorderJob(self.path.parent, {}, rec, "ibkr", futures=True)
        for a in (main, stocks, fut):
            a.others = [b for b in (main, stocks, fut) if b is not a]
        cmd = stocks._command(NOON)
        self.assertIn("--stock-trades-only", cmd)
        self.assertEqual(cmd[cmd.index("--combos") + 1], "NVDA:NVDA")   # stocks only, never /ES
        self.assertEqual(cmd[cmd.index("--connection") + 1], "ibkr")
        self.assertNotIn("--stock-trades-only", main._command(NOON))
        self.assertTrue(stocks.status()["stockTradesOnly"])
        # IBKR records only NVDA's own prints: the /ES run has its lines for options
        self.assertIn("--own-lines", fut._command(datetime(2026, 10, 19, 17, 0, tzinfo=ET)))
        main.source = "ibkr"                        # NVDA's options on IBKR again
        self.assertNotIn("--own-lines", fut._command(datetime(2026, 10, 19, 17, 0, tzinfo=ET)))

    def test_the_stock_trades_job_is_off_while_the_same_connection(self):
        rec = rj.Recording({}, self.path)
        rec.save([Combo("NVDA", "NVDA")], [])
        stocks = rj.RecorderJob(self.path.parent, {}, rec, None, tag="stocks", stock_trades_only=True)
        self.assertEqual(stocks._no_source, rj.SAME_AS_OPTIONS)
        said = []
        stocks._say = said.append
        stocks.set_source(None)                     # still the same: nothing to say
        self.assertEqual(said, [])

    def test_an_older_next_expiration_list_reads_as_all_expirations(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"combos": ["SPY"], "next_combos": ["SPX:SPXW"]}', encoding="utf-8")
        # SPX wasn't on combos: a combo recorded on all its expirations is recorded.
        self.assertEqual(recorded_combos({}, self.path),
                         ([Combo("SPY", "SPY"), Combo("SPX", "SPXW")], [Combo("SPX", "SPXW")]))
        settings = {"recorder": {"combos": ["SPY"], "next_combos": ["SPY"]}}
        self.assertEqual(recorded_combos(settings), ([Combo("SPY", "SPY")], [Combo("SPY", "SPY")]))

    def test_a_bad_saved_file_says_where(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"combos": ["SP X"]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "recording.json"):
            recorded_combos({}, self.path)


class RecorderRoutes(unittest.TestCase):
    """modules/recorder/api.py: a new symbol's root is checked against the
    option chains before the list is saved."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.recording = rj.Recording({}, Path(self._tmp.name) / "recording.json")

        class Chains:
            name = title = "fake"
            def capabilities(self): return ["option_chains"]
            def option_roots(self, symbol): return {"IWM": ["IWM"], "SPX": ["SPXW", "SPX"]}.get(symbol, [])

        from connectors import Connections
        from server.modules import ModuleContext, _load_router, discover
        ctx = ModuleContext(Connections({"fake": Chains()}, {"option_chains": "fake"}), None, {}, {},
                            self.recording, {})
        m = next(m for m in discover(Path(__file__).resolve().parent.parent / "modules") if m.name == "recorder")
        self.ep = {(r.path, tuple(r.methods)[0]): r.endpoint for r in _load_router(m, ctx).routes}

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, body):
        import asyncio
        import json
        from starlette.requests import Request

        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        req = Request({"type": "http", "method": "PUT", "path": "/", "headers": [], "query_string": b""}, receive)
        res = asyncio.run(self.ep[("/symbols", "PUT")](req))
        return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)

    def test_save_checks_new_roots(self):
        code, res = self.put({"combos": [{"symbol": "SPX", "root": "SPXW", "all": True},
                                         {"symbol": "IWM", "root": "IWM"}]})
        self.assertEqual(code, 200)
        self.assertEqual([c["symbol"] for c in res["combos"]], ["SPX", "IWM"])
        self.assertEqual([c["all"] for c in res["combos"]], [True, False])
        self.assertEqual(self.recording.all_combos, [Combo("SPX", "SPXW")])
        self.assertTrue(res["fromApp"])

    def test_bad_lists_are_refused_and_nothing_saved(self):
        for body, says in (({"combos": [{"symbol": "IWM", "root": "IWMW"}]}, "no option root IWMW"),
                           ({"combos": [{"symbol": "ZZZZ", "root": "ZZZZ"}]}, "listed: none"),
                           ({"combos": [{"symbol": "SPY", "root": "SPY"}] * 2}, "twice"),
                           ({"combos": [{"symbol": "S P", "root": "SPY"}]}, "not SYMBOL")):
            code, res = self.put(body)
            self.assertGreaterEqual(code, 400, body)
            self.assertIn(says, res["error"])
        self.assertFalse(self.recording.from_app)

    def test_any_number_saves_and_the_status_says_which_are_recorded(self):
        many = [{"symbol": "IWM", "root": "IWM"}, {"symbol": "SPX", "root": "SPXW"}]
        code, res = self.put({"combos": many})
        self.assertEqual((code, res["limit"]), (200, None))
        self.assertEqual([c["recorded"] for c in res["combos"]], [True, True])
        self.recording.limit = lambda: 1
        code, res = self.put({"combos": many})
        self.assertEqual((code, res["limit"]), (200, 1))
        self.assertEqual([c["recorded"] for c in res["combos"]], [True, False])

    def test_nothing_is_recorded_by_default_and_an_empty_list_saves(self):
        self.assertEqual((self.recording.combos, self.recording.all_combos), ([], []))
        self.put({"combos": [{"symbol": "IWM", "root": "IWM"}]})
        code, res = self.put({"combos": []})
        self.assertEqual(code, 200)
        self.assertEqual(res["combos"], [])
        self.assertTrue(res["fromApp"])

    def test_forget_goes_back_to_settings(self):
        self.put({"combos": [{"symbol": "IWM", "root": "IWM"}]})
        res = self.ep[("/symbols", "DELETE")]()
        self.assertFalse(res["fromApp"])
        self.assertEqual(res["combos"], [])   # the default: nothing


class Schedule(unittest.TestCase):
    def test_settings(self):
        self.assertEqual(schedule({}), ((9, 20), (16, 5)))
        self.assertEqual(schedule({"recorder": {"start": "08:00", "until": "17:30"}}), ((8, 0), (17, 30)))
        # An until before start is overnight, from the evening before.
        self.assertEqual(schedule({"recorder": {"start": "20:00", "until": "16:05"}}), ((20, 0), (16, 5)))
        for bad in ({"start": "9"}, {"start": "25:00"}, {"start": "16:05"}):
            with self.assertRaises(ValueError):
                schedule({"recorder": bad})

    def test_the_apps_hours_win_over_settings(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "recording-hours.json"
            write_hours(path, "04:00", "20:00")
            self.assertEqual(schedule({"recorder": {"start": "08:00", "until": "17:30"}}, path), ((4, 0), (20, 0)))
            path.write_text("not json", encoding="utf-8")   # unreadable: settings.toml's
            self.assertEqual(schedule({}, path), ((9, 20), (16, 5)))
            with self.assertRaises(ValueError):
                write_hours(path, "09:00", "09:00")
        for name, (start, until) in PRESETS.items():
            self.assertEqual(schedule({"recorder": {"start": start, "until": until}}),
                             (tuple(map(int, start.split(":"))), tuple(map(int, until.split(":")))), name)

    def test_next_window(self):
        begin, end = next_window(NOON, (9, 20), (16, 5))
        self.assertEqual((begin.hour, end.hour, begin.date()), (9, 16, NOON.date()))

    def test_an_overnight_window_starts_the_evening_before(self):
        def et(*a):
            return datetime(*a, tzinfo=ET)
        night, close = (20, 0), (16, 5)
        tue_eve, wed_close = et(2026, 10, 6, 20, 0), et(2026, 10, 7, 16, 5)
        self.assertEqual(next_window(NOON, night, close), (tue_eve, wed_close))          # Wednesday noon
        self.assertEqual(next_window(et(2026, 10, 6, 21, 0), night, close), (tue_eve, wed_close))
        # After Wednesday's close: Wednesday evening, for Thursday.
        self.assertEqual(next_window(wed_close, night, close),
                         (et(2026, 10, 7, 20, 0), et(2026, 10, 8, 16, 5)))
        # Friday after the close, and Saturday: Sunday evening, for Monday.
        monday = (et(2026, 10, 11, 20, 0), et(2026, 10, 12, 16, 5))
        self.assertEqual(next_window(et(2026, 10, 9, 17, 0), night, close), monday)
        self.assertEqual(next_window(et(2026, 10, 10, 12, 0), night, close), monday)

    def test_the_recorder_is_told_the_day_its_window_ends_on(self):
        with tempfile.TemporaryDirectory() as d:
            rec = rj.Recording({}, Path(d) / "recording.json")
            rec.save([Combo("SPX", "SPXW")], [])
            rec.set_hours("20:00", "16:05")
            job = rj.RecorderJob(Path(d), {}, rec, "tradier")
            cmd = job._command(datetime(2026, 10, 7, 16, 5, tzinfo=ET))
            self.assertEqual(cmd[cmd.index("--until") + 1], "16:05")
            self.assertEqual(cmd[cmd.index("--expiration") + 1], "2026-10-07")
            self.assertTrue(job.status()["overnight"])
            self.assertEqual(rj.hours_text(job.status()), "20:00 ET the evening before to 16:05 ET, weekdays")

    def test_futures_window(self):
        def et(*a):
            return datetime(*a, tzinfo=ET)
        sun_open, mon_close = et(2026, 10, 18, 18, 0), et(2026, 10, 19, 17, 0)
        # Sunday noon waits for Sunday 18:00; Sunday evening is Monday's session.
        self.assertEqual(futures_window(et(2026, 10, 18, 12, 0)), (sun_open, mon_close))
        self.assertEqual(futures_window(et(2026, 10, 18, 20, 0)), (sun_open, mon_close))
        # The daily halt waits for that evening; Friday's close waits for Sunday.
        self.assertEqual(futures_window(et(2026, 10, 19, 17, 0))[0], et(2026, 10, 19, 18, 0))
        self.assertEqual(futures_window(et(2026, 10, 23, 17, 30)),
                         (et(2026, 10, 25, 18, 0), et(2026, 10, 26, 17, 0)))


if __name__ == "__main__":
    unittest.main()
