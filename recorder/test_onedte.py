"""1DTE recording (docs/tape-notes.md 8): the next listed expiration on the same
connection, its own session rows, the open-interest snapshot, and its upload.
No network, no token.

    python -m unittest test_onedte     (from inside recorder/)
"""

import unittest
from types import SimpleNamespace

import chains
import pusher
import record
from classify import print_row
from store import Store
from subscription import fit

D0 = "2026-10-01"   # today: the 0DTE
D1 = "2026-10-02"   # tomorrow: the 1DTE
T0 = 1790875200000  # 2026-10-01 17:20:00 UTC (13:20 ET), a whole minute
T1 = T0 + 86_400_000  # same clock time on 2026-10-02
MIN = 60_000
SPX = SimpleNamespace(symbol="SPX", root="SPXW")
SPY = SimpleNamespace(symbol="SPY", root="SPY")


def occ(root, exp, strike, cp="C"):
    return f"{root}{exp[2:4]}{exp[5:7]}{exp[8:10]}{cp}{int(strike * 1000):08d}"


def opt(root, exp, strike, cp="C", oi=10):
    """A contract as OptionChains.chain gives it (connectors/base.py)."""
    return {"symbol": occ(root, exp, strike, cp), "root": root, "expiration": exp,
            "strike": float(strike), "right": "call" if cp == "C" else "put", "open_interest": oi}


def tick(symbol, ts, last, size, bid, ask):
    return print_row({"kind": "option", "symbol": symbol, "ts_ms": ts, "price": float(last),
                      "size": size, "bid": float(bid), "ask": float(ask), "exch": "C"}, ts)


class FakeChains:
    """An OptionChains connection listing `dates`, of which `listed` have
    SPXW contracts. (Listing SPX's dailies at all is the connector's job:
    Tradier needs includeAllRoots, tests/test_tradier.py.)"""

    def __init__(self, dates, listed):
        self.dates, self.listed = dates, listed

    def expirations(self, symbol):
        return list(self.dates)

    def chain(self, symbol, expiration):
        return [opt("SPXW", expiration, 7700), opt("SPX", expiration, 7700)] \
            if expiration in self.listed else []


class NextListed(unittest.TestCase):
    def run_with(self, dates, listed):
        return chains.next_listed(FakeChains(dates, listed), SPX, D0)

    def test_first_listed_date_after_today(self):
        exp, opts = self.run_with([D0, D1, "2026-10-05"], {D0, D1, "2026-10-05"})
        self.assertEqual(exp, D1)
        self.assertEqual(opts[0]["expiration"], D1)
        # Only the combo's own root: SPX's monthlies share the expiration list.
        self.assertEqual({o["root"] for o in opts}, {"SPXW"})

    def test_friday_rolls_to_monday_and_unlisted_dates_are_skipped(self):
        # Dates come back unsorted; the 10-02 one lists no SPXW contracts.
        exp, _ = self.run_with(["2026-10-06", "2026-09-30", "2026-10-05", D1], {"2026-10-05", "2026-10-06"})
        self.assertEqual(exp, "2026-10-05")

    def test_nothing_after_today(self):
        self.assertEqual(self.run_with([D0], {D0}), (None, []))


class OpenInterest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def rows(self):
        return self.store.db.execute(
            "SELECT trade_date, symbol, expiration, oi FROM open_interest ORDER BY trade_date, symbol").fetchall()

    def test_the_days_latest_figure_wins(self):
        a = opt("SPXW", D1, 7700, oi=500)
        self.assertEqual(self.store.add_open_interest(D0, [a], now_ms=1), 1)
        # The same figure again (restart, chain refresh) leaves the row, and when it was taken.
        self.assertEqual(self.store.add_open_interest(D0, [a], now_ms=2), 0)
        # The settlement reaching the vendor after the first fetch replaces it.
        self.assertEqual(self.store.add_open_interest(D0, [dict(a, open_interest=999)], now_ms=3), 1)
        self.assertEqual(self.store.db.execute("SELECT taken_ms FROM open_interest").fetchall(), [(3,)])
        # The next morning is a new row: that pair is the day's change in OI.
        self.assertEqual(self.store.add_open_interest(D1, [dict(a, open_interest=320)], now_ms=4), 1)
        self.assertEqual(self.rows(), [(D0, a["symbol"], D1, 999), (D1, a["symbol"], D1, 320)])

    def test_a_refresh_fills_in_newly_listed_strikes(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700)])
        self.assertEqual(self.store.add_open_interest(D0, [opt("SPXW", D1, 7700), opt("SPXW", D1, 7705, oi=0)]), 1)

    def test_contract_without_oi_is_skipped_not_zeroed(self):
        self.assertEqual(self.store.add_open_interest(D0, [dict(opt("SPXW", D1, 7700), open_interest=None)]), 0)


