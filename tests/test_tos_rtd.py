"""The TOS RTD connector against a fake of thinkorswim's RTD server: the
shared contract plus TOS's own quirks (connectors/tos_rtd.py's header lists
them).

The fake answers topics the way Tos.RTD does: numbers as floats, IV as a
"18.00%" string, "N/A" for anything not listed. Every number here is made
up. Real values in the repo would be redistribution (ROADMAP.md, boundary 1).
"""

import re
import threading
import time
import unittest
from datetime import date, datetime
from unittest import mock

from connectors import tos_rtd
from connectors.base import ConnectorError
from connectors.tos_rtd import (TosRtdConnector, _RtdClient, candidate_expirations, occ,
                                strike_grid, tos_option)
from core.sessions import ET
from tests.contract import ConnectorContract

TODAY = datetime(2030, 1, 1, 10, 0, tzinfo=ET)       # a Tuesday
DAILY, DAILY2, MONTHLY = "2030-01-02", "2030-01-03", "2030-01-18"   # the 18th: third Friday
STRIKES = (4950.0, 5000.0, 5005.0, 5050.0, 5900.0)   # 5900 is outside the 10% range
MANY = tuple(float(k) for k in range(4900, 5105, 5))         # 41 strikes, for the strike count
LISTED = {("SPXW", DAILY): STRIKES, ("SPXW", DAILY2): MANY, ("SPX", MONTHLY): (5000.0, 5050.0)}
TOS_OPTION = re.compile(r"^\.([A-Z]+)(\d{6})([CP])(\d+(?:\.\d+)?)$")
UNDERLYINGS = {"SPX": {"LAST": 5003.2, "CLOSE": 4990.0}, "SPY": {"LAST": 500.1, "CLOSE": 499.0},
               "/ES:XCME": {"LAST": 5010.0, "CLOSE": 5000.0}, "/ZB:XCBT": {"LAST": "103'13"}}

# E-mini S&P series, by TOS code: (the date its description gives, AM settled).
# E2BF30 would be Tuesday 8 Jan but describes 1 Jan, as an expired series
# still answers: it must not be listed.
ES_SERIES = {"E1CF30": ("2030-01-02", False), "EW1F30": ("2030-01-04", False),
             "EWF30": ("2030-01-31", False), "E2BF30": ("2030-01-01", False),
             "EW3H30": ("2030-03-15", False), "ESH30": ("2030-03-15", True)}
ES_STRIKES = (4950.0, 5000.0, 5050.0)
TOS_FUTURE_OPTION = re.compile(r"^\./([A-Z0-9]+?)([CP])(\d+(?:\.\d+)?):XCME$")


def contract_value(field, root, exp, right, strike):
    if (root, exp) not in LISTED or strike not in LISTED[(root, exp)]:
        return "N/A"
    untraded = strike == 5050.0            # listed, no trades yet: VOLUME is "N/A"
    return {"STRIKE": strike, "BID": 1.1, "ASK": 1.3, "LAST": "N/A" if untraded else 1.2,
            "VOLUME": "N/A" if untraded else 40.0, "OPEN_INT": 900.0,
            "GAMMA": 0.004, "IMPL_VOL": "--" if strike == 4950.0 else "18.00%"}.get(field, "N/A")


def es_value(field, code, right, strike):
    if code not in ES_SERIES or strike not in ES_STRIKES:
        return "N/A"
    exp, am = ES_SERIES[code]
    if field == "DESCRIPTION":
        when = date.fromisoformat(exp).strftime("%d %b %y").upper().lstrip("0")
        return (f"/ESH30:XCME 1/50 {when}{' (AM Settled)' if am else ''} "
                f"/{code}:XCME {strike:g} {'CALL' if right == 'C' else 'PUT'}")
    return {"STRIKE": strike, "BID": 20.0, "ASK": 20.5, "LAST": 20.25, "VOLUME": 12.0,
            "OPEN_INT": 300.0, "GAMMA": 0.002, "IMPL_VOL": "15.00%"}.get(field, "N/A")


