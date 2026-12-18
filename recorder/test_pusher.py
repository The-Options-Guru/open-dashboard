"""pusher.py against a real (in-memory) recorder store, with the upload faked.
No network, no token.

    python -m unittest test_pusher     (from inside recorder/)
"""

import json
import unittest
from types import SimpleNamespace

import pusher
from classify import print_row
import store
from store import Store

EXP = "2026-09-23"
T0 = 1790172000000  # 2026-09-23 13:20:00 UTC, a whole minute
MIN = 60_000


def event(kind, symbol, ts, last, size, bid, ask, exch="C"):
    """A stream event as a connector delivers it (connectors/base.py)."""
    return {"kind": kind, "symbol": symbol, "ts_ms": int(ts), "price": float(last),
            "size": int(size), "bid": float(bid), "ask": float(ask), "exch": exch or None}


def tick(symbol, ts, last, size, bid, ask):
    return print_row(event("option", symbol, ts, last, size, bid, ask), ts)


def tick_on(exch, symbol, ts, last, size, bid, ask):
    return print_row(event("option", symbol, ts, last, size, bid, ask, exch), ts)


class PusherTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db
        self.spx = SimpleNamespace(symbol="SPX", root="SPXW")
        self.spy = SimpleNamespace(symbol="SPY", root="SPY")
        self.cfg = SimpleNamespace(combos=[self.spx, self.spy], db_path=":memory:",
                                   ingest_url="http://x", ingest_token="t")
        self.sent = []
        self._real_post = pusher._post
        pusher._post = lambda cfg, body: self.sent.append(body)

    def tearDown(self):
        pusher._post = self._real_post
        self.store.close()

    def add(self, row, replay=False):
        self.store.add(row, replay)
        self.store.flush()

    def session(self, start, end, roots=("SPXW",)):
        sid = self.store.start_session(EXP, 2, roots)
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (start, end, sid))
        self.db.commit()

    def test_aggregate_columns_and_repeats(self):
        call, put = "SPXW260923C07700000", "SPXW260923P07700000"
        self.add(tick(call, T0 + 1000, 5.0, 3, 4.9, 5.0))   # ask
        self.add(tick(call, T0 + 1000, 5.0, 3, 4.9, 5.0))   # same-ms repeat: a real fill
        self.add(tick(call, T0 + 2000, 4.95, 1, 4.9, 5.0))  # mid
        self.add(tick(put, T0 + 3000, 2.0, 4, 2.0, 2.1))    # bid
        self.add(tick(put, T0 + MIN + 1, 2.0, 7, 2.0, 2.1))  # next minute
        got = pusher.aggregate(self.db, "SPXW", EXP, T0, T0 + 2 * MIN)
        #            strike  cAsk nAsk mid nBid bid none  pAsk nAsk mid nBid bid none
        self.assertEqual(got[T0], [[7700, 6, 0, 1, 0, 0, 0, 0, 0, 0, 0, 4, 0]])
        self.assertEqual(got[T0 + MIN][0][11], 7)

    def test_root_filter_excludes_other_roots(self):
        # "SPX" is a prefix of "SPXW": asking for the monthly root must not
        # sweep in the weeklies, and vice versa.
        self.add(tick("SPXW260923C07700000", T0 + 1000, 5.0, 9, 4.9, 5.0))
        self.assertEqual(pusher.aggregate(self.db, "SPX", EXP, T0, T0 + MIN), {})
        self.add(tick("SPX260923C07700000", T0 + 2000, 5.0, 4, 4.9, 5.0))
        self.assertEqual(pusher.aggregate(self.db, "SPXW", EXP, T0, T0 + MIN)[T0][0][1], 9)

    def test_quiet_covered_minute_is_sent_empty_uncovered_is_absent(self):
        # Connected 13:20:30 to 13:23:10: full minutes 13:21 and 13:22 only.
        self.session(T0 + 30_000, T0 + 3 * MIN + 10_000)
        self.assertEqual(pusher.covered_minutes(self.db, "SPXW", EXP, T0, T0 + 10 * MIN), {T0 + MIN, T0 + 2 * MIN})
        mins = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + 10 * MIN)
        self.assertEqual([m["minuteMs"] for m in mins], [T0 + MIN, T0 + 2 * MIN])
        self.assertTrue(all(m["strikes"] == [] for m in mins))

    def test_a_minute_with_prints_not_covered_whole_is_partial(self):
        # Connected 13:20:00-13:21:20, dropped, back 13:21:50-13:24:00: 13:21
        # has prints from both sides of the drop but no session covers it.
        self.session(T0, T0 + MIN + 20_000)
        self.session(T0 + MIN + 50_000, T0 + 4 * MIN)
        call = "SPXW260923C07700000"
        for ts in (T0 + 5_000, T0 + MIN + 10_000, T0 + MIN + 55_000, T0 + 2 * MIN + 5_000):
            self.add(tick(call, ts, 5.0, 1, 4.9, 5.0))
        mins = {m["minuteMs"]: m for m in pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + 4 * MIN)}
        self.assertEqual(sorted(mins), [T0, T0 + MIN, T0 + 2 * MIN, T0 + 3 * MIN])
        self.assertEqual([m for m in mins if mins[m].get("partial")], [T0 + MIN])
        self.assertNotIn("partial", mins[T0])
        self.assertNotIn("partial", mins[T0 + 3 * MIN])  # quiet but covered: empty, whole

    def test_watermark_advances_and_resends_recent(self):
        self.session(T0, T0 + 10 * MIN)
        now = T0 + 6 * MIN + 10_000
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spx, EXP, now), 6)  # 13:20..13:25
        self.sent.clear()
        # Two minutes later: resends the last RESEND_MINUTES plus the two new.
        pusher.push_expiration(self.db, self.cfg, self.spx, EXP, now + 2 * MIN)
        sent = [m["minuteMs"] for m in self.sent[0]["minutes"]]
        self.assertEqual(sent[0], T0 + (6 - pusher.RESEND_MINUTES) * MIN)
        self.assertEqual(sent[-1], T0 + 7 * MIN)

    def test_failed_upload_keeps_watermark(self):
        self.session(T0, T0 + 10 * MIN)
        def fail(cfg, body):
            raise RuntimeError("503")
        pusher._post = fail
        with self.assertRaises(RuntimeError):
            pusher.push_expiration(self.db, self.cfg, self.spx, EXP, T0 + 5 * MIN + 10_000)
        self.assertIsNone(self.db.execute("SELECT through_ms FROM uploads").fetchone())

    def test_finished_day_stops_at_its_last_data(self):
        self.session(T0, T0 + 3 * MIN)
        # Pushing long after the day ended sends its 3 minutes once, then nothing.
        later = T0 + 20 * 3600_000
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spx, EXP, later), 3)
        # Watermark sits at the end of the data, not at "now" -- through the
        # minute containing the last data (inclusive, so a print stamped on a
        # minute boundary is never cut off) -- so the day reads as fully
        # uploaded and later pushes skip it without a request.
        self.assertEqual(self.db.execute("SELECT through_ms FROM uploads").fetchone()[0], T0 + 4 * MIN)
        self.sent.clear()
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spx, EXP, later + MIN), 0)
        self.assertEqual(self.sent, [])

    def test_final_push_includes_the_last_partial_minute(self):
        # Recording stopped at 13:23:00.2 with a print in that last instant.
        self.session(T0, T0 + 3 * MIN + 200)
        self.add(tick("SPXW260923C07700000", T0 + 3 * MIN + 100, 5.0, 2, 4.9, 5.0))
        stop = T0 + 3 * MIN + 300
        # A normal push 0.3s after stopping: the 5s grace holds back 13:22 and 13:23.
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spx, EXP, stop), 2)
        self.sent.clear()
        pusher.push_expiration(self.db, self.cfg, self.spx, EXP, stop, final=True)
        self.assertIn(T0 + 3 * MIN, [m["minuteMs"] for m in self.sent[0]["minutes"]])

    def test_progress_is_per_target(self):
        # Uploading to one server must not mark the minutes done for another.
        self.session(T0, T0 + 5 * MIN)
        later = T0 + 3600_000
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spx, EXP, later), 5)
        prod = SimpleNamespace(**{**vars(self.cfg), "ingest_url": "https://prod"})
        self.assertEqual(pusher.push_expiration(self.db, prod, self.spx, EXP, later), 5)

    def test_coverage_is_per_root(self):
        # A session subscribed to SPXW only must not make SPY minutes look
        # "recorded, nothing traded" -- they were never recorded.
        self.session(T0, T0 + 3 * MIN, roots=("SPXW",))
        self.assertEqual(pusher.covered_minutes(self.db, "SPY", EXP, T0, T0 + 10 * MIN), set())
        self.assertEqual(len(pusher.covered_minutes(self.db, "SPXW", EXP, T0, T0 + 10 * MIN)), 3)
        # A session subscribed to both covers both.
        self.session(T0 + 5 * MIN, T0 + 7 * MIN, roots=("SPXW", "SPY"))
        self.assertEqual(pusher.covered_minutes(self.db, "SPY", EXP, T0, T0 + 10 * MIN),
                         {T0 + 5 * MIN, T0 + 6 * MIN})

    def test_legacy_session_without_roots_means_spxw_only(self):
        # Rows written before sessions.roots existed are NULL: SPXW, nothing else.
        self.session(T0, T0 + 2 * MIN)
        self.db.execute("UPDATE sessions SET roots = NULL")
        self.db.commit()
        self.assertEqual(len(pusher.covered_minutes(self.db, "SPXW", EXP, T0, T0 + 10 * MIN)), 2)
        self.assertEqual(pusher.covered_minutes(self.db, "SPY", EXP, T0, T0 + 10 * MIN), set())

    def test_root_match_is_exact_in_the_roots_list(self):
        # "SPX" must not match a session whose roots are "SPXW".
        self.session(T0, T0 + 2 * MIN, roots=("SPXW",))
        self.assertEqual(pusher.covered_minutes(self.db, "SPX", EXP, T0, T0 + 10 * MIN), set())

    def test_each_combo_uploads_as_itself(self):
        self.session(T0, T0 + 2 * MIN, roots=("SPXW", "SPY"))
        self.add(tick("SPXW260923C07700000", T0 + 1000, 5.0, 3, 4.9, 5.0))
        self.add(tick("SPY260923C00770000", T0 + 2000, 1.0, 50, 0.99, 1.0))
        pusher.push_expiration(self.db, self.cfg, self.spx, EXP, T0 + 3600_000)
        pusher.push_expiration(self.db, self.cfg, self.spy, EXP, T0 + 3600_000)
        by_root = {b["root"]: b for b in self.sent}
        self.assertEqual(by_root["SPXW"]["symbol"], "SPX")
        self.assertEqual(by_root["SPY"]["symbol"], "SPY")
        spy_first = by_root["SPY"]["minutes"][0]["strikes"]
        self.assertEqual(spy_first, [[770, 50, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]])
        self.assertEqual(by_root["SPXW"]["minutes"][0]["strikes"][0][0], 7700)
        # Separate watermarks, one per root.
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM uploads").fetchone()[0], 2)

    def test_spy_on_a_spxw_only_day_sends_nothing(self):
        # The first run after this change backfills every recent day for SPY.
        # Days recorded before SPY was added must produce no request at all.
        self.session(T0, T0 + 5 * MIN)
        self.add(tick("SPXW260923C07700000", T0 + 1000, 5.0, 3, 4.9, 5.0))
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, self.spy, EXP, T0 + 3600_000), 0)
        self.assertEqual(self.sent, [])

    def test_chunks_long_backlogs(self):
        self.session(T0, T0 + 300 * MIN)
        pusher.push_expiration(self.db, self.cfg, self.spx, EXP, T0 + 300 * MIN + 10_000)
        self.assertEqual([len(b["minutes"]) for b in self.sent], [60] * 5)

    def test_premium_rows_mirror_the_contract_rows(self):
        call, put = "SPXW260923C07700000", "SPXW260923P07700000"
        self.add(tick(call, T0 + 1000, 5.0, 3, 4.9, 5.0))   # ask: 3 x 5.00 x 100
        self.add(tick(call, T0 + 1000, 5.0, 3, 4.9, 5.0))   # a repeat fill: counted again
        self.add(tick(call, T0 + 2000, 4.95, 1, 4.9, 5.0))  # mid
        self.add(tick(put, T0 + 3000, 2.0, 4, 2.0, 2.1))    # bid
        got = pusher.aggregate_premium(self.db, "SPXW", EXP, T0, T0 + MIN)
        #            strike  cAsk  nAsk mid  nBid bid none  pAsk nAsk mid nBid bid  none
        self.assertEqual(got[T0], [[7700, 3000, 0, 495, 0, 0, 0, 0, 0, 0, 0, 800, 0]])
        # An E-mini option is 50 a point.
        self.assertEqual(pusher.aggregate_premium(self.db, "SPXW", EXP, T0, T0 + MIN, 50)[T0][0][1], 1500)
        self.session(T0, T0 + MIN)
        m = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + MIN)[0]
        self.assertEqual(m["premStrikes"], got[T0])
        self.assertEqual(m["pkgPremStrikes"], [])

    def test_spread_leg_premium(self):
        # Two 20-lot legs in one millisecond: a package (find_packages).
        c1, c2 = "SPXW260923C07700000", "SPXW260923C07710000"
        self.add(tick(c1, T0 + 1000, 5.0, 20, 4.9, 5.0))
        self.add(tick(c2, T0 + 1000, 3.0, 20, 3.0, 3.1))
        self.session(T0, T0 + MIN)
        m = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + MIN)[0]
        self.assertEqual(m["pkgPremStrikes"], [[7700, 10000] + [0] * 11, [7710, 0, 0, 0, 0, 6000] + [0] * 7])
        self.assertEqual(m["pkgStrikes"], [[7700, 20] + [0] * 11, [7710, 0, 0, 0, 0, 20] + [0] * 7])

    def test_a_backlog_never_holds_up_a_current_expiration(self):
        import os
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "tape.sqlite")
        st = Store(path)
        old, today = "2026-09-22", EXP
        for exp, start in ((old, T0 - 86_400_000), (today, T0)):
            sid = st.start_session(exp, 2, ("SPXW",))
            st.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?",
                          (start, start + 30 * MIN, sid))
        now = T0 + 30 * MIN + 10_000
        cfg = SimpleNamespace(**{**vars(self.cfg), "db_path": path, "combos": [self.spx]})
        # Today's is up to date (a recent watermark, the current format);
        # yesterday's has never gone up.
        st.db.execute("INSERT INTO uploads VALUES (?, 'SPXW', ?, ?)", (cfg.ingest_url, today, now - 2 * MIN))
        st.db.execute("INSERT INTO upload_format VALUES (?, ?)", (cfg.ingest_url, pusher.UPLOAD_FORMAT))
        st.db.commit()
        st.close()
        budget = pusher.CATCH_UP_BUDGET_S
        pusher.CATCH_UP_BUDGET_S = -1           # the budget already spent
        self.addCleanup(setattr, pusher, "CATCH_UP_BUDGET_S", budget)
        pusher.push_once(cfg, now)
        self.assertEqual([b["expiration"] for b in self.sent], [today], "today's went, the backlog waited")
        self.sent.clear()
        pusher.CATCH_UP_BUDGET_S = budget
        pusher.push_once(cfg, now)
        self.assertIn(old, [b["expiration"] for b in self.sent], "and goes when there is time")

    def test_a_new_upload_format_resends_once(self):
        self.session(T0, T0 + 10 * MIN)
        cfg = SimpleNamespace(**{**vars(self.cfg), "combos": [self.spx]})
        now = T0 + 10 * MIN + 10_000
        pusher.push_expiration(self.db, cfg, self.spx, EXP, now)
        # As if those went up from an older recorder: watermark set, no format row.
        self.db.execute("DELETE FROM upload_format")
        self.db.commit()
        self.sent.clear()
        pusher._catch_up_format(self.db, cfg)
        pusher.push_expiration(self.db, cfg, self.spx, EXP, now)
        self.assertEqual(sum(len(b["minutes"]) for b in self.sent), 10, "the whole day again")
        self.sent.clear()
        pusher._catch_up_format(self.db, cfg)
        pusher.push_expiration(self.db, cfg, self.spx, EXP, now)
        self.assertEqual(self.sent, [], "only once")


