"""Data from different connections never mixes (server/store.py,
server/tape.py), what the recorder records (core/recording.py), and the
bundled modules' routes reading by source. Made-up data, temporary files.

    python -m unittest discover -s tests -t .
"""

import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from starlette.requests import Request

from connectors import Connections
from core.recording import Combo, parse_combos, recorded_combos
from core.sessions import session_date_of
from server import tape
from server.modules import ModuleContext, discover
from server.store import Store, UNKNOWN_SOURCE

ROOT = Path(__file__).resolve().parent.parent
MIN = 60_000
NOW = int(time.time() * 1000) // MIN * MIN
EXP = datetime.fromtimestamp(NOW / 1000, timezone.utc).strftime("%Y-%m-%d")


def minute(ms, calls_bought, spot=100.0, flags=()):
    row = [100.0, calls_bought] + [0] * 11
    return {"minuteMs": ms, "strikes": [row], "spot": spot, "flags": list(flags)}


def flag(ms, contracts):
    return {"tsMs": ms + 1, "right": "C", "strike": 100.0, "contracts": contracts, "bought": contracts,
            "sold": 0, "unclassified": 0, "premium": 200_000.0, "vwap": 2.0, "exchanges": 1, "fills": 1}


def upload(store, source, minutes, symbol="SPX", root="SPXW", expiration=EXP):
    body = {"source": source, "symbol": symbol, "root": root, "expiration": expiration, "minutes": minutes}
    combo, mins = tape.parse_ingest(body, NOW)
    tape._store_minutes(store, source, combo, mins, NOW)


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "db.sqlite"
        self._stores = []

    def open(self, *args):
        """A Store on the temporary file, closed in tearDown (Windows won't
        delete an open database)."""
        store = Store(self.path, *args)
        self._stores.append(store)
        return store

    def tearDown(self):
        for store in self._stores:
            store.close()
        self._tmp.cleanup()


class Migration(Temp):
    OLD_SCHEMA = """
    CREATE TABLE snapshots (key TEXT PRIMARY KEY, as_of TEXT NOT NULL, json TEXT NOT NULL);
    CREATE TABLE gex_series (symbol TEXT, root TEXT, expiration TEXT, ts_ms INTEGER, session_date TEXT,
      ts TEXT, spot REAL, gamma_flip REAL, call_wall REAL, put_wall REAL, net_gex REAL, abs_gex REAL);
    CREATE INDEX gex_series_combo ON gex_series (symbol, root, expiration, session_date, ts_ms);
    CREATE TABLE flow_series (symbol TEXT NOT NULL, root TEXT NOT NULL, expiration TEXT NOT NULL,
      minute_ms INTEGER NOT NULL, strikes TEXT NOT NULL, received_ms INTEGER NOT NULL, spot REAL,
      pkg_strikes TEXT, PRIMARY KEY (symbol, root, expiration, minute_ms));
    """

    def old_db(self):
        db = sqlite3.connect(self.path)
        db.executescript(self.OLD_SCHEMA)
        db.execute("INSERT INTO snapshots VALUES ('snapshot:SPX:SPXW:2026-10-08', 'x', '{\"a\":1}')")
        db.execute("INSERT INTO gex_series VALUES ('SPX','SPXW','2026-10-08',1,'2026-10-08','t',1,2,3,4,5,6)")
        db.execute(f"INSERT INTO flow_series VALUES ('SPX','SPXW','{EXP}',{NOW},'[]',1,NULL,NULL)")
        db.commit()
        db.close()

    def test_existing_rows_get_the_label_of_what_served_them(self):
        self.old_db()
        store = self.open({"chains": "tradier", "tape": "tasty"})
        self.assertEqual(store.migrated, ["snapshots", "gex_series", "flow_series"])
        self.assertEqual(store.get_snapshot("tradier", "snapshot:SPX:SPXW:2026-10-08"), '{"a":1}')
        self.assertEqual(len(store.gex_points("tradier", "SPX", "SPXW", "2026-10-08", "2026-10-08")), 1)
        self.assertEqual(store.query("SELECT source FROM flow_series"), [("tasty",)])
        # The database as it was is kept beside it, untouched.
        backup = sqlite3.connect(self.path.with_name("db.before-sources.sqlite"))
        self.assertNotIn("source", [r[1] for r in backup.execute("PRAGMA table_info(flow_series)")])
        self.assertEqual(backup.execute("SELECT COUNT(*) FROM gex_series").fetchone(), (1,))
        backup.close()
        # Reopening finds nothing to do, and keeps no second copy.
        self.path.with_name("db.before-sources.sqlite").unlink()
        self.assertEqual(self.open({}).migrated, [])
        self.assertFalse(self.path.with_name("db.before-sources.sqlite").exists())

    def test_no_label_known_is_said_so(self):
        self.old_db()
        store = self.open({})
        self.assertEqual(store.query("SELECT DISTINCT source FROM gex_series"), [(UNKNOWN_SOURCE,)])

    def test_a_failed_migration_changes_nothing(self):
        self.old_db()
        db = sqlite3.connect(self.path)
        # A column the new table lacks: the third table's copy fails, after
        # the first two have been rebuilt.
        db.execute("ALTER TABLE flow_series ADD COLUMN bogus TEXT")
        db.commit()
        db.close()
        with self.assertRaises(sqlite3.OperationalError):
            self.open({"chains": "tradier"})
        db = sqlite3.connect(self.path)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn("snapshots_old", tables)
        self.assertNotIn("source", [r[1] for r in db.execute("PRAGMA table_info(snapshots)")])
        db.close()