class RecorderLegs(unittest.TestCase):
    """Recorder bookkeeping across two expirations, without a socket."""

    def setUp(self):
        cfg = SimpleNamespace(expiration=D0, db_path=":memory:")
        legs = [(SPX, D0), (SPY, D0), (SPX, D1)]
        options = {
            ("SPXW", D0): [opt("SPXW", D0, k, cp) for k in (7700, 7705) for cp in "CP"],
            ("SPY", D0): [opt("SPY", D0, 770, cp) for cp in "CP"],
            ("SPXW", D1): [opt("SPXW", D1, k, cp, oi=40) for k in (7700, 7705, 7710) for cp in "CP"],
        }
        self.rec = record.Recorder(cfg, legs, options)
        self.rec.up = {0}   # its one stream connected: start_sessions() covers every expiration
        self.db = self.rec.store.db

    def tearDown(self):
        self.rec.store.close()

    def test_each_expiration_gets_its_own_session_row(self):
        # The 1DTE leg is trimmed to one strike: its row counts what was subscribed.
        self.rec.subscribed = sorted(set(self.rec.symbols) - {occ("SPXW", D1, k, cp) for k in (7705, 7710) for cp in "CP"})
        self.rec.start_sessions()
        rows = self.db.execute("SELECT expiration, roots, symbols FROM sessions ORDER BY expiration").fetchall()
        self.assertEqual(rows, [(D0, "SPXW,SPY", 6), (D1, "SPXW", 2)])
        self.rec.end_sessions("stop")
        self.assertEqual(self.rec.db_sessions, {})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM sessions WHERE end_reason = 'stop'").fetchone()[0], 2)

    def test_coverage_stays_per_expiration(self):
        # SPY isn't recorded on the 1DTE, so its 1DTE has no covered minutes --
        # an empty minute there would claim "nothing traded".
        self.rec.subscribed = self.rec.symbols
        self.rec.start_sessions()
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ?", (T0, T0 + 3 * MIN))
        self.assertEqual(len(pusher.covered_minutes(self.db, "SPXW", D1, T0, T0 + 3 * MIN)), 3)
        self.assertEqual(pusher.covered_minutes(self.db, "SPY", D1, T0, T0 + 3 * MIN), set())
        self.assertEqual(len(pusher.covered_minutes(self.db, "SPY", D0, T0, T0 + 3 * MIN)), 3)

    def test_prints_and_stats_split_by_expiration(self):
        self.rec.subscribed_at = T0
        for sym in (occ("SPXW", D0, 7700), occ("SPXW", D1, 7700)):
            self.rec.on_events([{"kind": "option", "symbol": sym, "ts_ms": T0 + 1000, "price": 5.0,
                                 "size": 3, "bid": 4.9, "ask": 5.0, "exch": "C"}])
        self.assertEqual(self.rec.by_side, {("SPXW", D0): {"ask": 3}, ("SPXW", D1): {"ask": 3}})
        self.rec.store.flush()
        self.assertEqual(self.db.execute("SELECT expiration FROM prints ORDER BY expiration").fetchall(), [(D0,), (D1,)])
        self.assertEqual(self.rec.label(("SPXW", D0)), "SPXW")
        self.assertEqual(self.rec.label(("SPXW", D1)), f"SPXW {D1}")

    def test_a_leg_with_nothing_listed_claims_no_coverage(self):
        # SPY's 1DTE listed nothing (e.g. --all-combos named it on a day it
        # doesn't list): its session row must not say it was recorded.
        self.rec.chains[("SPY", D1)] = []
        self.rec.subscribed = self.rec.symbols
        self.rec.start_sessions()
        self.assertEqual(self.db.execute("SELECT roots FROM sessions WHERE expiration = ?", (D1,)).fetchall(), [("SPXW",)])

    def test_a_run_of_the_stocks_own_prints_still_has_a_session(self):
        # --stock-trades-only: no options listed, the stocks recorded.
        cfg = SimpleNamespace(expiration=D0, db_path=":memory:")
        rec = record.Recorder(cfg, [(SPY, D0)], {("SPY", D0): []})
        try:
            rec.underlyings_only = True
            rec.up = {0}
            rec.start_sessions()
            self.assertEqual(rec.store.db.execute("SELECT expiration, roots, symbols, stocks FROM sessions").fetchall(),
                             [(D0, "", 0, "SPY")])
        finally:
            rec.store.close()

    def test_startup_snapshots_every_chain(self):
        rows = dict(((e, n) for e, n in self.db.execute(
            "SELECT expiration, SUM(oi) FROM open_interest GROUP BY expiration")))
        self.assertEqual(rows, {D0: 60, D1: 240})


