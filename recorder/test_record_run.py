"""record.Recorder.run end to end against a fake trade stream: connect,
subscribe, record, lose the connection, reconnect, stop at --until, flush.
Vendor-neutral (connectors/base.py's StreamSession), no network, no token.

    python -m unittest test_record_run     (from inside recorder/)
"""

import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import record

D0 = "2030-01-02"
SPX = SimpleNamespace(symbol="SPX", root="SPXW")
OPTS = [f"SPXW300102{cp}0{k}000" for k in (4995, 5000, 5005) for cp in "CP"]


def opt(sym):
    return {"symbol": sym, "root": "SPXW", "expiration": D0, "open_interest": 3}


class FakeSession:
    def __init__(self, source, batches):
        self.source, self.batches = source, list(batches)

    async def subscribe(self, options, underlyings):
        self.source.subscriptions.append((list(options), list(underlyings)))

    async def recv(self):
        if not self.batches:
            raise record_error("fake: connection lost")
        await asyncio.sleep(0.01)
        return self.batches.pop(0)(int(time.time() * 1000))

    async def close(self):
        self.source.closed += 1


def record_error(msg):
    from connectors.base import ConnectorError  # config.py put the repo root on sys.path
    return ConnectorError(msg)


class FakeStream:
    """A TradeStream connection: each open_stream() plays two batches of
    events stamped at the time they're received, then drops."""

    def __init__(self, max_symbols=10**9, streams=1):
        self.max_symbols = max_symbols
        self.recorder_streams = streams
        self.subscriptions, self.opened, self.closed = [], 0, 0

    def stream_fits(self, symbols):
        return len(symbols) <= self.max_symbols

    async def open_stream(self):
        self.opened += 1
        return FakeSession(self, [
            lambda now: [{"kind": "option", "symbol": OPTS[2], "ts_ms": now, "price": 1.3, "size": 4,
                          "bid": 1.2, "ask": 1.3, "exch": "C"},
                         {"kind": "tick", "symbol": "SPX", "ts_ms": now, "price": 5000.25},
                         {"kind": "other"}],
            # A replay: stamped well before the subscription went out.
            lambda now: [{"kind": "option", "symbol": OPTS[3], "ts_ms": now - 3_600_000,
                          "price": 1.2, "size": 1, "bid": 1.2, "ask": 1.3, "exch": "C"}],
        ])