class PartialColumn(Temp):
    def test_a_database_from_before_partial_gets_the_column(self):
        db = sqlite3.connect(self.path)
        db.execute("""CREATE TABLE flow_series (source TEXT NOT NULL, symbol TEXT NOT NULL,
            root TEXT NOT NULL, expiration TEXT NOT NULL, minute_ms INTEGER NOT NULL,
            strikes TEXT NOT NULL, received_ms INTEGER NOT NULL, spot REAL, pkg_strikes TEXT,
            PRIMARY KEY (source, symbol, root, expiration, minute_ms))""")
        db.execute("INSERT INTO flow_series VALUES ('tradier', 'SPX', 'SPXW', ?, ?, '[]', 0, NULL, NULL)",
                   (EXP, NOW - 3 * MIN))
        db.commit()
        db.close()
        store = self.open()
        upload(store, "tradier", [dict(minute(NOW - MIN, 5), partial=True)])
        got = tape.read_minutes(store, {"symbol": "SPX", "root": "SPXW", "expiration": EXP, "source": "tradier"}, 0)
        self.assertEqual([("partial" in r) for r in got], [False, True])


class TapeSources(Temp):
    def setUp(self):
        super().setUp()
        self.store = self.open()

    def p(self, source):
        return {"symbol": "SPX", "root": "SPXW", "expiration": EXP, "source": source}

    def test_two_sources_on_the_same_minute_never_overwrite(self):
        upload(self.store, "tradier", [minute(NOW - MIN, 5, flags=[flag(NOW - MIN, 900)])])
        upload(self.store, "tasty", [minute(NOW - MIN, 7, flags=[flag(NOW - MIN, 400)])])
        a = tape.read_minutes(self.store, self.p("tradier"), 0)
        b = tape.read_minutes(self.store, self.p("tasty"), 0)
        self.assertEqual((a[0]["strikes"][0][1], b[0]["strikes"][0][1]), (5, 7))
        self.assertEqual([f["contracts"] for f in tape.read_flags(self.store, self.p("tradier"), 0, 0)], [900])
        self.assertEqual([f["contracts"] for f in tape.read_flags(self.store, self.p("tasty"), 0, 0)], [400])

    def test_a_partial_minute_is_kept_and_a_resend_can_clear_it(self):
        m = minute(NOW - MIN, 5)
        upload(self.store, "tradier", [dict(m, partial=True), minute(NOW - 2 * MIN, 6)])
        got = {r["minuteMs"]: r for r in tape.read_minutes(self.store, self.p("tradier"), 0)}
        self.assertIs(got[NOW - MIN].get("partial"), True)
        self.assertNotIn("partial", got[NOW - 2 * MIN])
        upload(self.store, "tradier", [m])   # re-sent whole
        self.assertNotIn("partial", tape.read_minutes(self.store, self.p("tradier"), 0)[-1])
        with self.assertRaises(tape.Invalid):
            upload(self.store, "tradier", [dict(m, partial=1)])

    def test_a_resend_replaces_only_its_own_sources_flags(self):
        upload(self.store, "tradier", [minute(NOW - MIN, 5, flags=[flag(NOW - MIN, 900)])])
        upload(self.store, "tasty", [minute(NOW - MIN, 7, flags=[flag(NOW - MIN, 400)])])
        upload(self.store, "tasty", [minute(NOW - MIN, 7, flags=[])])   # tasty's minute, no flags now
        self.assertEqual(len(tape.read_flags(self.store, self.p("tasty"), 0, 0)), 0)
        self.assertEqual(len(tape.read_flags(self.store, self.p("tradier"), 0, 0)), 1)

    def test_sessions_are_per_source(self):
        upload(self.store, "tradier", [minute(NOW - MIN, 5)])
        self.assertEqual(len(tape.read_sessions(self.store, "tradier", "SPX", "SPXW")), 1)
        self.assertEqual(tape.read_sessions(self.store, "tasty", "SPX", "SPXW"), [])

    def test_choosing_a_source(self):
        upload(self.store, "tradier", [minute(NOW - 3 * MIN, 5)])
        upload(self.store, "tasty", [minute(NOW - MIN, 7)])
        pick = lambda asked, preferred: tape.choose_source(self.store, "SPX", "SPXW", asked, preferred)  # noqa: E731
        self.assertEqual(pick(None, None), ("tasty", ["tasty", "tradier"]))      # newest tape
        self.assertEqual(pick(None, "tradier")[0], "tradier")                     # the trade_stream one
        self.assertEqual(pick(None, "other")[0], "tasty")                         # preferred has none
        self.assertEqual(pick("tradier", "tasty")[0], "tradier")                  # the page's pick wins
        self.assertEqual(pick("bad id!", None)[0], "tasty")                       # junk is ignored
        self.assertEqual(tape.choose_source(self.store, "QQQ", "QQQ", None, "tradier"), ("tradier", []))

    def test_a_free_copy_refuses_uploads(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        premium = [False]
        app = FastAPI()
        app.include_router(tape.make_router(self.store, None, allowed=lambda: premium[0]))
        client = TestClient(app, client=("127.0.0.1", 50000))
        body = {"source": "tradier", "symbol": "SPX", "root": "SPXW", "expiration": EXP,
                "minutes": [minute(NOW - MIN, 5)]}
        res = client.post("/api/tape/ingest", json=body)
        self.assertEqual(res.status_code, 402)
        self.assertEqual(tape.read_minutes(self.store, self.p("tradier"), 0), [])
        premium[0] = True
        self.assertEqual(client.post("/api/tape/ingest", json=body).status_code, 200)
        self.assertEqual(len(tape.read_minutes(self.store, self.p("tradier"), 0)), 1)

    def test_an_upload_without_a_source_is_refused(self):
        for source in (None, "", "has space", "x" * 41, 7):
            body = {"symbol": "SPX", "root": "SPXW", "expiration": EXP, "minutes": []}
            if source is not None:
                body["source"] = source
            with self.assertRaises(tape.Invalid):
                tape.parse_ingest(body, NOW)

    def test_snapshots_and_series_are_per_source(self):
        snap = {"underlying": "SPX", "optionRoot": "SPXW", "expiration": EXP, "asOf": "a", "spot": 1.0,
                "gammaFlip": None, "callWall": None, "putWall": None, "totalGexComputed": 1.0,
                "totalGexComputedAbs": 1.0, "strikes": []}
        now = datetime.now(timezone.utc)
        self.store.save_snapshot("tradier", "k", snap, now)
        self.assertIsNone(self.store.get_snapshot("tasty", "k"))
        self.assertEqual(json.loads(self.store.get_snapshot("tradier", "k"))["asOf"], "a")
        from core.sessions import session_date_of
        day = session_date_of(now)
        self.assertEqual(len(self.store.gex_points("tradier", "SPX", "SPXW", EXP, day)), 1)
        self.assertEqual(self.store.gex_points("tasty", "SPX", "SPXW", EXP, day), [])


def occ(root, expiration, right, strike):
    return f"{root}{expiration[2:4]}{expiration[5:7]}{expiration[8:10]}{right}{int(strike * 1000):08d}"


class OpenInterestChange(Temp):
    """read_oi_change: the latest two settlements' open interest, paired per
    contract, beside the tape recorded between them."""

    def setUp(self):
        super().setUp()
        self.store = self.open()
        self.d1 = EXP
        self.d0 = (datetime.fromisoformat(EXP) - timedelta(days=1)).strftime("%Y-%m-%d")

    def oi(self, source, day, rows, taken_ms=None):
        taken = taken_ms or tape.expiration_day_start_ms(day) + 9 * 3_600_000
        with self.store.transaction() as db:
            db.executemany("INSERT OR REPLACE INTO open_interest VALUES (?, ?, ?, ?, ?, ?)",
                           [(source, day, c, n, taken, taken) for c, n in rows])

    def test_pairs_each_contract_beside_the_tape_between(self):
        later = (datetime.fromisoformat(EXP) + timedelta(days=7)).strftime("%Y-%m-%d")
        self.oi("tasty", self.d0, [(occ("SPXW", self.d1, "C", 100), 50), (occ("SPXW", later, "P", 95), 10),
                                   (occ("SPXW", self.d0, "C", 100), 900),        # expires d0: no later figure
                                   (occ("SPX", self.d1, "C", 100), 7)])          # another root
        self.oi("tasty", self.d1, [(occ("SPXW", self.d1, "C", 100), 80), (occ("SPXW", later, "P", 95), 4),
                                   (occ("SPXW", later, "C", 120), 3),            # listed since
                                   (occ("SPX", self.d1, "C", 100), 9)])
        self.oi("other", self.d1, [(occ("SPXW", self.d1, "C", 100), 999)])
        at = tape.expiration_day_start_ms(self.d0) + 14 * 3_600_000
        upload(self.store, "tasty", [minute(at, 30), minute(at + MIN, 5)], expiration=self.d1)
        upload(self.store, "tasty", [minute(at, 70)], expiration=self.d0)   # its own 0DTE: not paired
        got = tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", self.d1)
        self.assertEqual((got["from"], got["to"], got["paired"], got["onlyLater"], got["flowDays"]),
                         (self.d0, self.d1, 2, 1, 1))
        near, far = got["expirations"]
        self.assertEqual((near["expiration"], near["oi"], near["minutes"]), (self.d1, [[100.0, "C", 50, 80]], 2))
        # These minutes predate spread-leg separation: summed apart.
        self.assertEqual((near["strikes"], near["unsepStrikes"][0][:2]), ([], [100.0, 35]))
        self.assertEqual((far["expiration"], far["oi"], far["minutes"], far["strikes"]),
                         (later, [[95.0, "P", 10, 4]], 0, []))
        # SPX's own root reads only its own contracts.
        spx = tape.read_oi_change(self.store, "tasty", "SPX", "SPX", self.d1)
        self.assertEqual(spx["expirations"][0]["oi"], [[100.0, "C", 7, 9]])

    def test_needs_two_mornings(self):
        self.assertIsNone(tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", self.d1))
        self.oi("tasty", self.d1, [(occ("SPXW", self.d1, "C", 100), 80)])
        self.assertIsNone(tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", self.d1))
        # A later morning than `today` isn't read.
        self.oi("tasty", self.d0, [(occ("SPXW", self.d1, "C", 100), 50)])
        self.assertIsNone(tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", self.d0))

    def test_a_futures_sunday_evening_snapshot_is_mondays(self):
        # 2030-01-11 is a Friday; Sunday 19:00 ET is Monday's session, as is Monday morning's.
        exp = "2030-01-18"
        sunday = int(datetime(2030, 1, 13, 19, 0, tzinfo=timezone(timedelta(hours=-5))).timestamp() * 1000)
        self.oi("tasty", "2030-01-11", [(occ("ESW", exp, "C", 5000), 10)])
        self.oi("tasty", "2030-01-13", [(occ("ESW", exp, "C", 5000), 20)], sunday)
        self.oi("tasty", "2030-01-14", [(occ("ESW", exp, "C", 5000), 25), (occ("ESW", exp, "P", 4900), 1)],
                sunday + 15 * 3_600_000)
        got = tape.read_oi_change(self.store, "tasty", "/ES", "ESW", "2030-01-14")
        self.assertEqual((got["from"], got["to"]), ("2030-01-11", "2030-01-14"))
        # The later figure of the two Monday snapshots is kept: Monday morning's settlement.
        self.assertEqual(got["expirations"][0]["oi"], [[5000.0, "C", 10, 25]])
        self.assertEqual(got["toTakenMs"], sunday)

    def test_a_futures_evening_settlement_and_its_morning_revision(self):
        # tastytrade's /ES, 2026-11-01 to 11-03 (here 2030-01-13 to 01-15):
        # Friday's figures on the Sunday-evening snapshot; Monday's day row
        # repeats them until Monday's settlement replaces them at 22:15 ET;
        # Tuesday's row repeats Monday's, then a revision at 10:07.
        et = timezone(timedelta(hours=-5))
        at = lambda d, h, m=0: int(datetime(2030, 1, d, h, m, tzinfo=et).timestamp() * 1000)  # noqa: E731
        exp = "2030-01-18"
        put, call = occ("ESW", exp, "P", 6550), occ("ESW", exp, "C", 7600)
        self.oi("tasty", "2030-01-13", [(put, 1000), (call, 200)], at(13, 18))
        self.oi("tasty", "2030-01-14", [(put, 1000), (call, 200)], at(14, 0, 6))
        self.oi("tasty", "2030-01-14", [(put, 43049), (call, 340)], at(14, 22, 15))
        self.oi("tasty", "2030-01-15", [(put, 43049), (call, 340)], at(15, 0, 5))
        got = tape.read_oi_change(self.store, "tasty", "/ES", "ESW", "2030-01-15")
        self.assertEqual((got["from"], got["to"], got["toTakenMs"]), ("2030-01-14", "2030-01-15", at(14, 22, 15)))
        self.assertEqual(got["expirations"][0]["oi"], [[6550.0, "P", 1000, 43049], [7600.0, "C", 200, 340]])
        # The revision is the same settlement, not a new one.
        self.oi("tasty", "2030-01-15", [(put, 42949)], at(15, 10, 7))
        got = tape.read_oi_change(self.store, "tasty", "/ES", "ESW", "2030-01-15")
        self.assertEqual((got["from"], got["to"]), ("2030-01-14", "2030-01-15"))
        self.assertEqual(got["expirations"][0]["oi"], [[6550.0, "P", 1000, 42949], [7600.0, "C", 200, 340]])
        # Tuesday evening's settlement is the next one. It replaces the
        # revision in Tuesday's day row (a row keeps the day's latest
        # figure), so the change is from Monday's evening figure.
        self.oi("tasty", "2030-01-15", [(put, 40000)], at(15, 22, 12))
        got = tape.read_oi_change(self.store, "tasty", "/ES", "ESW", "2030-01-15")
        self.assertEqual((got["from"], got["to"]), ("2030-01-15", "2030-01-16"))
        self.assertEqual(got["expirations"][0]["oi"], [[6550.0, "P", 43049, 40000], [7600.0, "C", 340, 340]])

    def test_a_revision_first_had_late_is_not_a_settlement(self):
        # 2026-11-02: Friday's figures first had Sunday 18:00; Friday's
        # revision (one contract of many) had Monday 11:58, more than the
        # window later; Monday's settlement at 22:15.
        et = timezone(timedelta(hours=-5))
        at = lambda d, h, m=0: int(datetime(2030, 1, d, h, m, tzinfo=et).timestamp() * 1000)  # noqa: E731
        cs = [occ("ESW", "2030-01-18", "P", 6000 + 5 * k) for k in range(200)]
        self.oi("tasty", "2030-01-13", [(c, 100) for c in cs], at(13, 18))
        self.oi("tasty", "2030-01-14", [(c, 100) for c in cs], at(14, 0, 6))
        self.oi("tasty", "2030-01-14", [(cs[0], 62)], at(14, 11, 58))
        self.oi("tasty", "2030-01-14", [(c, 150) for c in cs[1:]], at(14, 22, 15))
        got = tape.read_oi_change(self.store, "tasty", "/ES", "ESW", "2030-01-14")
        self.assertEqual((got["from"], got["to"], got["toTakenMs"]), ("2030-01-14", "2030-01-15", at(14, 22, 15)))
        oi = got["expirations"][0]["oi"]
        self.assertEqual((oi[0], oi[1]), ([6000.0, "P", 62, 62], [6005.0, "P", 100, 150]))

    def test_a_settlement_is_dated_when_its_figures_were_first_had(self):
        # The day's first snapshot (00:02) still held the day before's
        # figures; the morning's settlement came at 06:36.
        c = occ("SPXW", self.d1, "C", 100)
        start = tape.expiration_day_start_ms(self.d0)
        self.oi("tasty", self.d0, [(c, 50)], start + 9 * 3_600_000)
        self.oi("tasty", self.d1, [(c, 50)], start + 1440 * MIN + 2 * MIN)
        self.oi("tasty", self.d1, [(c, 80)], start + 1440 * MIN + 396 * MIN)
        got = tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", self.d1)
        self.assertEqual((got["fromTakenMs"], got["toTakenMs"]), (start + 9 * 3_600_000, start + 1440 * MIN + 396 * MIN))

    def test_a_day_repeating_the_one_before_is_not_a_new_settlement(self):
        # 2030-01-10 Thursday, 01-11 Friday, 01-13 Sunday (a run starting the
        # evening before), 01-14 Monday with Friday's settlement. Monday's
        # change is Friday's session, beside Friday's tape.
        c = occ("SPXW", "2030-01-18", "C", 100)
        self.oi("tasty", "2030-01-10", [(c, 10)])
        self.oi("tasty", "2030-01-11", [(c, 30)])
        self.oi("tasty", "2030-01-13", [(c, 30)])
        self.oi("tasty", "2030-01-14", [(c, 45)])
        got = tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", "2030-01-14")
        self.assertEqual((got["from"], got["to"]), ("2030-01-11", "2030-01-14"))
        self.assertEqual(got["expirations"][0]["oi"], [[100.0, "C", 30, 45]])
        # Before Tuesday's settlement reaches the vendor, Tuesday repeats Monday: still Monday's change.
        self.oi("tasty", "2030-01-15", [(c, 45)])
        got = tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", "2030-01-15")
        self.assertEqual((got["from"], got["to"]), ("2030-01-11", "2030-01-14"))
        # Two days that are one settlement aren't a pair.
        with self.store.transaction() as db:
            db.execute("DELETE FROM open_interest WHERE trade_date < '2030-01-14'")
        self.assertIsNone(tape.read_oi_change(self.store, "tasty", "SPX", "SPXW", "2030-01-15"))


class UploadedData(Temp):
    """uploaded and delete_uploaded: the dashboard's own copy, by source,
    which deleting tape leaves."""

    oi = OpenInterestChange.oi

    def setUp(self):
        super().setUp()
        self.store = self.open()
        # Now's trading day (its 00:00 UTC start is always behind now).
        self.d1 = datetime.fromtimestamp(NOW / 1000, timezone.utc).strftime("%Y-%m-%d")
        self.d0 = (datetime.fromisoformat(self.d1) - timedelta(days=1)).strftime("%Y-%m-%d")
        self.at0 = tape.expiration_day_start_ms(self.d0) + 14 * 3_600_000
        self.at1 = NOW - MIN
        for source in ("tasty", "tradier"):
            upload(self.store, source, [minute(self.at0, 1, flags=[flag(self.at0, 900)]), minute(self.at1, 2)])
            self.oi(source, self.d0, [(occ("SPXW", EXP, "C", 100), 5)])
            self.oi(source, self.d1, [(occ("SPXW", EXP, "C", 100), 6)])
        # A future's session for d1 starts the evening before, at 22:00 UTC.
        self.fut = tape.expiration_day_start_ms(self.d1, True) + MIN
        upload(self.store, "tasty", [minute(self.fut, 3)], symbol="/ES", root="ESW")

    def count(self, table, source):
        return self.store.query(f"SELECT COUNT(*) FROM {table} WHERE source = ?", (source,))[0][0]

    def test_lists_each_sources_days(self):
        got = {s["source"]: s for s in tape.uploaded(self.store)}
        self.assertEqual(sorted(got), ["tasty", "tradier"])
        self.assertEqual((got["tradier"]["flowFirst"], got["tradier"]["oiFirst"], got["tradier"]["oiLast"]),
                         (self.d0, self.d0, self.d1))

    def test_deletes_days_before_a_date_for_one_source(self):
        n = tape.delete_uploaded(self.store, "tasty", self.d1)
        self.assertEqual(n, 3)   # d0's minute, its large order, its open interest
        self.assertEqual([self.count(t, "tasty") for t in ("flow_series", "flow_flags", "open_interest")],
                         [2, 0, 1])
        # The future's session for d1, begun the evening before, stays.
        self.assertEqual(len(tape.read_minutes(self.store, {"source": "tasty", "symbol": "/ES", "root": "ESW",
                                                            "expiration": EXP, "day": self.d1}, 0)), 1)
        # The other source is untouched.
        self.assertEqual([self.count(t, "tradier") for t in ("flow_series", "flow_flags", "open_interest")],
                         [2, 1, 2])

    def test_deletes_all_of_one_source(self):
        tape.delete_uploaded(self.store, "tasty", None)
        self.assertEqual([s["source"] for s in tape.uploaded(self.store)], ["tradier"])

    def test_refuses_junk(self):
        for source, before in (("", None), ("a b", None), ("tasty", "yesterday")):
            with self.assertRaises(ValueError):
                tape.delete_uploaded(self.store, source, before)


class Recorded(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_combos("spx:spxw, SPY ,,spy"), [Combo("SPX", "SPXW"), Combo("SPY", "SPY")])
        self.assertEqual(parse_combos(["NDX:NDXP", "QQQ"]), [Combo("NDX", "NDXP"), Combo("QQQ", "QQQ")])
        for bad in ("SP X", "SPX:", ":SPXW", 5, [5]):
            with self.assertRaises(ValueError):
                parse_combos(bad)

    def test_parse_futures(self):
        # A future keeps its slash and always names its root.
        (es,) = parse_combos("/es:esw")
        self.assertEqual((es, es.future, Combo("SPX", "SPXW").future), (Combo("/ES", "ESW"), True, False))
        for bad in ("/ES", "//ES:ESW", "/:ESW", "/ES:/ESW"):
            with self.assertRaises(ValueError):
                parse_combos(bad)

    def test_settings_and_defaults(self):
        # Nothing by default: a member records only what they choose.
        self.assertEqual(recorded_combos({}), ([], []))
        combos, nxt = recorded_combos({"recorder": {"combos": ["IWM"], "all_combos": []}})
        self.assertEqual((combos, nxt), ([Combo("IWM", "IWM")], []))
        with self.assertRaisesRegex(ValueError, r"\[recorder\] combos"):
            recorded_combos({"recorder": {"combos": "SP X"}})


# -- the bundled modules' routes --------------------------------------------

class FakeConn:
    def __init__(self, caps):
        self.caps = caps
        self.name = self.title = "fake"

    def capabilities(self):
        return self.caps


def request(query: str) -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [],
                    "query_string": query.encode()})


class BundledRoutes(Temp):
    def router(self, name, routes):
        store = self.open()
        conns = Connections({"tradier": FakeConn(["option_chains", "quotes", "trade_stream"])}, routes)
        recording = type("Recording", (), {"combos": [Combo("SPX", "SPXW")], "all_combos": [Combo("SPX", "SPXW")],
                                           "recorded": lambda self: (self.combos, self.all_combos)})()
        ctx = ModuleContext(conns, store, {}, {"default_symbol": "SPX"}, recording)
        m = next(m for m in discover(ROOT / "modules") if m.name == name)
        from server.modules import _load_router
        router = _load_router(m, ctx)
        return store, {r.path: r.endpoint for r in router.routes}

    def test_flow_reads_by_source_and_lists_them(self):
        store, ep = self.router("flow", {"trade_stream": "tradier"})
        upload(store, "tradier", [minute(NOW - 2 * MIN, 5)])
        upload(store, "tasty", [minute(NOW - MIN, 7)])
        q = f"symbol=SPX&root=SPXW&expiration={EXP}"
        res = ep["/minutes"](request(q))
        self.assertEqual((res["source"], res["sources"]), ("tradier", ["tasty", "tradier"]))
        self.assertEqual(res["minutes"][0]["strikes"][0][1], 5)
        self.assertEqual(ep["/minutes"](request(q + "&source=tasty"))["minutes"][0]["strikes"][0][1], 7)
        self.assertEqual(ep["/sessions"](request(q + "&source=tasty"))["source"], "tasty")
        self.assertEqual(ep["/flags"](request(q))["source"], "tradier")
        self.assertEqual(ep["/recorded"](), {"combos": [{"symbol": "SPX", "root": "SPXW", "all": True, "recording": True}]})
        self.assertEqual(ep["/minutes"](request(q + "&since=inf"))["minutes"][0]["minuteMs"], NOW - 2 * MIN)

    def test_flow_all_expirations_reads_every_one_as_one(self):
        store, ep = self.router("flow", {"trade_stream": "tradier"})
        later = (datetime.fromisoformat(EXP) + timedelta(days=7)).strftime("%Y-%m-%d")
        both = minute(NOW - 2 * MIN, 5, flags=[flag(NOW - 2 * MIN, 50)])
        both["pkgStrikes"] = []
        upload(store, "tradier", [both])
        later_min = minute(NOW - 2 * MIN, 3, flags=[flag(NOW - 2 * MIN, 70)])
        later_min["strikes"].append([105.0, 4] + [0] * 11)
        upload(store, "tradier", [later_min, minute(NOW - MIN, 2)], expiration=later)
        res = ep["/minutes"](request("symbol=SPX&root=SPXW&expiration=ALL"))
        first, second = res["minutes"]
        self.assertEqual([r[:2] for r in first["strikes"]], [[100.0, 8], [105.0, 4]])
        # One expiration's minute didn't separate spreads, so the sum can't say.
        self.assertNotIn("pkgStrikes", first)
        self.assertEqual(second["strikes"][0][1], 2)
        flags = ep["/flags"](request("symbol=SPX&root=SPXW&expiration=ALL"))["flags"]
        self.assertEqual(sorted((f["contracts"], f["expiration"]) for f in flags), [(50, EXP), (70, later)])
        # One expiration alone is as before, without the expiration on each flag.
        one = ep["/flags"](request(f"symbol=SPX&root=SPXW&expiration={EXP}"))["flags"]
        self.assertEqual([(f["contracts"], "expiration" in f) for f in one], [(50, False)])
        self.assertEqual(ep["/minutes"](request(f"symbol=SPX&root=SPXW&expiration={EXP}"))["minutes"][0]["strikes"][0][1], 5)

    def test_gex_reads_the_option_chains_source(self):
        store, ep = self.router("gex", {"option_chains": "tradier", "quotes": "tradier"})
        store._db.execute("INSERT INTO snapshots VALUES ('tasty', ?, 'x', '{\"from\":\"tasty\"}')",
                          (f"snapshot:SPX:SPXW:{EXP}",))
        res = ep["/snapshot"](request(f"symbol=SPX&root=SPXW&expiration={EXP}"))
        self.assertEqual(res.status_code, 404)   # tasty's snapshot is not tradier's
        store._db.execute("INSERT INTO snapshots VALUES ('tradier', ?, 'x', '{\"from\":\"tradier\"}')",
                          (f"snapshot:SPX:SPXW:{EXP}",))
        res = ep["/snapshot"](request(f"symbol=SPX&root=SPXW&expiration={EXP}"))
        self.assertEqual(json.loads(res.body)["from"], "tradier")

    # Option volume and flow GEX are the Flow tab's: the GEX tab's routes
    # serve the snapshot without them, apart from the flow GEX totals its GEX
    # tile shows; the Flow tab's serve only them.
    SNAP = {
        "asOf": "2030-01-02T15:00:00.000Z", "underlying": "SPX", "optionRoot": "SPXW",
        "expiration": EXP, "spot": 100.0, "callWall": 105.0, "putWall": 95.0, "gammaFlip": 99.0,
        "totalGexComputed": 1.0, "totalGexComputedAbs": 1.0, "totalGexVolume": 2.0, "totalGexVolumeAbs": 3.0,
        "strikes": [{"strike": 100.0, "callOi": 7, "putOi": 8, "gexComputed": 1.0,
                     "callVolume": 3, "putVolume": 4, "callGexVolume": 5.0, "putGexVolume": 6.0}],
        "byExpiration": [{"expiration": EXP, "points": [
            {"strike": 100.0, "gex": 1.0, "callOi": 7, "putOi": 8, "callVolume": 3, "putVolume": 4}]}],
    }

    def save_snap(self, store, source):
        store._db.execute("INSERT INTO snapshots VALUES (?, ?, 'x', ?)",
                          (source, f"snapshot:SPX:SPXW:{EXP}", json.dumps(self.SNAP)))

    def test_gex_snapshot_has_volume_only_as_totals(self):
        store, ep = self.router("gex", {"option_chains": "tradier", "quotes": "tradier"})
        self.save_snap(store, "tradier")
        snap = json.loads(ep["/snapshot"](request(f"symbol=SPX&root=SPXW&expiration={EXP}")).body)
        self.assertEqual((snap["totalGexVolume"], snap["totalGexVolumeAbs"]), (2.0, 3.0))
        self.assertEqual(snap["strikes"], [{"strike": 100.0, "callOi": 7, "putOi": 8, "gexComputed": 1.0}])
        self.assertEqual(snap["byExpiration"][0]["points"],
                         [{"strike": 100.0, "gex": 1.0, "callOi": 7, "putOi": 8}])
        self.assertEqual(snap["totalGexComputed"], 1.0)
        self.assertNotIn("/volume-history", ep)

    def test_flow_option_volume_is_only_volume(self):
        store, ep = self.router("flow", {"option_chains": "tradier"})
        q = f"symbol=SPX&root=SPXW&expiration={EXP}"
        self.assertEqual(ep["/option-volume"](request(q)).status_code, 404)
        self.save_snap(store, "tasty")   # another connection's: not read
        self.assertEqual(ep["/option-volume"](request(q)).status_code, 404)
        self.save_snap(store, "tradier")
        view = json.loads(ep["/option-volume"](request(q)).body)
        self.assertEqual(view["strikes"], [{"strike": 100.0, "callVolume": 3, "putVolume": 4,
                                            "callGexVolume": 5.0, "putGexVolume": 6.0}])
        self.assertEqual(view["byExpiration"][0]["points"], [{"strike": 100.0, "callVolume": 3, "putVolume": 4}])
        self.assertEqual((view["totalGexVolume"], view["spot"], view["callWall"]), (2.0, 100.0, 105.0))
        self.assertNotIn("totalGexComputed", view)

    def test_flow_volume_history_reads_the_option_chains_source(self):
        store, ep = self.router("flow", {"option_chains": "tradier"})
        now = datetime.fromtimestamp(NOW / 1000, timezone.utc)
        store.save_snapshot("tradier", f"snapshot:SPX:SPXW:{EXP}", self.SNAP, now)
        store.save_snapshot("tasty", f"snapshot:SPX:SPXW:{EXP}", self.SNAP, now)
        session = session_date_of(now)
        res = ep["/volume-history"](request(f"symbol=SPX&root=SPXW&expiration={EXP}&session={session}"))
        self.assertEqual(len(res["readings"]), 1)
        self.assertEqual(res["readings"][0]["strikes"], [{"strike": 100.0, "callVolume": 3, "putVolume": 4}])

    def test_flow_volume_needs_option_chains(self):
        from connectors import NotConnected
        _, ep = self.router("flow", {"trade_stream": "tradier"})
        with self.assertRaises(NotConnected):
            ep["/option-volume"](request(f"symbol=SPX&root=SPXW&expiration={EXP}"))


if __name__ == "__main__":
    unittest.main()