class FitAcrossLegs(unittest.TestCase):
    def test_both_expirations_trim_to_one_distance(self):
        strikes = range(7000, 8401, 5)
        chains = {(r, e): [occ(r, e, k, cp) for k in strikes for cp in "CP"] for r, e in (("SPXW", D0), ("SPXW", D1))}
        under = {leg: "SPX" for leg in chains}
        syms, cutoff = fit(chains, {"SPX": 7700.0}, under, frozenset({"SPX"}), lambda syms: len(syms) <= 401)
        self.assertEqual(len(syms), 401)
        kept = {e: [s for s in syms if s[4:10] == e[2:4] + e[5:7] + e[8:10]] for e in (D0, D1)}
        # Same strikes on both days, so the cap is shared evenly, nearest first.
        self.assertEqual(len(kept[D0]), len(kept[D1]))
        self.assertTrue(all(abs(int(s[-8:]) / 1000 / 7700 - 1) <= cutoff for s in syms if s != "SPX"))


class OneDteUpload(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db
        self.cfg = SimpleNamespace(combos=[SPX], db_path=":memory:", ingest_url="http://x", ingest_token="t")
        self.sent = []
        self._post = pusher._post
        pusher._post = lambda cfg, body: self.sent.append(body)

    def tearDown(self):
        pusher._post = self._post
        self.store.close()

    def day(self, exp, start, minutes):
        sid = self.store.start_session(exp, 2, ("SPXW",))
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (start, start + minutes * MIN, sid))
        self.db.commit()
        self.store.add(tick(occ("SPXW", exp, 7700), start + 1000, 5.0, 2, 4.9, 5.0), False)
        self.store.flush()

    def test_a_1dte_day_uploads_under_its_expiration(self):
        # The server hides it from every read until the expiration's own day
        # (expiration_day_start_ms in server/tape.py); the recorder just sends it.
        self.day(D1, T0, 10)
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, SPX, D1, T0 + 12 * MIN), 10)
        self.assertEqual({b["expiration"] for b in self.sent}, {D1})
        # Through the minute after the last data, as for any finished day (test_pusher).
        self.assertEqual(self.db.execute("SELECT through_ms FROM uploads").fetchone()[0], T0 + 11 * MIN)

    def test_both_days_of_one_expiration_go_up_in_order(self):
        self.day(D1, T0, 10)   # recorded as the 1DTE
        pusher.push_expiration(self.db, self.cfg, SPX, D1, T0 + 12 * MIN)
        self.sent.clear()
        self.day(D1, T1, 5)    # recorded as the 0DTE
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, SPX, D1, T1 + 7 * MIN), 2 + 5)
        sent = [m["minuteMs"] for b in self.sent for m in b["minutes"]]
        # Yesterday's watermark is T0+11; the usual RESEND_MINUTES overlap re-sends
        # the two recorded minutes inside it, then today. The overnight between
        # them was never covered, so nothing is sent for it -- not even empties.
        self.assertEqual(sent, [T0 + 8 * MIN, T0 + 9 * MIN] + [T1 + i * MIN for i in range(5)])

    def test_a_0dte_day_is_untouched(self):
        self.day(D0, T0, 4)
        self.assertEqual(pusher.push_expiration(self.db, self.cfg, SPX, D0, T0 + 6 * MIN), 4)