def value_of(field, symbol):
    m = TOS_FUTURE_OPTION.match(symbol)
    if m:
        return es_value(field, m[1], m[2], float(m[3]))
    if not symbol.startswith("."):
        return UNDERLYINGS.get(symbol, {}).get(field, "N/A")
    m = TOS_OPTION.match(symbol)
    if not m:
        return "N/A"
    exp = f"20{m[2][:2]}-{m[2][2:4]}-{m[2][4:]}"
    return contract_value(field, m[1], exp, m[3], float(m[4]))


class FakeTos:
    """Tos.RTD as _RtdClient sees it. `transient`: answer "N/A" first and
    the real value on the next refresh, as TOS can when thousands of topics
    arrive at once."""

    def __init__(self, on_update, on_disconnect, transient=False):
        self.on_update, self.on_disconnect = on_update, on_disconnect
        self.transient = transient
        self.topics = {}          # id -> (field, symbol)
        self.pending = []         # (id, value) for the next refresh
        self.later = []
        self.connects = 0
        self.terminated = False
        self.silent = False       # stops calling UpdateNotify (RefreshData still works)
        self.stuck = False        # stops calling it and RefreshData brings nothing
        self.lock = threading.Lock()

    def connect(self, tid, field, symbol):
        self.connects += 1
        self.topics[tid] = (field, symbol)
        value = value_of(field, symbol)
        with self.lock:
            if self.transient and value != "N/A":
                self.pending.append((tid, "N/A"))
                self.later.append((tid, value))
            else:
                self.pending.append((tid, value))

    def tick(self):
        with self.lock:
            if self.pending and not (self.silent or self.stuck):
                self.on_update()

    def refresh(self):
        with self.lock:
            if self.stuck:
                return []
            out, self.pending, self.later = self.pending, self.later, []
        return out

    def disconnect(self, tid):
        self.topics.pop(tid)

    def heartbeat(self):
        return 1

    def terminate(self):
        self.terminated = True


class Rig:
    """A client wired to fakes, keeping each FakeTos it opened."""

    def __init__(self, fail=False, transient=False, **kw):
        self.servers = []
        self.fail, self.transient = fail, transient
        opts = dict(quiet_s=0.05, max_s=1.0, retry_s=0.2)
        opts.update(kw)
        self.client = _RtdClient(open_server=self.open, pump=self.pump, start=lambda: None, **opts)

    def open(self, on_update, on_disconnect):
        if self.fail:
            raise OSError("[WinError -2147221005] Invalid class string")
        s = FakeTos(on_update, on_disconnect, self.transient)
        self.servers.append(s)
        return s

    def pump(self, seconds):
        time.sleep(0.005)
        if self.servers and not self.servers[-1].terminated:
            self.servers[-1].tick()

    @property
    def server(self):
        return self.servers[-1]

    def connector(self, **settings):
        return TosRtdConnector(settings, client=self.client)


class TosCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(tos_rtd, "now_et", lambda: TODAY))
        self.rigs = []

    def rig(self, **kw):
        r = Rig(**kw)
        self.rigs.append(r)
        self.addCleanup(r.client._close)
        return r


class TosRtdContract(ConnectorContract, TosCase):
    def connector(self):
        return self.rig().connector()

    def failing_connector(self):
        return self.rig(fail=True).connector()