class Run(unittest.TestCase):
    def run_recorder(self, stream, seconds=2.5):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "tape.sqlite"
        cfg = SimpleNamespace(expiration=D0, db_path=str(db), ingest_url=None,
                              until_ms=int((time.time() + seconds) * 1000))
        rec = record.Recorder(cfg, [(SPX, D0)], {("SPXW", D0): [opt(s) for s in OPTS]},
                              {"SPX": 5000.0}, stream=stream)
        asyncio.run(rec.run())
        con = sqlite3.connect(db)
        self.addCleanup(con.close)
        return rec, con

    def test_records_reconnects_and_stops(self):
        stream = FakeStream()
        rec, db = self.run_recorder(stream)
        # Dropped after each pair of batches and reconnected (backoff 1s, 2s).
        self.assertGreaterEqual(stream.opened, 2)
        self.assertEqual(stream.closed, stream.opened, "every connection closed")
        # Options and underlyings go to the stream separately.
        self.assertEqual(stream.subscriptions[0], (sorted(OPTS), ["SPX"]))
        # One live print per connection, one replay per connection.
        live = db.execute("SELECT COUNT(*), SUM(size * seen) FROM prints WHERE replay = 0").fetchone()
        replay = db.execute("SELECT COUNT(*) FROM prints WHERE replay = 1").fetchone()[0]
        self.assertEqual(live, (stream.opened, 4 * stream.opened))
        self.assertEqual(replay, stream.opened)
        self.assertEqual(db.execute("SELECT DISTINCT side FROM prints WHERE replay = 0").fetchall(), [("ask",)])
        # Spot written at the final flush.
        self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM spot WHERE symbol = 'SPX'").fetchone()[0], 1)
        # A session row per connection, each ended with its reason.
        reasons = [r for (r,) in db.execute("SELECT end_reason FROM sessions ORDER BY id")]
        self.assertEqual(len(reasons), stream.opened)
        self.assertTrue(all(r and "connection lost" in r for r in reasons[:-1]), reasons)

    def test_trims_to_what_the_stream_can_carry(self):
        # Room for the underlying and two options: the two nearest 5000 stay.
        stream = FakeStream(max_symbols=3)
        self.run_recorder(stream, seconds=0.5)
        options, underlyings = stream.subscriptions[0]
        self.assertEqual(underlyings, ["SPX"])
        self.assertEqual(sorted(options), sorted(OPTS[2:4]))

    def test_shares_the_list_over_several_streams(self):
        # Room for the underlying and two options a stream: three streams
        # carry all six, each with SPX, none twice.
        stream = FakeStream(max_symbols=3, streams=3)
        rec, db = self.run_recorder(stream, seconds=0.8)
        firsts = stream.subscriptions[:3]
        self.assertTrue(all(u == ["SPX"] for _, u in firsts))
        self.assertEqual(sorted(s for o, _ in firsts for s in o), sorted(OPTS))
        # Each stream plays the same two batches (a print of OPTS[2] and an
        # SPX tick): the tick is used from the first stream only.
        ticks = db.execute("SELECT SUM(ticks) FROM spot WHERE symbol = 'SPX'").fetchone()[0]
        self.assertLessEqual(ticks, stream.opened)
        self.assertLess(ticks, stream.opened, "only the first stream's ticks count")
        # A minute counts while every stream is up: no session row was
        # started before all three had connected.
        self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)

    def test_a_far_streams_reconnect_leaves_the_0dte_covered(self):
        # Two streams: the 0DTE on the first, a later expiration on the
        # second. The second dropping ends only the later one's session row.
        D1 = "2030-01-09"
        far = [f"SPXW300109C0{k}000" for k in (4995, 5000)]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = SimpleNamespace(expiration=D0, db_path=str(Path(tmp.name) / "tape.sqlite"), ingest_url=None,
                              until_ms=0)
        rec = record.Recorder(cfg, [(SPX, D0), (SPX, D1)],
                              {("SPXW", D0): [opt(s) for s in OPTS],
                               ("SPXW", D1): [dict(opt(s), expiration=D1) for s in far]},
                              {"SPX": 5000.0}, stream=FakeStream(streams=2))
        self.addCleanup(rec.store.close)
        rec.assigned = [list(OPTS), list(far)]
        rec.place()
        self.assertEqual((rec.silence_s(0), rec.silence_s(1)), (record.SILENCE_S, record.QUIET_SILENCE_S))
        rec.stream_up(0)
        self.assertEqual(set(rec.db_sessions), {D0})        # D1 waits for its stream
        rec.stream_up(1)
        self.assertEqual(set(rec.db_sessions), {D0, D1})
        d0_row = rec.db_sessions[D0]
        rec.stream_down(1, "silent 900s")
        self.assertEqual(rec.db_sessions, {D0: d0_row})
        rec.stream_up(1)
        self.assertEqual(rec.db_sessions[D0], d0_row)
        rec.stream_down(0, "connection lost")
        self.assertEqual(set(rec.db_sessions), {D1})

    def test_overnight_only_the_streams_whose_fronts_trade_keep_the_short_limit(self):
        """Outside regular hours SPY's 0DTE doesn't trade, so a stream with only
        SPY's front waits QUIET_SILENCE_S; one with SPXW's keeps SILENCE_S.
        In regular hours both are front streams, SILENCE_S."""
        from datetime import datetime
        SPY = SimpleNamespace(symbol="SPY", root="SPY")
        spy = [f"SPY300102{cp}00500000" for cp in "CP"]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = SimpleNamespace(expiration=D0, db_path=str(Path(tmp.name) / "tape.sqlite"), ingest_url=None,
                              until_ms=0)
        rec = record.Recorder(cfg, [(SPX, D0), (SPY, D0)],
                              {("SPXW", D0): [opt(s) for s in OPTS],
                               ("SPY", D0): [dict(opt(s), root="SPY") for s in spy]},
                              {"SPX": 5000.0, "SPY": 500.0}, stream=FakeStream(streams=2))
        self.addCleanup(rec.store.close)
        rec.assigned = [list(spy), list(OPTS)]
        rec.place()
        night = datetime(2030, 1, 2, 1, 0, tzinfo=record.ET)      # Wednesday 01:00 ET
        day = datetime(2030, 1, 2, 11, 0, tzinfo=record.ET)
        weekend = datetime(2030, 1, 5, 11, 0, tzinfo=record.ET)   # Saturday
        self.assertEqual([rec.silence_s(i, day) for i in (0, 1)], [record.SILENCE_S] * 2)
        self.assertEqual([rec.silence_s(i, night) for i in (0, 1)], [record.QUIET_SILENCE_S, record.SILENCE_S])
        self.assertEqual(rec.silence_s(0, weekend), record.QUIET_SILENCE_S)
        self.assertTrue(record.regular_hours(datetime(2030, 1, 2, 16, 14, tzinfo=record.ET)))
        self.assertFalse(record.regular_hours(datetime(2030, 1, 2, 16, 15, tzinfo=record.ET)))

    def test_a_missed_expiration_joins_at_the_chain_refresh(self):
        D1 = "2030-01-03"
        later = [s.replace("300102", "300103") for s in OPTS]

        class Chains:
            def chain(self, symbol, expiration):
                syms = OPTS if expiration == D0 else later
                return [{**opt(s), "expiration": expiration} for s in syms]

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = SimpleNamespace(expiration=D0, db_path=str(Path(tmp.name) / "tape.sqlite"), ingest_url=None,
                              until_ms=int((time.time() + 60) * 1000))
        said = []
        for name, value in {"CHAIN_REFRESH_S": 0.05, "log": lambda *p: said.append(" ".join(map(str, p)))}.items():
            old = getattr(record, name)
            setattr(record, name, value)
            self.addCleanup(setattr, record, name, old)

        async def go():
            rec = record.Recorder(cfg, [(SPX, D0)], {("SPXW", D0): [opt(s) for s in OPTS]},
                                  {"SPX": 5000.0}, chains=Chains())
            rec.missed = [(SPX, D1)]
            task = asyncio.create_task(rec.refresh_chain())
            await asyncio.sleep(0.3)
            rec.stop.set()
            await task
            rec.store.close()
            return rec
        rec = asyncio.run(go())
        self.assertEqual(rec.missed, [])
        self.assertIn((SPX, D1), rec.legs)
        self.assertEqual(rec.chains[("SPXW", D1)], sorted(later))
        self.assertTrue(set(later) <= set(rec.subscribed), "the next fit takes it in")
        self.assertTrue(any("fetched 1 expirations that failed earlier (SPXW 2030-01-03)" in m for m in said), said)


