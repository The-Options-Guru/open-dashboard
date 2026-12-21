"""The underlyings' own share prints (SPY, QQQ): the parser and the store's
`stock_prints` table. Needs nothing running and no token.

    python -m unittest discover -s recorder      (from the repo root)
"""

import unittest
from types import SimpleNamespace

import pusher
from classify import stock_row
from store import Store

def event(kind, symbol, ts, last, size, bid, ask, exch="C"):
    """A stream event as a connector delivers it (connectors/base.py)."""
    return {"kind": kind, "symbol": symbol, "ts_ms": int(ts), "price": float(last),
            "size": int(size), "bid": float(bid), "ask": float(ask), "exch": exch or None}


# Values made up; the shape is the connector's stream event.
SPY_EV = event("stock", "SPY", 1893600000001, 500.02, 100, 500.01, 500.02, "Q")


class StockRow(unittest.TestCase):
    # How the vendor's messages become these events is the connector's to
    # test (tests/test_tradier.py); here, what the recorder does with one.
    def test_print(self):
        p = stock_row(SPY_EV, 7)
        self.assertEqual([p["symbol"], p["ts_ms"], p["price"], p["size"], p["bid"], p["ask"],
                          p["exch"], p["side"], p["rx_ms"]],
                         ["SPY", 1893600000001, 500.02, 100, 500.01, 500.02, "Q", "ask", 7])

    def test_sides(self):
        self.assertEqual(stock_row({**SPY_EV, "price": 500.01}, 0)["side"], "bid")
        self.assertEqual(stock_row({**SPY_EV, "price": 500.015}, 0)["side"], "mid")

    def test_conditions_carried_raw_or_none(self):
        self.assertEqual(stock_row({**SPY_EV, "cond": "@ TW"}, 0)["cond"], "@ TW")
        self.assertIsNone(stock_row(SPY_EV, 0)["cond"])

    def test_missing_quote_kept_as_none(self):
        p = stock_row({**SPY_EV, "bid": None, "ask": None}, 0)
        self.assertEqual((p["side"], p["bid"]), ("none", None))