class OpenInterestUpload(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db
        self.cfg = SimpleNamespace(combos=[SPX], db_path=":memory:",
                                   ingest_url="https://x/api/tape/ingest", ingest_token="t")
        self.sent = []
        self._post = pusher._post
        pusher._post = lambda cfg, body, url=None: self.sent.append((url, body))

    def tearDown(self):
        pusher._post = self._post
        self.store.close()

    def contracts(self):
        return [c for _, b in self.sent for c in b["contracts"]]

    def test_a_day_goes_up_once_to_the_open_interest_route(self):
        self.store.add_open_interest(D0, [opt("SPXW", D0, 7700, oi=5), opt("SPXW", D1, 7700, oi=7)], now_ms=T0)
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + MIN), 2)
        self.assertEqual({u for u, _ in self.sent}, {"https://x/api/tape/open-interest"})
        self.assertEqual({b["tradeDate"] for _, b in self.sent}, {D0})
        self.assertEqual(sorted((c["symbol"], c["oi"], c["takenMs"]) for c in self.contracts()),
                         [(occ("SPXW", D0, 7700), 5, T0), (occ("SPXW", D1, 7700), 7, T0)])
        self.sent.clear()
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + 2 * MIN), 0)
        self.assertEqual(self.sent, [])

    def test_a_day_that_grew_is_sent_again_whole(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700)], now_ms=T0)
        pusher.push_open_interest(self.db, self.cfg, T0 + MIN)
        self.sent.clear()
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7705)], now_ms=T0 + 15 * MIN)  # newly listed strike
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + 16 * MIN), 2)
        self.assertEqual(len(self.contracts()), 2)

    def test_a_day_whose_figures_changed_is_sent_again_whole(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700, oi=5), opt("SPXW", D1, 7705, oi=6)], now_ms=T0)
        pusher.push_open_interest(self.db, self.cfg, T0 + MIN)
        self.sent.clear()
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700, oi=9), opt("SPXW", D1, 7705, oi=6)],
                                     now_ms=T0 + 60 * MIN)   # the settlement, after the first fetch
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + 61 * MIN), 2)
        self.assertEqual(sorted((c["oi"], c["takenMs"]) for c in self.contracts()),
                         [(6, T0), (9, T0 + 60 * MIN)])
        self.sent.clear()
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + 62 * MIN), 0)

    def test_a_day_sent_before_taken_through_existed_is_not_sent_again(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700)], now_ms=T0)
        self.db.execute("INSERT INTO oi_uploads (target, trade_date, rows) VALUES (?, ?, 1)",
                        (self.cfg.ingest_url, D0))
        self.db.commit()
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + MIN), 0)

    def test_each_day_is_its_own_request_and_big_days_are_chunked(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 6000 + k) for k in range(pusher.OI_CHUNK + 1)], now_ms=T0)
        self.store.add_open_interest(D1, [opt("SPXW", D1, 7700)], now_ms=T1)
        pusher.push_open_interest(self.db, self.cfg, T1 + MIN)
        self.assertEqual([(b["tradeDate"], len(b["contracts"])) for _, b in self.sent],
                         [(D0, pusher.OI_CHUNK), (D0, 1), (D1, 1)])

    def test_a_failed_upload_is_retried_next_push(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700)], now_ms=T0)
        def fail(cfg, body, url=None):
            raise RuntimeError("503")
        pusher._post = fail
        with self.assertRaises(RuntimeError):
            pusher.push_open_interest(self.db, self.cfg, T0 + MIN)
        pusher._post = lambda cfg, body, url=None: self.sent.append((url, body))
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0 + 2 * MIN), 1)

    def test_progress_is_per_server(self):
        self.store.add_open_interest(D0, [opt("SPXW", D1, 7700)], now_ms=T0)
        pusher.push_open_interest(self.db, self.cfg, T0 + MIN)
        other = SimpleNamespace(**{**vars(self.cfg), "ingest_url": "http://127.0.0.1:8787/api/tape/ingest"})
        self.assertEqual(pusher.push_open_interest(self.db, other, T0 + MIN), 1)
        self.assertEqual(self.sent[-1][0], "http://127.0.0.1:8787/api/tape/open-interest")

    def test_the_minute_push_sends_it(self):
        # push_once opens its own connection by path, so this one needs a file.
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "tape.sqlite")
        st = Store(path)
        st.add_open_interest(D0, [opt("SPXW", D1, 7700)], now_ms=T0)
        st.close()
        cfg = SimpleNamespace(**{**vars(self.cfg), "db_path": path})
        pusher.push_once(cfg, now_ms=T0 + MIN)
        self.assertEqual([u for u, _ in self.sent], ["https://x/api/tape/open-interest"])

    def test_days_past_retention_are_not_sent(self):
        self.store.add_open_interest("2026-08-01", [opt("SPXW", D1, 7700)], now_ms=T0)
        self.assertEqual(pusher.push_open_interest(self.db, self.cfg, T0), 0)


if __name__ == "__main__":
    unittest.main()
