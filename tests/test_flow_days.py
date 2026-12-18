"""Sessions as trading days (server/tape.py): one expiration's tape read one
day at a time, and the sessions list giving each day its front expiration, so
a stock recorded on its nearest expiration (AAPL's Friday, on a Tuesday) shows
on the day it traded. Made-up data, temporary files.

    python -m unittest discover -s tests -t .
"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.sessions import ET, tape_day
from server import tape
from server.store import Store

MIN = 60_000
TUE, WED, THU, FRI, NEXT_FRI = "2026-09-29", "2026-09-30", "2026-10-01", "2026-10-02", "2026-10-09"


def at(day, hhmm="14:00"):
    """Epoch ms of `hhmm` UTC on `day` (14:00 UTC is 10:00 ET)."""
    return int(datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=timezone.utc).timestamp() * 1000)


NOW = at(FRI, "21:00")


def upload(store, symbol, root, expiration, day, calls=5, n=1):
    minutes = []
    for i in range(n):
        ms = at(day) + i * MIN
        minutes.append({"minuteMs": ms, "strikes": [[100.0, calls] + [0] * 11], "flags": [
            {"tsMs": ms + 1, "right": "C", "strike": 100.0, "contracts": calls, "bought": calls,
             "sold": 0, "unclassified": 0, "premium": 300_000.0, "vwap": 2.0, "exchanges": 1, "fills": 1}]})
    body = {"source": "tradier", "symbol": symbol, "root": root, "expiration": expiration, "minutes": minutes}
    combo, mins = tape.parse_ingest(body, NOW)
    tape._store_minutes(store, "tradier", combo, mins, NOW)


class FlowDays(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "db.sqlite")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def p(self, symbol, root, expiration, day=None):
        out = {"symbol": symbol, "root": root, "expiration": expiration, "source": "tradier"}
        if day:
            out["day"] = day
        return out

    def test_stored_tape_stays_listed(self):
        """Every combo with tape is listed, recorded here or not, and says
        whether a day of it holds more than one expiration."""
        self.assertEqual(tape.stored(self.store), [])
        upload(self.store, "SPX", "SPXW", TUE, TUE)
        upload(self.store, "SPX", "SPXW", WED, TUE)            # the 1DTE beside it
        upload(self.store, "AAPL", "AAPL", FRI, TUE)
        upload(self.store, "AAPL", "AAPL", FRI, WED)           # one expiration a day
        self.assertEqual(tape.stored(self.store),
                         [("AAPL", "AAPL", False), ("SPX", "SPXW", True)])

    def test_a_futures_day_is_its_session(self):
        """/ES's Monday session runs from 18:00 ET Sunday: an evening minute
        and a Monday-afternoon one are the same day, and the session's
        expiration. Before 22:00 UTC is the session before."""
        sun, mon = "2026-10-18", "2026-10-19"
        evening = at(sun, "23:30")     # 19:30 EDT Sunday
        afternoon = at(mon, "19:00")   # 15:00 EDT Monday
        before = at(sun, "21:00")      # 17:00 EDT Sunday: the halt, Sunday's
        now = at(mon, "20:00")
        for ms in (evening, afternoon, before):
            body = {"source": "tastytrade", "symbol": "/ES", "root": "ESW", "expiration": mon,
                    "minutes": [{"minuteMs": ms, "strikes": [[7700.0, 2] + [0] * 11]}]}
            combo, mins = tape.parse_ingest(body, now)
            tape._store_minutes(self.store, "tastytrade", combo, mins, now)
        p = {"symbol": "/ES", "root": "ESW", "expiration": mon, "source": "tastytrade", "day": mon}
        self.assertEqual([m["minuteMs"] for m in tape.read_minutes(self.store, p, 0)], [evening, afternoon])
        days = [s["day"] for s in tape.read_sessions(self.store, "tastytrade", "/ES", "ESW")]
        self.assertEqual(days, [mon, sun])
        # A stock's day starts at 00:00 UTC, 20:00 EDT the evening before.
        self.assertEqual(tape.expiration_day_start_ms(mon), at(mon, "00:00"))
        self.assertEqual(tape.expiration_day_start_ms(mon, futures=True), at(sun, "22:00"))

    def test_overnight_tape_is_the_next_days(self):
        """A stock recorded overnight (from 20:00 ET the evening before) for
        Monday's expiration reads as Monday's, with Monday's day hours; a
        Friday-afternoon minute stays Friday's."""
        sun, mon = "2026-10-18", "2026-10-19"
        evening = at(mon, "00:30")     # 20:30 EDT Sunday
        before = at(sun, "23:30")      # 19:30 EDT Sunday: still Sunday's
        afternoon = at(mon, "19:00")   # 15:00 EDT Monday
        now = at(mon, "20:00")
        for ms in (before, evening, afternoon):
            body = {"source": "tradier", "symbol": "SPX", "root": "SPXW", "expiration": mon,
                    "minutes": [{"minuteMs": ms, "strikes": [[6700.0, 2] + [0] * 11]}]}
            combo, mins = tape.parse_ingest(body, now)
            tape._store_minutes(self.store, "tradier", combo, mins, now)
        got = tape.read_minutes(self.store, self.p("SPX", "SPXW", mon, mon), 0)
        self.assertEqual([m["minuteMs"] for m in got], [evening, afternoon])
        days = [s["day"] for s in tape.read_sessions(self.store, "tradier", "SPX", "SPXW")]
        self.assertEqual(days, [mon, sun])
        # The day now is the UTC date: Monday's from 20:00 EDT Sunday.
        et = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(ET)  # noqa: E731
        self.assertEqual(tape_day(et(evening)), mon)
        self.assertEqual(tape_day(et(before)), sun)

    def test_a_futures_symbol_has_one_slash(self):
        body = {"source": "tastytrade", "symbol": "/ES/ES", "root": "ESW", "expiration": FRI, "minutes": []}
        with self.assertRaises(tape.Invalid):
            tape.parse_ingest(body, NOW)

    def test_one_expiration_read_a_day_at_a_time(self):
        # AAPL's Friday recorded Tuesday through Friday, a different count each day.
        for i, day in enumerate((TUE, WED, THU, FRI)):
            upload(self.store, "AAPL", "AAPL", FRI, day, calls=i + 1, n=i + 1)
        for i, day in enumerate((TUE, WED, THU, FRI)):
            got = tape.read_minutes(self.store, self.p("AAPL", "AAPL", FRI, day), 0)
            self.assertEqual([m["strikes"][0][1] for m in got], [i + 1] * (i + 1), day)
            flags = tape.read_flags(self.store, self.p("AAPL", "AAPL", FRI, day), 0, 0)
            self.assertEqual(len(flags), i + 1, day)
        # No day: a past expiration's own day, as before.
        self.assertEqual(len(tape.read_minutes(self.store, self.p("AAPL", "AAPL", FRI), 0)), 4)

    def test_each_day_lists_its_front_expiration(self):
        upload(self.store, "AAPL", "AAPL", FRI, TUE)
        upload(self.store, "AAPL", "AAPL", NEXT_FRI, TUE)     # "next expiration too"
        upload(self.store, "AAPL", "AAPL", FRI, WED, n=2)
        upload(self.store, "AAPL", "AAPL", FRI, FRI, n=3)
        upload(self.store, "AAPL", "AAPL", NEXT_FRI, FRI)
        got = [(s["day"], s["expiration"], s["minutes"])
               for s in tape.read_sessions(self.store, "tradier", "AAPL", "AAPL")]
        self.assertEqual(got, [(FRI, FRI, 3), (WED, FRI, 2), (TUE, FRI, 1)])

    def test_each_day_lists_every_expiration_with_tape(self):
        upload(self.store, "AAPL", "AAPL", FRI, TUE, n=2)
        upload(self.store, "AAPL", "AAPL", NEXT_FRI, TUE)
        upload(self.store, "AAPL", "AAPL", FRI, WED)
        got = {s["day"]: [(e["expiration"], e["minutes"]) for e in s["expirations"]]
               for s in tape.read_sessions(self.store, "tradier", "AAPL", "AAPL")}
        self.assertEqual(got, {TUE: [(FRI, 2), (NEXT_FRI, 1)], WED: [(FRI, 1)]})
        # The later one reads on its own, on the day it traded.
        self.assertEqual(len(tape.read_minutes(self.store, self.p("AAPL", "AAPL", NEXT_FRI, TUE), 0)), 1)

    def test_a_0dte_day_hides_the_1dte_recorded_beside_it(self):
        upload(self.store, "SPX", "SPXW", TUE, TUE, n=2)
        upload(self.store, "SPX", "SPXW", WED, TUE)            # the 1DTE, recorded Tuesday
        upload(self.store, "SPX", "SPXW", WED, WED, n=3)
        got = [(s["day"], s["expiration"]) for s in tape.read_sessions(self.store, "tradier", "SPX", "SPXW")]
        self.assertEqual(got, [(WED, WED), (TUE, TUE)])
        # The 1DTE's day before is still kept apart from its own day.
        self.assertEqual(len(tape.read_minutes(self.store, self.p("SPX", "SPXW", WED), 0)), 3)
        self.assertEqual(len(tape.read_minutes(self.store, self.p("SPX", "SPXW", WED, TUE), 0)), 1)

    def test_by_expiration_sums_each_one_over_the_window(self):
        upload(self.store, "SPX", "SPXW", WED, TUE, calls=2, n=3)     # 0DTE... of Wed, traded Tue
        upload(self.store, "SPX", "SPXW", FRI, TUE, calls=5, n=2)
        upload(self.store, "SPX", "SPXW", FRI, WED, calls=7)          # another day: not counted
        p = {**self.p("SPX", "SPXW", "ALL", TUE)}
        got = tape.read_by_expiration(self.store, p, 0, 0)
        self.assertEqual([(e["expiration"], e["minutes"], e["unseparated"]) for e in got["expirations"]],
                         [(WED, 3, 3), (FRI, 2, 2)])
        # Minutes without separated spread legs land in unsepStrikes.
        self.assertEqual(got["expirations"][0]["unsepStrikes"][0][:2], [100.0, 6])
        self.assertEqual(got["expirations"][0]["strikes"], [])
        self.assertEqual((got["firstMs"], got["lastMs"]), (at(TUE), at(TUE) + 2 * MIN))
        # A window: only its minutes.
        got = tape.read_by_expiration(self.store, p, at(TUE) + MIN, at(TUE) + 2 * MIN)
        self.assertEqual([(e["expiration"], e["minutes"]) for e in got["expirations"]], [(WED, 1), (FRI, 1)])
        # An expiration already past on the day isn't listed.
        upload(self.store, "SPX", "SPXW", TUE, WED)
        got = tape.read_by_expiration(self.store, {**p, "day": WED}, 0, 0)
        self.assertEqual([e["expiration"] for e in got["expirations"]], [FRI])

    def test_premium_is_stored_and_read_with_the_contracts(self):
        ms = at(TUE)
        row, prem = [100.0, 4] + [0] * 11, [100.0, 2000] + [0] * 11
        body = {"source": "tradier", "symbol": "SPX", "root": "SPXW", "expiration": WED, "minutes": [
            {"minuteMs": ms, "strikes": [row], "pkgStrikes": [], "premStrikes": [prem], "pkgPremStrikes": []},
            {"minuteMs": ms + MIN, "strikes": [row], "pkgStrikes": []}]}     # an older recorder: no premium
        combo, mins = tape.parse_ingest(body, NOW)
        tape._store_minutes(self.store, "tradier", combo, mins, NOW)
        got = tape.read_minutes(self.store, self.p("SPX", "SPXW", WED, TUE), 0)
        self.assertEqual((got[0]["premStrikes"], got[0]["pkgPremStrikes"]), ([prem], []))
        self.assertNotIn("premStrikes", got[1])
        # All expirations: premium only for a minute where every expiration sent it.
        upload(self.store, "SPX", "SPXW", FRI, TUE)                      # older recorder, same minute
        both = tape.read_minutes(self.store, self.p("SPX", "SPXW", "ALL", TUE), 0)
        self.assertNotIn("premStrikes", both[0])
        # By expiration: summed where sent, the rest counted as unpriced.
        by = {e["expiration"]: e for e in tape.read_by_expiration(
            self.store, self.p("SPX", "SPXW", "ALL", TUE), 0, 0)["expirations"]}
        self.assertEqual((by[WED]["premStrikes"], by[WED]["unpriced"]), ([prem], 1))
        self.assertEqual((by[FRI]["premStrikes"], by[FRI]["unpriced"]), ([], 1))

    def test_premium_is_checked(self):
        ms = at(TUE)
        row = [100.0, 4] + [0] * 11

        def bad(**minute):
            body = {"source": "tradier", "symbol": "SPX", "root": "SPXW", "expiration": WED,
                    "minutes": [{"minuteMs": ms, "strikes": [row], **minute}]}
            with self.assertRaises(tape.Invalid):
                tape.parse_ingest(body, NOW)
        bad(premStrikes=[[105.0, 10] + [0] * 11])                       # a strike with no contracts
        bad(premStrikes=[[100.0, -1] + [0] * 11])                       # negative dollars
        bad(premStrikes=[[100.0, 1.5] + [0] * 11])                      # not whole dollars
        bad(pkgStrikes=[], premStrikes=[[100.0, 10] + [0] * 11],
            pkgPremStrikes=[[100.0, 99] + [0] * 11])                    # a leg worth more than its strike
        bad(pkgPremStrikes=[])                                          # legs without the premium rows
        # Rounding slack: a leg a dollar over its strike's rounded total is fine.
        tape.parse_ingest({"source": "tradier", "symbol": "SPX", "root": "SPXW", "expiration": WED,
                           "minutes": [{"minuteMs": ms, "strikes": [row], "pkgStrikes": [row],
                                        "premStrikes": [[100.0, 10] + [0] * 11],
                                        "pkgPremStrikes": [[100.0, 11] + [0] * 11]}]}, NOW)

    def test_day_of(self):
        self.assertEqual(tape.day_of({"expiration": FRI, "day": TUE}), TUE)
        self.assertEqual(tape.day_of({"expiration": FRI, "day": "junk"}), FRI)
        self.assertEqual(tape.day_of({"expiration": FRI}), FRI)
        today = tape_day(tape.now_et())   # the UTC date: tape rolls at 19:00/20:00 ET
        self.assertEqual(tape.day_of({"expiration": "2999-01-01"}), today)


if __name__ == "__main__":
    unittest.main()