class FlakyChains:
    """OptionChains that fail the first `fails` fetches."""

    def __init__(self, fails, error="fake: timed out"):
        self.fails, self.calls, self.error = fails, 0, error

    def chain(self, symbol, expiration):
        self.calls += 1
        if self.calls <= self.fails:
            raise record_error(self.error)
        return [opt(s) for s in OPTS]


class FirstChains(unittest.TestCase):
    """The first chain fetch is retried, not fatal (record.first_chains)."""

    def setUp(self):
        self.said = []
        patches = {"log": lambda *p: self.said.append(" ".join(map(str, p))),
                   "FIRST_CHAIN_RETRY_S": 0.05, "FIRST_CHAIN_RETRY_MAX_S": 0.15}
        for name, value in patches.items():
            old = getattr(record, name)
            setattr(record, name, value)
            self.addCleanup(setattr, record, name, old)

    def fetch(self, chains, until_s=60, stop_after=None):
        async def go():
            stop = asyncio.Event()
            if stop_after is not None:
                asyncio.get_running_loop().call_later(stop_after, stop.set)
            until = int((time.time() + until_s) * 1000)
            return await record.first_chains(chains, [(SPX, D0)], until, stop)
        began = time.monotonic()
        got = asyncio.run(go())
        return got, time.monotonic() - began

    def test_first_try(self):
        got, _ = self.fetch(FlakyChains(0))
        self.assertEqual(len(got[("SPXW", D0)]), len(OPTS))
        self.assertEqual(self.said, [])

    def test_retries_until_it_comes_backing_off_to_the_cap(self):
        chains = FlakyChains(4)
        got, took = self.fetch(chains)
        self.assertEqual(len(got[("SPXW", D0)]), len(OPTS))
        self.assertEqual(chains.calls, 5)
        self.assertEqual([s.rsplit(" ", 1)[1] for s in self.said],
                         ["0.05s", "0.1s", "0.15s", "0.15s"])
        self.assertIn("fake: timed out", self.said[0])
        self.assertGreater(took, 0.4)

    def test_a_rate_limit_waits_minutes_not_seconds(self):
        # Retrying every 30 s kept tastytrade's limit tripped all morning.
        record.RATE_LIMITED_RETRY_S = (0.3, 0.6)
        self.addCleanup(setattr, record, "RATE_LIMITED_RETRY_S", (120, 300))
        chains = FlakyChains(3, "tastytrade /market-data/by-type: over tastytrade's rate limit (429)")
        got, _ = self.fetch(chains)
        self.assertEqual(len(got[("SPXW", D0)]), len(OPTS))
        self.assertEqual([s.rsplit(" ", 1)[1] for s in self.said], ["0.3s", "0.6s", "0.6s"])

    def test_a_stop_ends_the_wait_at_once(self):
        chains = FlakyChains(10**6)
        record.FIRST_CHAIN_RETRY_S = record.FIRST_CHAIN_RETRY_MAX_S = 30
        got, took = self.fetch(chains, stop_after=0.1)
        self.assertIsNone(got)
        self.assertEqual(chains.calls, 1)
        self.assertLess(took, 5)

    def test_gives_up_at_the_stop_time(self):
        chains = FlakyChains(10**6)
        got, took = self.fetch(chains, until_s=0.3)
        self.assertIsNone(got)
        self.assertIn("stop time reached", self.said[-1])
        self.assertLess(took, 2)