if __name__ == "__main__":
    unittest.main()


class FlagTest(unittest.TestCase):
    """flag_orders(): one large order out of many fills, sized in premium."""

    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add
    session = PusherTest.session

    CALL = "SPXW260923C07700000"
    PUT = "SPXW260923P07650000"

    def test_same_ms_fills_of_one_contract_are_one_order(self):
        ts = T0 + 1500
        self.add(tick(self.CALL, ts, 10.0, 100, 9.9, 10.0))  # ask
        self.add(tick(self.CALL, ts, 10.0, 100, 9.9, 10.0))  # repeat: a real fill (seen = 2)
        self.add(tick(self.CALL, ts, 10.1, 50, 9.9, 10.0))   # through the ask, still bought
        got = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000)
        self.assertEqual(list(got), [T0])
        (f,) = got[T0]
        self.assertEqual((f["contracts"], f["bought"], f["sold"], f["unclassified"]), (250, 250, 0, 0))
        self.assertEqual(f["premium"], round((10.0 * 200 + 10.1 * 50) * 100))
        self.assertAlmostEqual(f["vwap"], (10.0 * 200 + 10.1 * 50) / 250, places=4)
        self.assertEqual((f["right"], f["strike"], f["tsMs"], f["fills"]), ("C", 7700, ts, 3))

    def test_premium_uses_the_contract_size(self):
        """An E-mini option is 50 x the future, not 100 x (store.terms)."""
        es = "ESW260923C07700000"
        self.add(tick(es, T0 + 1500, 20.0, 150, 19.75, 20.0))
        self.store.set_multiplier("/ES", 50)
        mult = store.multiplier(self.db, "/ES")
        self.assertEqual((mult, store.multiplier(self.db, "SPX")), (50.0, 100.0))
        got = pusher.flag_orders(self.db, "ESW", EXP, T0, T0 + MIN, min_premium=100_000, mult=mult)
        (f,) = got[T0]
        self.assertEqual((f["premium"], f["vwap"]), (20.0 * 150 * 50, 20.0))
        # Priced as a stock option it would be twice that.
        (g,) = pusher.flag_orders(self.db, "ESW", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertEqual(g["premium"], 20.0 * 150 * 100)

    def test_floor_and_grouping_boundaries(self):
        self.add(tick(self.CALL, T0 + 1000, 10.0, 99, 9.9, 10.0))   # $99,000 -- under
        self.add(tick(self.CALL, T0 + 2000, 10.0, 60, 9.9, 10.0))   # $60k …
        self.add(tick(self.CALL, T0 + 2001, 10.1, 60, 9.9, 10.0))   # … and ~$60k 1 ms later at another price: not one order
        self.add(tick(self.PUT, T0 + 3000, 5.0, 150, 5.0, 5.1))     # $75k put …
        self.add(tick(self.CALL, T0 + 3000, 10.0, 30, 9.9, 10.0))   # … + $30k call same ms: different contracts
        self.add(tick(self.CALL, T0 + 4000, 10.0, 100, 9.9, 10.0))  # exactly $100k -- at the floor, in
        got = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000)
        self.assertEqual([f["tsMs"] for f in got.get(T0, [])], [T0 + 4000])

    def test_mid_is_unclassified_never_split(self):
        self.add(tick(self.PUT, T0 + 1000, 5.05, 300, 5.0, 5.1))   # exact mid
        self.add(tick(self.PUT, T0 + 1000, 5.0, 100, 5.0, 5.1))    # bid
        (f,) = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertEqual((f["bought"], f["sold"], f["unclassified"]), (0, 100, 300))
        self.assertEqual(f["bought"] + f["sold"] + f["unclassified"], f["contracts"])

    def test_exchanges_counted_for_sweeps(self):
        spy = "SPY260923C00660000"
        # Four fills, two of them on Cboe: three exchanges, not four.
        for exch, size in (("C", 200), ("X", 150), ("Q", 250), ("C", 100)):
            self.add(tick_on(exch, spy, T0 + 7, 2.0, size, 1.99, 2.0))
        (f,) = pusher.flag_orders(self.db, "SPY", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertEqual((f["exchanges"], f["contracts"], f["fills"]), (3, 700, 4))

    def test_identical_fills_on_two_exchanges_count_as_two_exchanges(self):
        # docs/tape-notes.md 6.15 item 3: exch is in the store's key now, so
        # identical fills on two exchanges are two rows, not one row seen
        # twice -- and contracts come out the same either way.
        spy = "SPY260923C00660000"
        self.add(tick_on("C", spy, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.add(tick_on("X", spy, T0 + 7, 2.0, 300, 1.99, 2.0))
        (f,) = pusher.flag_orders(self.db, "SPY", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertEqual((f["exchanges"], f["contracts"], f["fills"]), (2, 600, 2))

    def test_root_filter_and_largest_first(self):
        self.add(tick("SPY260923C00660000", T0 + 5, 20.0, 500, 19.9, 20.0))  # SPY, not SPXW
        self.add(tick(self.CALL, T0 + 10, 10.0, 200, 9.9, 10.0))
        self.add(tick(self.PUT, T0 + 20, 10.0, 400, 9.9, 10.0))
        got = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertEqual([f["contracts"] for f in got], [400, 200])

    def test_every_sent_minute_carries_flags_even_when_empty(self):
        self.session(T0, T0 + 3 * MIN)
        self.add(tick(self.CALL, T0 + MIN + 5, 10.0, 500, 9.9, 10.0))
        mins = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + 3 * MIN)
        self.assertEqual([m["minuteMs"] for m in mins], [T0, T0 + MIN, T0 + 2 * MIN])
        self.assertEqual([len(m["flags"]) for m in mins], [0, 1, 0])
        self.assertTrue(all("flags" in m for m in mins))


class PackageTest(unittest.TestCase):
    """Multi-leg packages (docs/tape-notes.md 6.15 item 1): same ms, same size,
    different contracts, one exchange each -> legs of one spread."""

    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add

    C1, C2 = "SPXW260923C07695000", "SPXW260923C07700000"
    P1, P2 = "SPXW260923P07715000", "SPXW260923P07720000"

    def flags(self, root="SPXW", floor=100_000):
        return pusher.flag_orders(self.db, root, EXP, T0, T0 + MIN, min_premium=floor).get(T0, [])

    def test_same_ms_same_size_across_contracts_is_one_package(self):
        ts = T0 + 37_000
        for sym, px in ((self.C1, 12.0), (self.C2, 9.0), (self.P1, 6.0), (self.P2, 8.0)):
            self.add(tick(sym, ts, px, 739, px - 0.1, px + 0.1))
        got = self.flags()
        self.assertEqual(len(got), 4)
        total = round((12 + 9 + 6 + 8) * 739 * 100)
        self.assertEqual({(f["pkgLegs"], f["pkgPremium"], f["contracts"], f["tsMs"]) for f in got},
                         {(4, total, 739, ts)})

    def test_different_size_or_ms_does_not_group(self):
        self.add(tick(self.C1, T0 + 1000, 20.0, 100, 19.9, 20.1))  # $200k
        self.add(tick(self.C2, T0 + 1000, 20.0, 101, 19.9, 20.1))  # same ms, one more lot
        self.add(tick(self.P1, T0 + 2000, 20.0, 100, 19.9, 20.1))  # same size, next ms …
        self.add(tick(self.P2, T0 + 2001, 20.0, 100, 19.9, 20.1))  # … and 1 ms later
        got = self.flags()
        self.assertEqual(len(got), 4)
        self.assertTrue(all("pkgLegs" not in f and "pkgPremium" not in f for f in got))

    def test_package_over_the_floor_is_flagged_when_no_leg_is(self):
        self.add(tick(self.C1, T0 + 500, 6.0, 100, 5.9, 6.1))  # $60k
        self.add(tick(self.P1, T0 + 500, 5.0, 100, 4.9, 5.1))  # $50k: $110k together
        self.add(tick(self.C2, T0 + 900, 6.0, 100, 5.9, 6.1))  # $60k alone: not a flag
        got = self.flags()
        self.assertEqual(sorted(f["strike"] for f in got), [7695, 7715])
        self.assertTrue(all(f["pkgPremium"] == 110_000 and f["pkgLegs"] == 2 for f in got))
        # …and it's the package's total a higher floor is held against.
        self.assertEqual(self.flags(floor=110_001), [])

    def test_small_legs_are_not_grouped(self):
        n = pusher.PACKAGE_MIN_LEG - 1
        # Both are flags on their own (deep in the money), so both reach the
        # grouping step -- where their size is too common to trust a match on.
        self.add(tick(self.C1, T0 + 500, 120.0, n, 119.9, 120.1))
        self.add(tick(self.C2, T0 + 500, 115.0, n, 114.9, 115.1))
        got = self.flags()
        self.assertEqual(sorted(f["strike"] for f in got), [7695, 7700])
        self.assertTrue(all("pkgLegs" not in f for f in got))

    def test_a_multi_exchange_leg_is_a_separate_order(self):
        spy1, spy2 = "SPY260923C00660000", "SPY260923C00665000"
        self.add(tick_on("C", spy1, T0 + 7, 20.0, 100, 19.9, 20.1))
        self.add(tick_on("X", spy2, T0 + 7, 10.0, 60, 9.9, 10.1))
        self.add(tick_on("Q", spy2, T0 + 7, 10.0, 40, 9.9, 10.1))  # 100 lots over two exchanges
        got = self.flags(root="SPY")
        self.assertEqual([f["strike"] for f in got], [660, 665])
        self.assertTrue(all("pkgLegs" not in f for f in got))

    def test_legs_stay_together_in_the_minute_order(self):
        self.add(tick(self.C1, T0 + 100, 30.0, 100, 29.9, 30.1))  # $300k single
        self.add(tick(self.C2, T0 + 200, 15.0, 100, 14.9, 15.1))  # $150k …
        self.add(tick(self.P1, T0 + 200, 20.0, 100, 19.9, 20.1))  # … + $200k = $350k package
        got = self.flags()
        self.assertEqual([f["strike"] for f in got], [7715, 7700, 7695])



class SplitTest(unittest.TestCase):
    """merge_splits() (docs/tape-notes.md 6.15 item 2): one order routed in pieces
    a few ms apart, same contract, same price -> one flag."""

    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add

    PUT = "SPXW260923P07750000"
    CALL = "SPXW260923C07800000"

    def flags(self, start=T0, end=T0 + MIN, floor=100_000):
        got = pusher.flag_orders(self.db, "SPXW", EXP, start, end, min_premium=floor)
        return [f for m in sorted(got) for f in got[m]]

    def test_pieces_at_one_price_merge(self):
        # The 15:48 example: 250 + 650 + 550 lots at $44.70 within 200 ms.
        for dt, n in ((0, 250), (90, 650), (200, 550)):
            self.add(tick_on("C" if dt else "X", self.PUT, T0 + 1000 + dt, 44.70, n, 44.6, 44.7))
        (f,) = self.flags()
        self.assertEqual((f["tsMs"], f["contracts"], f["fills"], f["exchanges"]), (T0 + 1000, 1450, 3, 2))
        self.assertEqual(f["premium"], round(44.70 * 1450 * 100))
        self.assertEqual((f["bought"], f["sold"], f["unclassified"]), (1450, 0, 0))
        self.assertAlmostEqual(f["vwap"], 44.70, places=4)

    def test_pieces_chain_piece_to_piece(self):
        # 0, 250, 500: each within the window of the one before, so one
        # order even though the last is 500 ms after the first.
        w = pusher.SPLIT_WINDOW_MS
        for i in range(3):
            self.add(tick(self.PUT, T0 + 1000 + i * w, 44.70, 100, 44.6, 44.7))
        self.assertEqual([f["contracts"] for f in self.flags()], [300])

    def test_a_gap_over_the_window_starts_a_new_order(self):
        w = pusher.SPLIT_WINDOW_MS
        self.add(tick(self.PUT, T0 + 1000, 44.70, 300, 44.6, 44.7))
        self.add(tick(self.PUT, T0 + 1000 + w + 1, 44.70, 300, 44.6, 44.7))
        self.assertEqual([f["contracts"] for f in self.flags()], [300, 300])

    def test_another_price_or_contract_does_not_merge(self):
        self.add(tick(self.PUT, T0 + 1000, 44.70, 300, 44.6, 44.7))
        self.add(tick(self.PUT, T0 + 1050, 44.60, 300, 44.6, 44.7))   # same contract, other price
        self.add(tick(self.CALL, T0 + 1060, 44.70, 300, 44.6, 44.7))  # same price, other contract
        self.assertEqual(sorted(f["tsMs"] for f in self.flags()), [T0 + 1000, T0 + 1050, T0 + 1060])

    def test_small_pieces_are_not_merged(self):
        # Deep in the money, so the small piece is a flag on its own and is
        # read at all -- the size guard is what keeps it apart, not the floor.
        n = pusher.SPLIT_MIN_PIECE - 1
        self.add(tick(self.PUT, T0 + 1000, 120.0, 300, 119.9, 120.0))
        self.add(tick(self.PUT, T0 + 1050, 120.0, n, 119.9, 120.0))
        self.assertEqual(sorted(f["contracts"] for f in self.flags()), [n, 300])

    def test_pieces_under_the_floor_are_judged_on_their_total(self):
        self.add(tick(self.PUT, T0 + 1000, 44.70, 15, 44.6, 44.7))  # $67k
        self.add(tick(self.PUT, T0 + 1100, 44.70, 15, 44.6, 44.7))  # $67k: $134k together
        (f,) = self.flags()
        self.assertEqual((f["contracts"], f["tsMs"]), (30, T0 + 1000))

    def test_a_package_leg_is_not_merged_into_a_split(self):
        other = "SPXW260923P07700000"
        self.add(tick(self.PUT, T0 + 1000, 44.70, 300, 44.6, 44.7))  # single order
        self.add(tick(self.PUT, T0 + 1100, 44.70, 300, 44.6, 44.7))  # leg of a package …
        self.add(tick(other, T0 + 1100, 20.00, 300, 19.9, 20.1))     # … with this leg
        got = self.flags()
        self.assertEqual(sorted((f["tsMs"], f["contracts"], f.get("pkgLegs")) for f in got if f["strike"] == 7750),
                         [(T0 + 1000, 300, None), (T0 + 1100, 300, 2)])

    def test_a_split_across_a_minute_goes_with_its_first_piece_either_way(self):
        # Reading minute by minute must give what reading the whole span
        # gives, or a re-sent minute would move an order between minutes.
        w = pusher.SPLIT_WINDOW_MS
        edge = T0 + MIN
        # -300, -50 and +100 chain into one order that crosses the minute;
        # +351 is more than a window after +100, so it is its own.
        for dt in (-w - 50, -50, 100, 100 + w + 1):
            self.add(tick(self.PUT, edge + dt, 44.70, 100, 44.6, 44.7))
        whole = self.flags(T0, T0 + 2 * MIN)
        parts = self.flags(T0, edge) + self.flags(edge, T0 + 2 * MIN)
        self.assertEqual(whole, parts)
        self.assertEqual([(f["tsMs"], f["contracts"]) for f in whole],
                         [(edge - w - 50, 300), (edge + 100 + w + 1, 100)])


class PackageRowsPutTest(unittest.TestCase):
    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add

    def test_put_legs_land_in_the_put_columns(self):
        self.add(tick("SPXW260923C07700000", T0 + 500, 9.0, 40, 8.9, 9.0))   # call leg, bought
        self.add(tick("SPXW260923P07700000", T0 + 500, 7.0, 40, 7.0, 7.1))   # put leg, sold
        (m,) = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + MIN)
        (r,) = m["pkgStrikes"]
        width = len(pusher.SIDES)
        call = r[1:1 + width]
        put = r[1 + width:]
        self.assertEqual((call[pusher.SIDES.index("ask")], sum(call)), (40, 40))
        self.assertEqual((put[pusher.SIDES.index("bid")], sum(put)), (40, 40))


class ExchangeKeyTest(unittest.TestCase):
    """store.py's key includes exch (docs/tape-notes.md 6.15 item 3)."""

    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add

    SPY = "SPY260923C00660000"

    def rows(self):
        return self.db.execute("SELECT exch, seen FROM prints ORDER BY exch").fetchall()

    def test_repeats_on_one_exchange_still_fold(self):
        self.add(tick_on("C", self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.add(tick_on("C", self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.assertEqual(self.rows(), [("C", 2)])

    def test_a_missing_exchange_is_stored_as_empty_so_repeats_fold(self):
        # NULL would make every repeat a new row (NULLs are distinct in a
        # unique key), and a replay could never be recognised.
        self.add(tick_on("", self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.add(tick_on("", self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.add(tick_on("", self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0), replay=True)
        self.assertEqual(self.rows(), [("", 2)])

    def test_contracts_are_the_same_whichever_way_arrivals_are_split(self):
        for exch in ("C", "X", "C"):
            self.add(tick_on(exch, self.SPY, T0 + 7, 2.0, 300, 1.99, 2.0))
        self.assertEqual(self.rows(), [("C", 2), ("X", 1)])
        (row,) = pusher.aggregate(self.db, "SPY", EXP, T0, T0 + MIN)[T0]
        self.assertEqual(row[1], 900)  # callAsk

    def test_an_old_tape_is_rekeyed_on_open(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE prints (symbol TEXT NOT NULL, ts_ms INTEGER NOT NULL, price REAL NOT NULL,
            size INTEGER NOT NULL, bid REAL, ask REAL, expiration TEXT NOT NULL, right TEXT NOT NULL,
            strike REAL NOT NULL, exch TEXT, side TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 1,
            replay INTEGER NOT NULL DEFAULT 0, rx_ms INTEGER NOT NULL);
            CREATE UNIQUE INDEX prints_tuple ON prints (symbol, ts_ms, price, size, bid, ask);
            CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, started_ms INTEGER NOT NULL,
            ended_ms INTEGER, expiration TEXT NOT NULL, symbols INTEGER NOT NULL, end_reason TEXT);""")
        store.migrate(db)
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertIn("prints_key", names)
        self.assertNotIn("prints_tuple", names)


class PackageRowsTest(unittest.TestCase):
    """build_minutes()' pkgStrikes: the contracts that were package legs,
    per strike and side, so the heatmap can separate them."""

    setUp = PusherTest.setUp
    tearDown = PusherTest.tearDown
    add = PusherTest.add
    session = PusherTest.session

    C1, C2 = "SPXW260923C07695000", "SPXW260923C07700000"

    def test_legs_are_counted_by_strike_and_side_and_singles_are_not(self):
        self.session(T0, T0 + 2 * MIN)
        self.add(tick(self.C1, T0 + 500, 12.0, 50, 11.9, 12.0))    # leg, at the ask
        self.add(tick(self.C2, T0 + 500, 9.0, 50, 9.0, 9.1))       # leg, at the bid
        self.add(tick(self.C1, T0 + 900, 12.0, 7, 11.9, 12.0))     # a single 7-lot at the same strike
        self.add(tick(self.C2, T0 + MIN + 1, 9.05, 400, 9.0, 9.1))  # a single order next minute
        mins = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + 2 * MIN)
        self.assertTrue(all("pkgStrikes" in m for m in mins))
        width = len(pusher.SIDES)
        ask, bid = 1 + pusher.SIDES.index("ask"), 1 + pusher.SIDES.index("bid")
        pkg = {r[0]: r for r in mins[0]["pkgStrikes"]}
        self.assertEqual(sorted(pkg), [7695, 7700])
        self.assertEqual((pkg[7695][ask], sum(pkg[7695][1:])), (50, 50))
        self.assertEqual((pkg[7700][bid], sum(pkg[7700][1:])), (50, 50))
        self.assertTrue(all(len(r) == 1 + 2 * width for r in pkg.values()))
        self.assertEqual(mins[1]["pkgStrikes"], [])
        # A subset of the totals: every package count is <= the strike's total.
        totals = {r[0]: r for r in mins[0]["strikes"]}
        for k, r in pkg.items():
            self.assertTrue(all(a <= b for a, b in zip(r[1:], totals[k][1:])))
        self.assertEqual(sum(totals[7695][1:]), 57)

    def test_a_split_beside_a_package_leaves_both_intact(self):
        # One contract, a split order and a package leg 200 ms apart at one
        # price: the split merges, the leg stays in its package.
        self.add(tick(self.C1, T0 + 500, 12.0, 50, 11.9, 12.0))
        self.add(tick(self.C2, T0 + 500, 9.0, 50, 9.0, 9.1))
        self.add(tick(self.C1, T0 + 100, 12.0, 300, 11.9, 12.0))  # a split order at the leg's price …
        self.add(tick(self.C1, T0 + 300, 12.0, 300, 11.9, 12.0))  # … whose pieces chain up to it
        (m,) = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + MIN)
        pkg = {r[0]: sum(r[1:]) for r in m["pkgStrikes"]}
        self.assertEqual(pkg, {7695: 50, 7700: 50})
        self.assertEqual(sorted((f["contracts"], f.get("pkgLegs")) for f in m["flags"]), [(50, 2), (50, 2), (600, None)])


class SpotTest(unittest.TestCase):
    """The underlying's price: per-second medians in the store, a spot per
    minute and per flag in the upload."""
    CALL = "SPXW260923C07700000"

    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db

    def tearDown(self):
        self.store.close()

    def spot(self, ts, price, symbol="SPX"):
        self.store.add_tick({"symbol": symbol, "ts_ms": ts, "price": price, "rx_ms": ts})

    def rows(self):
        return self.db.execute("SELECT symbol, sec_ms, price, ticks FROM spot ORDER BY symbol, sec_ms").fetchall()

    def test_second_is_the_median_so_one_stray_print_cant_move_it(self):
        for ts, px in ((T0 + 10, 700.0), (T0 + 20, 700.1), (T0 + 30, 650.0)):  # 650: a late print
            self.spot(ts, px, "SPY")
        self.store.flush(final=True)
        self.assertEqual(self.rows(), [("SPY", T0, 700.0, 3)])

    def test_even_count_median_averages_the_middle_two(self):
        for i, px in enumerate((1.0, 2.0, 4.0, 10.0)):
            self.spot(T0 + i, px)
        self.store.flush(final=True)
        self.assertEqual(self.rows()[0][2], 3.0)

    def test_a_second_is_held_until_complete(self):
        self.spot(T0 + 100, 7700.0)
        # Just before the hold ends: nothing written, tick still queued.
        self.store.flush(now_ms=T0 + 1000 + store.SPOT_HOLD_MS - 1)
        self.assertEqual(self.rows(), [])
        self.spot(T0 + 900, 7702.0)
        self.store.flush(now_ms=T0 + 1000 + store.SPOT_HOLD_MS)
        self.assertEqual(self.rows(), [("SPX", T0, 7701.0, 2)])

    def test_spot_by_minute_takes_the_last_second(self):
        self.spot(T0 + 1_000, 7700.0)
        self.spot(T0 + 59_000, 7705.0)
        self.spot(T0 + MIN + 3_000, 7710.0)
        self.spot(T0 + 5_000, 700.0, "SPY")
        self.store.flush(final=True)
        self.assertEqual(pusher.spot_by_minute(self.db, "SPX", T0, T0 + 2 * MIN),
                         {T0: 7705.0, T0 + MIN: 7710.0})

    def test_flag_spot_is_at_its_own_millisecond(self):
        self.spot(T0 + 1_000, 7700.0)
        self.spot(T0 + 40_000, 7720.0)   # after the order: must not be used
        self.store.add(tick(self.CALL, T0 + 30_500, 10.0, 500, 9.9, 10.0), False)
        self.store.flush(final=True)
        (f,) = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000, symbol="SPX")[T0]
        self.assertEqual(f["spot"], 7700.0)
        # Without a symbol there is no spot key at all.
        (g,) = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000)[T0]
        self.assertNotIn("spot", g)

    def test_stale_spot_is_left_off_rather_than_sent(self):
        self.spot(T0 - pusher.FLAG_SPOT_MAX_AGE_MS - 1_000, 7690.0)
        self.store.add(tick(self.CALL, T0 + 500, 10.0, 500, 9.9, 10.0), False)
        self.store.flush(final=True)
        (f,) = pusher.flag_orders(self.db, "SPXW", EXP, T0, T0 + MIN, min_premium=100_000, symbol="SPX")[T0]
        self.assertNotIn("spot", f)

    def test_minutes_carry_spot_only_when_known(self):
        sid = self.store.start_session(EXP, 2, ("SPXW",))
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + 2 * MIN, sid))
        self.db.commit()
        self.spot(T0 + MIN + 2_000, 7711.5)
        self.store.flush(final=True)
        mins = pusher.build_minutes(self.db, "SPXW", EXP, T0, T0 + 2 * MIN, symbol="SPX")
        self.assertEqual([m.get("spot") for m in mins], [None, 7711.5])
        self.assertNotIn("spot", mins[0])

    def test_upload_sends_the_combos_own_underlying(self):
        sent = []
        real = pusher._post
        pusher._post = lambda cfg, body: sent.append(body)
        try:
            sid = self.store.start_session(EXP, 2, ("SPXW", "SPY"))
            self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + MIN, sid))
            self.db.commit()
            self.spot(T0 + 2_000, 7700.0, "SPX")
            self.spot(T0 + 2_000, 700.0, "SPY")
            self.store.flush(final=True)
            cfg = SimpleNamespace(combos=[SimpleNamespace(symbol="SPX", root="SPXW"),
                                          SimpleNamespace(symbol="SPY", root="SPY")],
                                  ingest_url="http://x", ingest_token="t")
            for combo in cfg.combos:
                pusher.push_expiration(self.db, cfg, combo, EXP, T0 + 10 * MIN)
        finally:
            pusher._post = real
        self.assertEqual({b["root"]: b["minutes"][0]["spot"] for b in sent}, {"SPXW": 7700.0, "SPY": 700.0})


class ParitySpotTest(unittest.TestCase):
    """parity_spot(): spot implied by the options, for an underlying the
    stream doesn't carry (NDX)."""

    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db

    def tearDown(self):
        self.store.close()

    def quote(self, ts, right, strike, bid, ask, root="NDXP"):
        sym = f"{root}260923{right}{int(strike * 1000):08d}"
        self.store.add(tick(sym, ts, ask, 1, bid, ask), False)
        self.store.flush(final=True)

    def test_one_strike_is_k_plus_c_minus_p(self):
        self.quote(T0 + 1_000, "C", 30000, 50.0, 52.0)   # mid 51
        self.quote(T0 + 2_000, "P", 30000, 30.0, 32.0)   # mid 31
        self.assertEqual(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN), 30020.0)

    def test_median_of_the_strikes_nearest_the_money(self):
        # Implied: 29990, 30000, 30010 near the money; far strikes imply 30500
        # (a stale quote) and must not be among the three used.
        for k, c, p in ((29950, 60, 10), (30000, 30, 30), (30050, 10, 50), (30100, 5, 70), (29000, 1600, 100)):
            self.quote(T0 + 1_000, "C", k, c - 1, c + 1)
            self.quote(T0 + 1_000, "P", k, p - 1, p + 1)
        # 29950: 29950+60-10=30000; 30000: 30000; 30050: 30050+10-50=30010;
        # 30100: 30035 (|C-P| 65, fourth); 29000: 30500 (|C-P| 1500, far).
        self.assertEqual(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN), 30000.0)

    def test_latest_quote_wins_and_the_window_is_honoured(self):
        self.quote(T0 - pusher.PARITY_WINDOW_MS - 1, "C", 30000, 90.0, 92.0)  # too old
        self.quote(T0 + 1_000, "P", 30000, 30.0, 32.0)
        self.assertIsNone(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN))
        self.quote(T0 + 2_000, "C", 30000, 40.0, 42.0)
        self.quote(T0 + 3_000, "C", 30000, 50.0, 52.0)                       # later: wins
        self.assertEqual(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN), 30020.0)
        # A print at or after end_ms is not "before" it.
        self.assertIsNone(pusher.parity_spot(self.db, "NDXP", EXP, T0 + 2_000))

    def test_crossed_or_missing_quotes_are_skipped(self):
        self.quote(T0 + 1_000, "C", 30000, 55.0, 52.0)  # crossed
        self.quote(T0 + 1_000, "P", 30000, 30.0, 32.0)
        self.assertIsNone(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN))

    def test_other_roots_are_not_mixed_in(self):
        self.quote(T0 + 1_000, "C", 30000, 50.0, 52.0)
        self.quote(T0 + 1_000, "P", 30000, 30.0, 32.0, root="NDX")  # AM-settled monthly root
        self.assertIsNone(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN))
        # The other direction is the one that bites: "NDX" is a prefix of "NDXP".
        self.quote(T0 + 1_000, "P", 30000, 30.0, 32.0)
        self.assertIsNone(pusher.parity_spot(self.db, "NDX", EXP, T0 + MIN))

    def test_used_only_when_nothing_was_streamed(self):
        sid = self.store.start_session(EXP, 2, ("NDXP",))
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + 2 * MIN, sid))
        self.db.commit()
        self.quote(T0 + 1_000, "C", 30000, 50.0, 52.0)
        self.quote(T0 + 1_000, "P", 30000, 30.0, 32.0)
        # A big order in minute 2. Its own print's quote (60/62) is the newest
        # call quote at its millisecond, so parity there uses it: 30000+61-31.
        self.store.add(tick("NDXP260923C30000000", T0 + MIN + 5_000, 61.0, 100, 60.0, 62.0), False)
        self.store.add_tick({"symbol": "NDX", "ts_ms": T0 + MIN + 2_000, "price": 30011.0, "rx_ms": 0})
        self.store.flush(final=True)
        mins = pusher.build_minutes(self.db, "NDXP", EXP, T0, T0 + 2 * MIN, symbol="NDX")
        self.assertEqual([m.get("spot") for m in mins], [30020.0, 30011.0])  # parity, then streamed
        (f,) = mins[1]["flags"]
        self.assertEqual(f["spot"], 30011.0)  # streamed second beats parity
        self.db.execute("DELETE FROM spot")
        (g,) = pusher.flag_orders(self.db, "NDXP", EXP, T0, T0 + 2 * MIN, min_premium=100_000, symbol="NDX")[T0 + MIN]
        self.assertEqual(g["spot"], 30030.0)  # nothing streamed: parity at the order, its own quote included
        # Past the window the last quotes are too old: no estimate, not a stale one.
        self.assertIsNone(pusher.parity_spot(self.db, "NDXP", EXP, T0 + MIN + 5_000 + pusher.PARITY_WINDOW_MS + 1))


class Source(unittest.TestCase):
    """Every upload names the connection it was recorded from; the dashboard
    refuses one that doesn't (server/tape.py)."""

    def test_every_upload_carries_the_source(self):
        sent = []

        class Res:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok": true}'

        real = pusher.urllib.request.urlopen
        pusher.urllib.request.urlopen = lambda req, timeout=None: (sent.append(req), Res())[1]
        try:
            cfg = SimpleNamespace(ingest_url="http://x/api/tape/ingest", ingest_token=None, source="tasty-2")
            for body, url in (({"symbol": "SPX", "root": "SPXW", "minutes": []}, None),
                              ({"tradeDate": EXP, "contracts": []}, pusher.oi_url(cfg)),
                              ({"symbol": "SPY", "minutes": []}, pusher.stock_url(cfg))):
                pusher._post(cfg, body, url=url)
        finally:
            pusher.urllib.request.urlopen = real
        self.assertEqual([json.loads(r.data)["source"] for r in sent], ["tasty-2"] * 3)
        self.assertEqual(json.loads(sent[0].data)["root"], "SPXW")   # the body itself untouched
