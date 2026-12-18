"""Testing the sources against each other (server/source_test.py): the
switches, a capture round across several sources (one failing, one slow),
the strike window, the side-by-side compare with tape counts, and the extra
recorders following the switch. Made-up connectors and numbers throughout.

    python -m unittest discover -s tests -t .
"""

import json
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from connectors import Connections, ConnectorError, register
from connectors.base import Connector, OptionChains, Quotes, TradeStream
from core.recording import Combo
from core.sessions import ET
from server import source_test as st
from server.recorder_job import ExtraRecorders
from server.store import Store

EXP = "2030-01-02"


class FakeSource(Connector, Quotes, OptionChains):
    """A chain of SPXW strikes 4800..5200 every 10, priced by `shift`."""
    name = "fake_source"
    title = "Fake source"

    def __init__(self, settings, shift=0.0, oi=100, iv=0.2, fail=False):
        self.shift, self.oi, self.iv, self.fail = shift, oi, iv, fail
        self.calls = 0

    def quote(self, symbol):
        return {"last": 5000.0, "close": None, "prevclose": 4990.0}

    def option_roots(self, symbol):
        return ["SPXW"]

    def expirations(self, symbol):
        return [EXP]

    def root_expirations(self, symbol):
        return {"SPXW": [EXP]}

    def chain(self, symbol, expiration):
        self.calls += 1
        if self.fail:
            raise ConnectorError("refused (500)")
        out = []
        for k in range(4800, 5210, 10):
            for right in ("call", "put"):
                out.append({"symbol": f"SPXW300102{right[0].upper()}{k * 1000:08d}", "root": "SPXW",
                            "expiration": expiration, "strike": float(k), "right": right,
                            "bid": 2.0 + self.shift, "ask": 2.2 + self.shift, "last": 2.1,
                            "volume": 50, "open_interest": self.oi, "vendor_gamma": 0.001,
                            "vendor_iv": self.iv})
        return out


class FakeStreamer(FakeSource, TradeStream):
    name = "fake_streamer"

    def stream_fits(self, symbols):
        return True

    async def open_stream(self):
        raise NotImplementedError


register(FakeSource)
register(FakeStreamer)


class Recording:
    combos = [Combo("SPX", "SPXW")]
    all_combos = []

    def __init__(self):
        self.listeners = []

    def on_change(self, fn):
        self.listeners.append(fn)

    def off_change(self, fn):
        self.listeners.remove(fn)


def connections(**sources):
    conns = dict(sources)
    first = next(iter(conns))
    return Connections(conns, {"option_chains": first, "quotes": first})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.settings = st.TestSettings(self.dir / "source-test.json")
        self.store = st.CaptureStore(self.dir / "capture.db")
        self.addCleanup(self.store.close)

    def run_round(self, conns, ts_ms=1_893_600_000_000):
        job = st.CaptureJob(conns, Recording(), self.settings, self.store)
        with mock.patch.object(st, "datetime") as dt:   # "today" is before EXP
            dt.now.return_value = datetime(2030, 1, 2, 10, 0, tzinfo=ET)
            dt.fromtimestamp = datetime.fromtimestamp
            job.round(ts_ms)
        job._pool.shutdown(wait=True)
        return job, ts_ms


class Switches(Base):
    def test_off_until_turned_on_and_saved(self):
        self.assertEqual(self.settings.values, {"tapeAll": False, "capture": False, "intervalS": 60})
        self.settings.update({"capture": True, "intervalS": 30})
        again = st.TestSettings(self.dir / "source-test.json")
        self.assertEqual(again.values, {"tapeAll": False, "capture": True, "intervalS": 30})

    def test_bad_values_are_refused_and_nothing_changes(self):
        for bad in ({"capture": "yes"}, {"intervalS": 7}, {"tapeAll": 1}, {"everything": True}):
            with self.assertRaises(ValueError):
                self.settings.update(bad)
        self.assertFalse((self.dir / "source-test.json").exists())

    def test_listeners_hear_each_change(self):
        heard = []
        self.settings.on_change(lambda: heard.append(1))
        self.settings.update({"tapeAll": True})
        self.assertEqual(heard, [1])