class StoreStockPrints(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def rows(self):
        return self.store.db.execute(
            "SELECT symbol, price, size, exch, side, seen, replay FROM stock_prints ORDER BY ts_ms, exch").fetchall()

    def test_repeats_are_fills_and_replays_are_not(self):
        # Same rule as the options' prints (store.py docstring).
        p = stock_row(SPY_EV, 0)
        self.store.add_stock(p, is_replay=False)
        self.store.add_stock(p, is_replay=False)   # an identical fill: a second arrival
        self.store.flush(now_ms=0)
        self.store.add_stock(p, is_replay=True)    # replayed later: not a third
        self.store.flush(now_ms=0)
        self.assertEqual(self.rows(), [("SPY", 500.02, 100, "Q", "ask", 2, 0)])

    def test_conditions_are_stored_and_not_in_the_key(self):
        p = stock_row({**SPY_EV, "cond": "@ TW"}, 0)
        self.store.add_stock(p, is_replay=False)
        self.store.add_stock(stock_row(SPY_EV, 0), is_replay=False)     # same print, no conditions
        self.store.flush(now_ms=0)
        self.assertEqual(self.store.db.execute("SELECT cond, seen FROM stock_prints").fetchall(), [("@ TW", 2)])

    def test_an_older_tape_gains_the_column(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.execute("""CREATE TABLE stock_prints (symbol TEXT NOT NULL, ts_ms INTEGER NOT NULL,
                      price REAL NOT NULL, size INTEGER NOT NULL, bid REAL, ask REAL, exch TEXT NOT NULL,
                      side TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 1, replay INTEGER NOT NULL DEFAULT 0,
                      rx_ms INTEGER NOT NULL)""")
        db.execute("INSERT INTO stock_prints VALUES ('SPY', 1, 500, 100, 499.99, 500, 'Q', 'ask', 1, 0, 1)")
        from store import migrate
        migrate(db)
        migrate(db)                                                    # idempotent
        self.assertEqual(db.execute("SELECT symbol, cond FROM stock_prints").fetchall(), [("SPY", None)])

    def test_a_print_seen_only_in_a_replay_is_kept(self):
        self.store.add_stock(stock_row(SPY_EV, 0), is_replay=True)
        self.store.flush(now_ms=0)
        self.assertEqual(self.rows(), [("SPY", 500.02, 100, "Q", "ask", 1, 1)])

    def test_exchange_is_in_the_key(self):
        p = stock_row(SPY_EV, 0)
        self.store.add_stock(p, is_replay=False)
        self.store.add_stock({**p, "exch": "N"}, is_replay=False)
        self.store.add_stock({**p, "exch": None}, is_replay=False)
        self.store.add_stock({**p, "exch": None}, is_replay=False)
        self.store.flush(now_ms=0)
        self.assertEqual([(r[3], r[5]) for r in self.rows()], [("", 2), ("N", 1), ("Q", 1)])

    def test_flush_writes_a_batch_of_shares_alone(self):
        # No option prints and no complete spot second: the shares still land.
        self.store.add_stock(stock_row(SPY_EV, 0), is_replay=False)
        self.store.flush(now_ms=0)
        self.assertEqual(len(self.rows()), 1)

    def test_options_untouched(self):
        self.store.add_stock(stock_row(SPY_EV, 0), is_replay=False)
        self.store.flush(now_ms=0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM prints").fetchone()[0], 0)


T0 = 1790172000000  # 2026-09-23 13:20:00 UTC, a whole minute
MIN = 60_000


def share(ts, last, size, bid=771.3, ask=771.4, exch="Q", symbol="SPY", cond=None):
    ev = event("stock", symbol, ts, last, size, bid, ask, exch)
    if cond:
        ev["cond"] = cond
    return stock_row(ev, ts)


class StockUpload(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.db = self.store.db
        self.cfg = SimpleNamespace(combos=[SimpleNamespace(symbol="SPX", root="SPXW"),
                                           SimpleNamespace(symbol="SPY", root="SPY")],
                                   db_path=":memory:", ingest_url="http://x/api/tape/ingest", ingest_token="t")
        self.sent = []
        self.failing = False
        self._real_post = pusher._post

        def fake(cfg, body, url=None):
            if self.failing:
                raise RuntimeError("ingest -> 503")
            self.sent.append((url, body))
        pusher._post = fake

    def tearDown(self):
        pusher._post = self._real_post
        self.store.close()

    def add(self, *shares):
        for s in shares:
            self.store.add_stock(s, is_replay=False)
        self.store.flush(now_ms=0)

    def session(self, start, end, stocks=("SPX", "SPY")):
        sid = self.store.start_session("2026-09-23", 2, ("SPXW", "SPY"), stocks)
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (start, end, sid))
        self.db.commit()

    def test_levels_by_cent_side_and_repeats(self):
        self.add(share(T0 + 1, 771.4, 100),            # ask
                 share(T0 + 1, 771.4, 100),            # identical: a real fill
                 share(T0 + 2, 771.3, 50),             # bid
                 share(T0 + 3, 771.3512, 7),           # sub-penny: filed at 771.35, mid
                 share(T0 + 4, 771.33, 10, exch="N"),  # near_bid
                 share(T0 + 5, 771.3799, 4))           # rounds to 771.38, not truncated to .37
        levels, prints = pusher.stock_levels(self.db, "SPY", T0, T0 + MIN)[T0]
        self.assertEqual(levels, [[771.3, 0, 0, 0, 0, 50, 0],
                                  [771.33, 0, 0, 0, 10, 0, 0],
                                  [771.35, 0, 0, 7, 0, 0, 0],
                                  [771.38, 0, 4, 0, 0, 0, 0],
                                  [771.4, 200, 0, 0, 0, 0, 0]])
        self.assertEqual(prints, 6)

    def test_a_late_off_exchange_report_is_counted_at_no_level(self):
        self.add(share(T0 + 1, 771.4, 100),                          # ask
                 share(T0 + 2, 786.53, 881_314, exch="FINRA"),        # IBKR: $15 above the quote
                 share(T0 + 3, 760.0, 5_000, exch="D"),               # Tradier's code, below it
                 share(T0 + 4, 771.41, 300, exch="FINRA"),            # a cent out: real, kept
                 share(T0 + 5, 771.45, 200, exch="P"))                # an exchange's sweep: kept
        levels, prints = pusher.stock_levels(self.db, "SPY", T0, T0 + MIN)[T0]
        self.assertEqual([lv[0] for lv in levels], [771.4, 771.41, 771.45])
        self.assertEqual(prints, 5)

    def test_a_print_far_outside_its_quote_is_late_on_any_venue(self):
        # SPY 2026-12-18: tastytrade names its FINRA reports "Q"; IBKR sent a
        # block on CHX 41c under the bid. Far is max(25c, 0.04%): ~31c here.
        self.add(share(T0 + 1, 771.4, 100),                          # ask
                 share(T0 + 2, 761.4255, 127_072),                    # $10 under, "Q"
                 share(T0 + 3, 770.89, 460_000, exch="CHX"),          # 41c under the bid
                 share(T0 + 4, 771.62, 300, exch="P"))                # 22c over: a sweep, kept
        levels, prints = pusher.stock_levels(self.db, "SPY", T0, T0 + MIN)[T0]
        self.assertEqual([lv[0] for lv in levels], [771.4, 771.62])
        self.assertEqual(prints, 4)

    def test_sale_conditions_come_first(self):
        # core/saleconds.py: a package or an average-price booking near the
        # quote is at no level; a sweep far through it is at its own.
        self.add(share(T0 + 1, 771.4, 100),                                   # ask
                 share(T0 + 2, 771.4, 86_000, cond="@7 V"),                   # package, at the ask
                 share(T0 + 3, 771.35, 7_900, exch="FINRA", cond="4 W"),      # average price, inside
                 share(T0 + 4, 770.80, 500, exch="NASDAQ", cond="F"),         # a sweep, 50c under
                 share(T0 + 5, 770.80, 300, cond="@F  "))                     # tastytrade's spelling
        levels, prints = pusher.stock_levels(self.db, "SPY", T0, T0 + MIN)[T0]
        self.assertEqual([lv[0] for lv in levels], [770.8, 771.4])
        self.assertEqual(levels[1][1], 100)                                  # the package isn't buying
        self.assertEqual(levels[0][5], 800)                                  # under the bid: sold
        self.assertEqual(prints, 5)

    def test_an_auction_print_far_from_the_pre_open_quote_is_kept(self):
        # NVDA 2026-12-18: the opening cross, 46c over the pre-open quote.
        from datetime import datetime
        open_ms = int(datetime(2026, 12, 18, 9, 30, tzinfo=pusher.ET).timestamp() * 1000)
        self.add(share(open_ms + 400, 772.0, 11_163_485),                # in the auction seconds
                 share(open_ms + 20_000, 772.0, 500))                    # after them: late
        levels, prints = pusher.stock_levels(self.db, "SPY", open_ms, open_ms + MIN)[open_ms]
        self.assertEqual(levels, [[772.0, 11_163_485, 0, 0, 0, 0, 0]])
        self.assertEqual(prints, 2)

    def test_a_futures_print_far_outside_its_quote_is_kept(self):
        self.add(share(T0 + 1, 6810.0, 40, bid=6805.0, ask=6805.25, symbol="/ES"))   # a fast sweep
        levels, _ = pusher.stock_levels(self.db, "/ES", T0, T0 + MIN)[T0]
        self.assertEqual([lv[0] for lv in levels], [6810.0])

    def test_a_new_stock_format_resends_the_stock_once(self):
        self.session(T0, T0 + 10 * MIN)
        self.add(*(share(T0 + i * MIN + 1, 771.4, 100) for i in range(10)))
        now = T0 + 10 * MIN + 10_000
        pusher._catch_up_format(self.db, self.cfg)                   # as push_once does first
        pusher.push_stock(self.db, self.cfg, "SPY", now)
        pusher._catch_up_format(self.db, self.cfg)                   # current: nothing forgotten
        self.sent.clear()
        pusher.push_stock(self.db, self.cfg, "SPY", now)
        self.assertEqual(self.sent, [])
        # As if those went up from a recorder before STOCK_UPLOAD_FORMAT.
        self.db.execute("DELETE FROM upload_format WHERE target LIKE '%#stock'")
        self.db.commit()
        pusher._catch_up_format(self.db, self.cfg)
        pusher.push_stock(self.db, self.cfg, "SPY", now)
        self.assertEqual(sum(len(b["minutes"]) for _, b in self.sent), 10, "the whole day again")
        self.sent.clear()
        pusher._catch_up_format(self.db, self.cfg)
        pusher.push_stock(self.db, self.cfg, "SPY", now)
        self.assertEqual(self.sent, [], "only once")

    def test_symbols_and_minutes_kept_apart(self):
        self.add(share(T0 + 1, 771.4, 100), share(T0 + MIN, 771.4, 3),
                 share(T0 + 2, 610.0, 9, bid=609.9, ask=610.0, symbol="QQQ"))
        got = pusher.stock_levels(self.db, "SPY", T0, T0 + 2 * MIN)
        self.assertEqual({m: lv[0][0][1] for m, lv in got.items()}, {T0: 100, T0 + MIN: 3})

    def test_covered_quiet_minute_is_sent_empty(self):
        self.session(T0, T0 + 3 * MIN)
        self.add(share(T0 + MIN + 5, 771.4, 100))
        rows = pusher.build_stock_minutes(self.db, "SPY", T0, T0 + 3 * MIN)
        self.assertEqual([(r["minuteMs"], r["prints"], len(r["levels"])) for r in rows],
                         [(T0, 0, 0), (T0 + MIN, 1, 1), (T0 + 2 * MIN, 0, 0)])

    def test_a_session_from_before_stock_recording_covers_nothing(self):
        # Rows written before the `stocks` column carried SPY for spot only.
        sid = self.store.start_session("2026-09-23", 2, ("SPXW", "SPY"))
        self.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + 3 * MIN, sid))
        self.db.commit()
        self.assertEqual(pusher.build_stock_minutes(self.db, "SPY", T0, T0 + 3 * MIN), [])
        # ...and a session that names other stocks doesn't cover this one.
        self.session(T0, T0 + 3 * MIN, stocks=("QQQ",))
        self.assertEqual(pusher.build_stock_minutes(self.db, "SPY", T0, T0 + 3 * MIN), [])

    def test_last_comes_from_spot_and_is_absent_when_unknown(self):
        self.session(T0, T0 + 2 * MIN)
        self.store.add_tick({"symbol": "SPY", "ts_ms": T0 + 30_000, "price": 771.42, "rx_ms": 0})
        self.store.flush(final=True)
        rows = pusher.build_stock_minutes(self.db, "SPY", T0, T0 + 2 * MIN)
        self.assertEqual(rows[0].get("last"), 771.42)
        self.assertNotIn("last", rows[1])

    def test_push_watermark_resend_and_failure(self):
        self.session(T0, T0 + 10 * MIN)
        self.add(share(T0 + 1, 771.4, 100))
        now = T0 + 10 * MIN + 10_000
        self.assertEqual(pusher.push_stock(self.db, self.cfg, "SPY", now), 10)
        url, body = self.sent[-1]
        self.assertEqual((url, body["symbol"], body["minutes"][0]["minuteMs"]), ("http://x/api/tape/stock", "SPY", T0))
        self.assertEqual(pusher.push_stock(self.db, self.cfg, "SPY", now), 0)   # fully up
        # A failed push leaves the watermark, so the minutes go up next time.
        self.session(T0 + 10 * MIN, T0 + 15 * MIN)
        self.failing = True
        with self.assertRaises(RuntimeError):
            pusher.push_stock(self.db, self.cfg, "SPY", T0 + 15 * MIN + 10_000)
        self.failing = False
        pusher.push_stock(self.db, self.cfg, "SPY", T0 + 15 * MIN + 10_000)
        sent = [m["minuteMs"] for m in self.sent[-1][1]["minutes"]]
        # Resumes RESEND_MINUTES before the watermark, through the new end.
        self.assertEqual(sent, [T0 + m * MIN for m in range(10 - pusher.RESEND_MINUTES, 15)])

    def test_push_once_sends_only_stocks_that_printed(self):
        path = self.cfg.db_path = __import__("os").path.join(__import__("tempfile").mkdtemp(), "t.sqlite")
        s = Store(path)
        sid = s.start_session("2026-09-23", 2, ("SPXW", "SPY"), ("SPX", "SPY"))
        s.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + 2 * MIN, sid))
        s.db.commit()
        s.add_stock(share(T0 + 1, 771.4, 100), is_replay=False)
        s.flush(now_ms=0)
        s.close()
        pusher.push_once(self.cfg, now_ms=T0 + 2 * MIN + 10_000)
        stock = [b["symbol"] for u, b in self.sent if u and u.endswith("/stock")]
        self.assertEqual(stock, ["SPY"])   # SPX is an index: it never prints, so never uploads

    def test_chunks_cut_at_minutes_and_level_rows(self):
        mins = [{"minuteMs": i, "levels": [[1.0] * 7] * n} for i, n in enumerate([900, 30_000, 20_000, 5, 0])]
        self.assertEqual([[m["minuteMs"] for m in c] for c in pusher.stock_chunks(mins)], [[0, 1], [2, 3, 4]])
        quiet = [{"minuteMs": i, "levels": []} for i in range(pusher.CHUNK_MINUTES + 1)]
        self.assertEqual([len(c) for c in pusher.stock_chunks(quiet)], [pusher.CHUNK_MINUTES, 1])

    def test_one_refused_stock_does_not_hold_the_others_back(self):
        # NVDA 2026-11-23: a minute the server refused stopped QQQ/SPY/TSLA too.
        self.cfg.combos = [SimpleNamespace(symbol=s, root=s) for s in ("NVDA", "SPY")]
        path = self.cfg.db_path = __import__("os").path.join(__import__("tempfile").mkdtemp(), "t.sqlite")
        s = Store(path)
        sid = s.start_session("2026-09-23", 2, ("NVDA", "SPY"), ("NVDA", "SPY"))
        s.db.execute("UPDATE sessions SET started_ms = ?, ended_ms = ? WHERE id = ?", (T0, T0 + 2 * MIN, sid))
        s.db.commit()
        s.add_stock(share(T0 + 1, 150.0, 100, bid=149.9, ask=150.0, symbol="NVDA"), is_replay=False)
        s.add_stock(share(T0 + 1, 771.4, 100), is_replay=False)
        s.flush(now_ms=0)
        s.close()
        real = pusher._post

        def refuse_nvda(cfg, body, url=None):
            if url and url.endswith("/stock") and body["symbol"] == "NVDA":
                raise RuntimeError("ingest -> 400")
            real(cfg, body, url)
        pusher._post = refuse_nvda
        with self.assertRaises(RuntimeError):
            pusher.push_once(self.cfg, now_ms=T0 + 2 * MIN + 10_000)
        self.assertEqual([b["symbol"] for u, b in self.sent if u and u.endswith("/stock")], ["SPY"])


if __name__ == "__main__":
    unittest.main()