class StockTradesOnly(unittest.TestCase):
    """record.main with --stock-trades-only: the stocks' own prints, no
    chains loaded and no options subscribed (another connection records
    those: connectors/base.py STOCK_STREAM)."""

    def run_main(self, **cfg_over):
        from unittest import mock
        nvda = SimpleNamespace(symbol="NVDA", root="NVDA", future=False)
        cfg = SimpleNamespace(combos=[nvda], all_combos=[nvda], expiration=D0, futures=False,
                              own_lines=False, stock_trades_only=True, source="ibkr",
                              stop_on_stdin_close=False, db_path="unused",
                              until_ms=int((time.time() + 3600) * 1000), **cfg_over)
        built = {}

        class Rec:
            def __init__(self, cfg, legs, options, spots, stream=None, chains=None):
                built.update(legs=legs, options=options)
                self.store = SimpleNamespace(set_multiplier=lambda *a: None)

            async def run(self):
                built["underlyings_only"] = self.underlyings_only

        async def no_turn(*a):
            raise AssertionError("a stock-trades-only run loads no chains")

        chains = SimpleNamespace(option_terms=lambda s: {"multiplier": 100.0})
        with mock.patch.object(record, "load_config", lambda: cfg),                 mock.patch.object(record, "lock_tape", lambda path: object()),                 mock.patch.object(record, "connect", lambda c: (SimpleNamespace(), chains, None)),                 mock.patch.object(record, "spot_quotes", lambda q, s: {}),                 mock.patch.object(record, "chain_turn", no_turn),                 mock.patch.object(record, "Recorder", Rec),                 mock.patch.object(record, "log", lambda *a: None):
            asyncio.run(record.main())
        return built

    def test_no_options_and_no_chains(self):
        built = self.run_main()
        self.assertTrue(built["underlyings_only"])
        self.assertEqual([c.symbol for c, _ in built["legs"]], ["NVDA"])
        self.assertEqual(built["options"], {("NVDA", D0): []})


if __name__ == "__main__":
    unittest.main()