class Capture(Base):
    def test_every_source_is_kept_under_its_own_name_at_one_time(self):
        conns = connections(a=FakeSource({}), b=FakeSource({}, shift=0.5))
        job, ts = self.run_round(conns)
        caps = st.capture_round(self.store, "SPX", "SPXW", ts)
        self.assertEqual([c["source"] for c in caps], ["a", "b"])
        self.assertEqual({c["expiration"] for c in caps}, {EXP})
        self.assertEqual(job.status()["sources"]["b"]["ok"], 1)

    def test_only_strikes_near_the_price_are_kept(self):
        _, ts = self.run_round(connections(a=FakeSource({})))
        strikes = {r[0] for r in st.capture_round(self.store, "SPX", "SPXW", ts)[0]["rows"]}
        self.assertEqual((min(strikes), max(strikes)), (4900.0, 5100.0))   # 5000 +- 2%

    def test_a_failing_source_is_recorded_as_failing_and_the_others_still_are(self):
        conns = connections(a=FakeSource({}), bad=FakeSource({}, fail=True))
        job, ts = self.run_round(conns)
        caps = {c["source"]: c for c in st.capture_round(self.store, "SPX", "SPXW", ts)}
        self.assertTrue(caps["a"]["rows"])
        self.assertEqual(caps["bad"]["rows"], [])
        self.assertIn("refused", caps["bad"]["error"])
        self.assertEqual(job.status()["sources"]["bad"]["failed"], 1)

    def test_a_source_still_busy_is_skipped_not_doubled(self):
        conns = connections(a=FakeSource({}))
        job = st.CaptureJob(conns, Recording(), self.settings, self.store)
        job._busy.add("a")
        job.round(1)
        job._pool.shutdown(wait=True)
        self.assertEqual(conns.by_id("a").calls, 0)
        self.assertEqual(job.status()["sources"]["a"]["skipped"], 1)

    def test_days_and_rounds_read_back(self):
        ts = int(datetime(2030, 1, 2, 10, 0, tzinfo=ET).timestamp() * 1000)
        self.run_round(connections(a=FakeSource({})), ts)
        self.assertEqual(st.capture_days(self.store, "SPX", "SPXW"), ["2030-01-02"])
        self.assertEqual(st.capture_rounds(self.store, "SPX", "SPXW", "2030-01-02"),
                         [{"tsMs": ts, "sources": ["a"]}])
        self.assertEqual(st.capture_rounds(self.store, "SPX", "SPXW", "2030-01-03"), [])


class Compare(Base):
    def setUp(self):
        super().setUp()
        self.tape = Store(self.dir / "main.db")
        self.addCleanup(self.tape.close)

    def test_sources_side_by_side_by_strike(self):
        _, ts = self.run_round(connections(a=FakeSource({}), b=FakeSource({}, oi=120, iv=None)))
        res = st.compare_round(self.store, self.tape, "SPX", "SPXW", ts, 0.05)
        row = next(r for r in res["strikes"] if r["strike"] == 5000.0)
        self.assertEqual((row["C"]["a"]["oi"], row["C"]["b"]["oi"]), (100, 120))
        self.assertFalse(row["C"]["a"]["ivSolved"])
        # b sends no IV: it's solved from the mid, and says so.
        self.assertTrue(row["C"]["b"]["ivSolved"])
        self.assertEqual([s["source"] for s in res["sources"]], ["a", "b"])

    def test_tape_counts_the_minute_before_the_round_and_the_day(self):
        _, ts = self.run_round(connections(a=FakeSource({})),
                               int(datetime(2030, 1, 2, 10, 0, 5, tzinfo=ET).timestamp() * 1000))
        minute = ts // 60_000 * 60_000 - 60_000
        row = [5000.0, 1, 2, 0, 0, 0, 0, 3, 0, 0, 0, 0, 1]    # 3 calls, 4 puts
        with self.tape.transaction() as db:
            for ms in (minute - 60_000, minute, minute + 60_000):   # the last is after the round
                db.execute("INSERT INTO flow_series (source, symbol, root, expiration, minute_ms, strikes, "
                           "received_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           ("streamer", "SPX", "SPXW", EXP, ms, json.dumps([row]), ms))
        res = st.compare_round(self.store, self.tape, "SPX", "SPXW", ts, 0.05)
        self.assertEqual(res["tapeSources"], ["streamer"])
        cell = next(r for r in res["strikes"] if r["strike"] == 5000.0)
        self.assertEqual(cell["C"]["_tape"]["streamer"], {"minute": 3, "day": 6})
        self.assertEqual(cell["P"]["_tape"]["streamer"], {"minute": 4, "day": 8})

    def test_nothing_captured_is_empty_not_an_error(self):
        res = st.compare_round(self.store, self.tape, "SPX", "SPXW", 123, 0.05)
        self.assertEqual((res["sources"], res["strikes"]), ([], []))


class ExtraTape(Base):
    def test_switch_starts_and_stops_a_recorder_per_other_stream(self):
        conns = Connections({"main": FakeStreamer({}), "other": FakeStreamer({}), "chains": FakeSource({})},
                            {"trade_stream": "main", "option_chains": "chains"})
        started, stopped = [], []
        with mock.patch("server.recorder_job.RecorderJob.start", lambda job: started.append(job.source)), \
                mock.patch("server.recorder_job.RecorderJob.stop", lambda job: stopped.append(job.source)):
            rec = Recording()
            extra = ExtraRecorders(self.dir, {}, rec, self.dir / "logs")
            test = st.SourceTest(self.settings, self.store, st.CaptureJob(conns, rec, self.settings, self.store),
                                 extra, conns)
            self.assertEqual(test.tape_sources(), ["other"])
            # The switch and the job's progress are separate keys.
            self.assertIs(test.status()["capture"], False)
            self.assertEqual(test.status()["captureJob"]["state"], "off")
            test.sync()
            self.assertEqual(started, [])                  # off by default
            self.settings.update({"tapeAll": True})
            self.assertEqual(started, ["other"])
            self.assertEqual(extra.jobs["other"].tag, "other")
            self.settings.update({"tapeAll": False})
            for t in threading.enumerate():
                if t.name.startswith("stop-recorder-"):
                    t.join(5)
            self.assertEqual(stopped, ["other"])
            self.assertEqual(extra.jobs, {})
            self.assertEqual(len(rec.listeners), 0)        # the stopped job no longer listens


if __name__ == "__main__":
    unittest.main()