class TosRtdQuirks(TosCase):
    def test_quote_reports_close_as_prevclose(self):
        self.assertEqual(self.rig().connector().quote("SPX"),
                         {"last": 5003.2, "close": None, "prevclose": 4990.0})

    def test_unknown_symbol_fails_cleanly(self):
        with self.assertRaises(ConnectorError):
            self.rig().connector().quote("ZZZZQX")

    def test_roots_and_expirations(self):
        c = self.rig().connector()
        self.assertEqual(c.option_roots("SPX"), ["SPXW", "SPX"])
        self.assertEqual(c.expirations("SPX"), [DAILY, DAILY2, MONTHLY])
        self.assertEqual(c.root_expirations("SPX"), {"SPXW": [DAILY, DAILY2], "SPX": [MONTHLY]})

    def test_chain_strikes_listed_within_range(self):
        chain = self.rig().connector().chain("SPX", DAILY)
        self.assertEqual(sorted({o["strike"] for o in chain}), [4950.0, 5000.0, 5005.0, 5050.0])
        self.assertEqual(len(chain), 8)
        self.assertEqual({o["root"] for o in chain}, {"SPXW"})

    def test_monthly_is_root_spx(self):
        chain = self.rig().connector().chain("SPX", MONTHLY)
        self.assertEqual({(o["root"], o["strike"]) for o in chain}, {("SPX", 5000.0), ("SPX", 5050.0)})

    def test_chain_numbers(self):
        chain = {o["symbol"]: o for o in self.rig().connector().chain("SPX", DAILY)}
        o = chain[occ("SPXW", DAILY, "C", 5000.0)]
        self.assertEqual((o["bid"], o["ask"], o["last"], o["volume"], o["open_interest"]),
                         (1.1, 1.3, 1.2, 40, 900))
        self.assertEqual((o["vendor_iv"], o["vendor_gamma"]), (None, None))   # not asked for
        untraded = chain[occ("SPXW", DAILY, "P", 5050.0)]
        self.assertEqual((untraded["volume"], untraded["last"]), (0, None))

    def test_asks_five_fields_and_never_the_greeks(self):
        r = self.rig()
        r.connector().chain("SPX", DAILY)
        fields = {f for f, s in r.server.topics.values() if s.startswith(".")}
        self.assertEqual(fields, {"BID", "ASK", "LAST", "VOLUME", "OPEN_INT"})

    def test_probes_are_let_go(self):
        r = self.rig()
        c = r.connector()
        c.chain("SPX", DAILY)
        time.sleep(0.1)
        fields = {f for f, _ in r.server.topics.values()}
        self.assertNotIn("STRIKE", fields)   # expirations and strikes asked, then dropped
        self.assertEqual(len([1 for f, _ in r.server.topics.values() if f == "BID"]), 8)

    def test_second_read_is_served_live(self):
        r = self.rig(quiet_s=0.5)
        c = r.connector()
        c.chain("SPX", DAILY)
        connects = r.server.connects
        t = time.monotonic()
        c.chain("SPX", DAILY)
        self.assertLess(time.monotonic() - t, 0.4)
        self.assertEqual(r.server.connects, connects)

    def test_transient_na_is_waited_out(self):
        chain = self.rig(transient=True).connector().chain("SPX", DAILY)
        self.assertEqual(len(chain), 8)
        self.assertTrue(all(o["bid"] == 1.1 for o in chain))

    def test_idle_topics_are_dropped(self):
        r = self.rig(idle_s=0.1)
        r.connector().chain("SPX", DAILY)
        time.sleep(0.4)
        self.assertEqual(r.server.topics, {})

    def test_a_group_still_waited_on_is_never_idle(self):
        # TOS slower to answer than the idle limit: the topics being waited
        # for stay subscribed until they answer (they used to be dropped,
        # and the wait ended in "didn't answer" on a busy machine).
        r = self.rig(idle_s=0.01)
        real_tick = FakeTos.tick
        slow = {"n": 0}

        def late_tick(server):
            slow["n"] += 1
            if slow["n"] > 20:       # nothing answered for the first ~0.1 s
                real_tick(server)
        with mock.patch.object(FakeTos, "tick", late_tick):
            self.assertEqual(r.connector().quote("SPX")["last"], 5003.2)

    def test_reconnects_after_tos_restarts(self):
        r = self.rig(retry_s=0.05)
        c = r.connector()
        c.quote("SPX")
        r.server.on_disconnect()
        deadline = time.monotonic() + 2
        while len(r.servers) < 2 and time.monotonic() < deadline:
            try:
                c.quote("SPX")
            except ConnectorError:
                time.sleep(0.05)
        self.assertEqual(len(r.servers), 2)
        self.assertTrue(r.servers[0].terminated)
        self.assertEqual(c.quote("SPX")["last"], 5003.2)

    def test_a_lost_update_notify_is_polled_for(self):
        r = self.rig(poll_s=0.05)
        c = r.connector()
        c.quote("SPX")
        r.server.silent = True
        self.assertEqual(c.quote("SPY")["last"], value_of("LAST", "SPY"))
        self.assertEqual(len(r.servers), 1)

    def test_reconnects_when_tos_goes_quiet(self):
        r = self.rig(retry_s=0.05, stall_s=0.3)
        c = r.connector()
        c.quote("SPX")
        r.server.stuck = True
        deadline = time.monotonic() + 3
        while len(r.servers) < 2 and time.monotonic() < deadline:
            try:
                c.quote("SPY")
            except ConnectorError:
                time.sleep(0.05)
        self.assertEqual(len(r.servers), 2)
        self.assertTrue(r.servers[0].terminated)
        self.assertEqual(c.quote("SPY")["last"], value_of("LAST", "SPY"))

    def test_quiet_topics_that_answered_are_not_a_stall(self):
        r = self.rig(stall_s=0.1)
        c = r.connector()
        c.quote("SPX")
        r.server.stuck = True    # nothing new arrives, but nothing is waiting either
        time.sleep(0.4)
        self.assertEqual(len(r.servers), 1)

    def test_not_installed_says_so(self):
        r = self.rig(fail=True)
        with self.assertRaisesRegex(ConnectorError, "Invalid class string"):
            r.connector().quote("SPY")

    def test_no_comtypes_says_so(self):
        def no_com():
            raise ImportError("No module named 'comtypes'")
        client = _RtdClient(open_server=None, pump=lambda s: None, start=no_com, max_s=1.0)
        with self.assertRaisesRegex(ConnectorError, "Windows and comtypes"):
            TosRtdConnector({}, client=client).quote("SPY")

    def test_check(self):
        self.assertEqual(self.rig().connector().check(), "SPY last 500.1, from thinkorswim")

    def test_strike_count_setting(self):
        for bad in ("abc", "5", "501", "12.5"):
            with self.assertRaises(ValueError):
                TosRtdConnector({"strikes": bad})
        chain = self.rig().connector(strikes="10").chain("SPX", DAILY2)
        # The ten listed strikes nearest 5003.2, calls and puts.
        self.assertEqual(sorted({o["strike"] for o in chain}), [float(k) for k in range(4980, 5030, 5)])
        self.assertEqual(len(chain), 20)
        self.assertEqual(len(self.rig().connector().chain("SPX", DAILY2)), 82)   # 100: all 41


class Futures(TosCase):
    def test_terms(self):
        c = self.rig().connector()
        self.assertEqual(c.option_terms("/ES"), {"multiplier": 50.0, "futures": True})
        self.assertEqual(c.option_terms("SPX"), {"multiplier": 100.0, "futures": False})

    def test_quotes_add_the_exchange(self):
        c = self.rig().connector()
        self.assertEqual(c.quote("/ES"), {"last": 5010.0, "close": None, "prevclose": 5000.0})
        self.assertEqual(c.quote("/ZB")["last"], 103 + 13 / 32)   # in 32nds

    def test_expirations_from_the_series_descriptions(self):
        c = self.rig().connector()
        self.assertEqual(c.expirations("/ES"), ["2030-01-02", "2030-01-04", "2030-01-31", "2030-03-15"])
        self.assertEqual(c.option_roots("/ES"), ["ESW", "ES"])
        self.assertEqual(c.root_expirations("/ES"),
                         {"ESW": ["2030-01-02", "2030-01-04", "2030-01-31", "2030-03-15"],
                          "ES": ["2030-03-15"]})

    def test_quarterly_day_has_both_roots(self):
        chain = self.rig().connector().chain("/ES", "2030-03-15")
        self.assertEqual({(o["root"], o["strike"]) for o in chain},
                         {(r, k) for r in ("ESW", "ES") for k in ES_STRIKES})
        o = next(o for o in chain if o["root"] == "ES" and o["strike"] == 5000.0 and o["right"] == "put")
        self.assertEqual(o["symbol"], "ES300315P05000000")
        self.assertEqual((o["bid"], o["ask"], o["open_interest"]), (20.0, 20.5, 300))
        self.assertIsNone(o["vendor_iv"])

    def test_asks_tos_in_its_own_symbols(self):
        r = self.rig()
        r.connector().chain("/ES", "2030-01-02")
        self.assertIn(("BID", "./E1CF30C5000:XCME"), r.server.topics.values())

    def test_futures_without_known_options(self):
        c = self.rig().connector()
        self.assertEqual(c.expirations("/ZB"), [])
        with self.assertRaises(ConnectorError):
            c.option_roots("/ZB")


class FuturesSeries(unittest.TestCase):
    """Each future's series codes, against what TOS answered on 2026-10-11."""

    def codes(self, symbol, day):
        return tos_rtd.FUTURES_OPTIONS[symbol].series(date.fromisoformat(day))

    def test_measured_codes(self):
        cases = {
            ("/ES", "2026-10-12"): [("ESW", "E2AV26")],
            ("/ES", "2026-10-15"): [("ESW", "E3DV26"), ("ESW", "EW3V26")],
            ("/ES", "2027-06-17"): [("ESW", "E3DM27"), ("ESW", "EW3M27"), ("ES", "ESM27")],
            ("/ES", "2026-10-16"): [("ESW", "EW3V26")],
            ("/ES", "2026-10-30"): [("ESW", "EWV26"), ("ESW", "EW5V26")],
            ("/ES", "2026-12-18"): [("ESW", "EW3Z26"), ("ES", "ESZ26")],
            ("/NQ", "2026-10-15"): [("NQW", "Q3DV26"), ("NQW", "QN3V26")],
            ("/NQ", "2026-10-16"): [("NQW", "QN3V26")],
            ("/NQ", "2026-10-30"): [("NQW", "QNEV26"), ("NQW", "QN5V26")],
            ("/NQ", "2026-12-18"): [("NQW", "QN3Z26"), ("NQ", "NQZ26")],
            ("/RTY", "2026-10-20"): [("RTYW", "R3UV26")],
            ("/RTY", "2026-10-16"): [("RTYW", "R3EV26")],
            ("/RTY", "2026-10-30"): [("RTYW", "RTMV26"), ("RTYW", "R5EV26")],
            ("/RTY", "2026-12-18"): [("RTYW", "R3EZ26"), ("RTY", "RTOZ26")],
            ("/MES", "2026-10-12"): [("MESW", "MS2AV26")],
            ("/MES", "2026-10-16"): [("MESW", "EX3V26"), ("MESW", "MS3EV26")],
            ("/MNQ", "2026-10-14"): [("MNQW", "MN2CV26")],
            ("/MNQ", "2026-12-18"): [("MNQW", "MN3EZ26"), ("MNQ", "MNQZ26")],
        }
        for (symbol, day), want in cases.items():
            self.assertEqual(self.codes(symbol, day), want, (symbol, day))
        self.assertEqual(self.codes("/ES", "2026-10-17"), [])   # a Saturday

    def test_terms(self):
        self.assertEqual({s: f.multiplier for s, f in tos_rtd.FUTURES_OPTIONS.items()},
                         {"/ES": 50.0, "/NQ": 20.0, "/RTY": 50.0, "/MES": 5.0, "/MNQ": 2.0})


class Symbols(unittest.TestCase):
    def test_tos_symbols(self):
        self.assertEqual(tos_option("SPXW", "2026-10-12", "C", 7810.0), ".SPXW261012C7810")
        self.assertEqual(tos_option("SPY", "2026-10-12", "P", 670.5), ".SPY261012P670.5")
        self.assertEqual(occ("SPY", "2026-10-12", "P", 670.5), "SPY261012P00670500")

    def test_candidate_expirations(self):
        dates = candidate_expirations(date(2026, 10, 11))   # a Sunday
        self.assertEqual(dates[0], "2026-10-12")
        self.assertIn("2026-10-16", dates)                   # third Friday
        self.assertIn("2026-10-15", dates)                   # and the Thursday before
        self.assertIn("2029-09-21", dates)                   # three years out
        self.assertNotIn("2026-10-17", dates)                # a Saturday
        self.assertTrue(all(date.fromisoformat(d).weekday() < 5 for d in dates))

    def test_strike_grid(self):
        self.assertEqual(strike_grid(100.0, 1), [99.0, 99.5, 100.0, 100.5, 101.0])
        grid = strike_grid(5003.2, 10)
        self.assertEqual((grid[0], grid[-1], grid[1] - grid[0]), (4500.0, 5505.0, 5.0))


if __name__ == "__main__":
    unittest.main()
