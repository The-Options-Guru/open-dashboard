"""The IBKR connector against a fake of IB Gateway: the shared contract plus
IBKR's own ways (connectors/ibkr.py's header lists them).

Two fakes. FakeGateway stands in for the connection to IB Gateway (the
_Gateway class), answering in ib_async's own objects: ContractDetails,
OptionChain, BarData, and ticker_values() rows. FakeIB stands in for
ib_async's IB, so the real _Gateway's batching, settling, refusals and
connecting are tested too. Every number here is made up. Real values in the
repo would be redistribution (ROADMAP.md, boundary 1).
"""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from eventkit import Event
from ib_async import Contract, ContractDetails, Ticker
from ib_async.objects import BarData, OptionChain

from connectors import ibkr
from connectors.base import ConnectorError
from connectors.ibkr import IbkrConnector, _Gateway, _Loop, explain
from core.sessions import ET
from tests.contract import ConnectorContract

TODAY = datetime(2030, 1, 1, 10, 0, tzinfo=ET)       # a Tuesday
DAILY, DAILY2, MONTHLY = "20300102", "20300103", "20300118"
SPXW_STRIKES = [float(k) for k in range(4800, 5205, 5)]   # 81 strikes
LISTED = {("SPXW", DAILY): SPXW_STRIKES, ("SPXW", DAILY2): [4950.0, 5000.0, 5050.0],
          ("SPX", MONTHLY): [4900.0, 5000.0, 5100.0]}
UNDERLYINGS = {"SPX": ("IND", 1, 5003.0, 4990.0), "SPY": ("STK", 2, 500.1, 499.0)}

# /ES: two months, and the option classes listed on each.
ES_MONTHS = {"20300315": 10, "20300621": 11}
ES_CLASSES = {10: [("E1C", ["20300102"]), ("EW1", ["20300104"]), ("EW3", ["20300315"]),
                   ("ES", ["20300315"])],
              11: [("ES", ["20300621"])]}
ES_STRIKES = [4950.0, 5000.0, 5050.0]


def details(**kw):
    return ContractDetails(contract=Contract(**kw))


def option_row(contract) -> dict:
    """What IB Gateway would stream for an option: made-up prices, OI in the
    field of the contract's own right."""
    right = contract.right
    return {"bid": 1.1, "ask": 1.3, "last": 1.2 if contract.strike != 5050.0 else None,
            "close": None, "volume": 40.0, "call_oi": 900.0 if right == "C" else None,
            "put_oi": 700.0 if right == "P" else None, "oi": 900.0 if right == "C" else 700.0,
            "gamma": 0.004, "iv": 0.18, "type": 1}


class FakeGateway:
    """_Gateway's methods, answered from the tables above."""

    def __init__(self, fail=False, refuse=()):
        self.fail, self.refuse = fail, set(refuse)
        self.batches: list[int] = []
        self.calls: list[tuple] = []
        self.history_calls: list[tuple] = []

    def _check(self):
        if self.fail:
            raise ConnectorError("can't reach IB Gateway (or TWS) on port 4001")

    def details(self, c):
        self._check()
        self.calls.append(("details", c.secType, c.symbol, c.lastTradeDateOrContractMonth, c.tradingClass))
        if c.secType in ("IND", "STK"):
            hit = UNDERLYINGS.get(c.symbol)
            if not hit or hit[0] != c.secType:
                return []
            return [details(secType=hit[0], symbol=c.symbol, conId=hit[1], exchange=c.exchange)]
        if c.secType == "FUT" and c.symbol == "ES":
            return [details(secType="FUT", symbol="ES", conId=con, exchange="CME", currency="USD",
                            lastTradeDateOrContractMonth=ymd, multiplier="50")
                    for ymd, con in ES_MONTHS.items()]
        if c.secType == "OPT":
            strikes = LISTED.get((c.tradingClass, c.lastTradeDateOrContractMonth), [])
            return [details(secType="OPT", symbol=c.symbol, tradingClass=c.tradingClass,
                            lastTradeDateOrContractMonth=c.lastTradeDateOrContractMonth,
                            strike=k, right=r, exchange="SMART", multiplier="100",
                            conId=hash((c.tradingClass, c.lastTradeDateOrContractMonth, k, r)) & 0xffffff)
                    for k in strikes for r in "CP"]
        if c.secType == "FOP" and c.symbol == "ES":
            out = []
            for classes in ES_CLASSES.values():
                for cls, exps in classes:
                    if c.lastTradeDateOrContractMonth in exps:
                        out += [details(secType="FOP", symbol="ES", tradingClass=cls, strike=k, right=r,
                                        lastTradeDateOrContractMonth=c.lastTradeDateOrContractMonth,
                                        exchange="CME", multiplier="50")
                                for k in ES_STRIKES for r in "CP"]
            return out
        return []

    def option_params(self, symbol, fut_exchange, sec_type, con_id):
        self._check()
        self.calls.append(("params", symbol, sec_type, con_id))
        if symbol == "SPX":
            return [OptionChain("SMART", 1, "SPXW", "100", [DAILY, DAILY2], SPXW_STRIKES),
                    OptionChain("SMART", 1, "SPX", "100", [MONTHLY], [float(k) for k in range(4900, 5105, 5)]),
                    OptionChain("CBOE", 1, "SPXW", "100", [DAILY, DAILY2], SPXW_STRIKES),
                    # A one-off class, as IBKR lists 2SPY or B1SPY (2026-11-24).
                    OptionChain("SMART", 1, "2SPX", "100", [DAILY2, "20300201"], [5000.0, 5005.0])]
        if symbol == "ES" and sec_type == "FUT":
            return [OptionChain("CME", con_id, cls, "50", exps, ES_STRIKES)
                    for cls, exps in ES_CLASSES.get(con_id, [])]
        return []

    def snapshot(self, contracts, generic="", need=("bid", "ask")):
        self._check()
        self.batches.append(len(contracts))
        out = []
        for c in contracts:
            if c.secType in ("OPT", "FOP"):
                out.append(None if (c.tradingClass, c.strike, c.right) in self.refuse else option_row(c))
            else:
                hit = next((u for s, u in UNDERLYINGS.items() if u[1] == c.conId), None)
                if c.secType == "FUT":
                    hit = ("FUT", c.conId, 5010.0, 5000.0)
                out.append({"bid": None, "ask": None, "last": hit[2], "close": hit[3], "volume": None,
                            "call_oi": None, "put_oi": None, "oi": None, "gamma": None, "iv": None,
                            "type": 3} if hit else None)
        if contracts and all(r is None for r in out):
            raise ConnectorError(explain(354, "Requested market data is not subscribed"))
        return out

    def history(self, contract, end, duration, bar_size, what, rth=True):
        """5-minute (or 1-minute) bars around the clock on weekdays, newest
        `duration` days before `end`; daily bars as dates."""
        self._check()
        self.history_calls.append((end, duration, bar_size))
        self.rth = rth
        days = int(duration.split()[0]) * (365 if duration.endswith("Y") else 1)
        stop = end or TODAY.astimezone(timezone.utc).replace(hour=21, minute=0)
        if bar_size == "1 day":
            first = (stop - timedelta(days=days)).date()
            return [BarData(date=first + timedelta(days=i), open=10, high=11, low=9, close=10.5, volume=-1)
                    for i in range(days + 1) if (first + timedelta(days=i)).weekday() < 5]
        step = timedelta(minutes=1 if bar_size == "1 min" else 5)
        t, out = stop - timedelta(days=days), []
        while t < stop:
            if t.weekday() < 5:
                out.append(BarData(date=t, open=10, high=11, low=9, close=10.5, volume=100))
            t += step
        return out


class IbkrCase(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(ibkr, "now_et", return_value=TODAY)
        p.start()
        self.addCleanup(p.stop)

    def connector(self, gateway=None, stream_gateway=None, **settings):
        self.gateway = gateway or FakeGateway()
        c = IbkrConnector(settings, gateway=self.gateway, stream_gateway=stream_gateway)
        # Not the real heartbeat: a recorder streaming on this computer
        # shrank the batches these tests expect (2026-11-24).
        c._heartbeat = Path(tempfile.gettempdir()) / "od-test-no-ibkr-heartbeat"
        return c


class IbkrQuirks(IbkrCase):
    def test_quote_reports_close_as_prevclose(self):
        self.assertEqual(self.connector().quote("SPX"),
                         {"last": 5003.0, "close": None, "prevclose": 4990.0})

    def test_check_says_how_late_the_data_is(self):
        self.assertEqual(self.connector().check(), "SPY 500.1, from IBKR (delayed)")

    def test_unknown_symbol_fails_cleanly(self):
        with self.assertRaisesRegex(ConnectorError, "no ZZZZ"):
            self.connector().quote("ZZZZ")

    def test_index_and_stock_contracts(self):
        c = self.connector()
        c.quote("SPX")
        c.quote("SPY")
        kinds = {(k[1], k[2]) for k in self.gateway.calls if k[0] == "details"}
        self.assertEqual(kinds, {("IND", "SPX"), ("STK", "SPY")})

    def test_roots_from_smart_only(self):
        c = self.connector()
        self.assertEqual(c.option_roots("SPX"), ["SPXW", "SPX"])
        self.assertEqual(c.root_expirations("SPX"),
                         {"SPXW": ["2030-01-02", "2030-01-03"], "SPX": ["2030-01-18"]})

    def test_chain_keeps_the_strikes_nearest_the_price(self):
        chain = self.connector(strikes="10").chain("SPX", "2030-01-02")
        strikes = sorted({o["strike"] for o in chain})
        self.assertEqual(len(strikes), 10)
        self.assertEqual((strikes[0], strikes[-1]), (4980.0, 5025.0))   # around 5003
        self.assertEqual(len(chain), 20)

    def test_chain_is_read_in_batches_of_lines(self):
        c = self.connector(strikes="81", lines="50")
        self.assertEqual(len(c.chain("SPX", "2030-01-02")), 162)
        self.assertEqual(self.gateway.batches[1:], [50, 50, 50, 12])   # the first is the quote

    def test_chain_numbers(self):
        chain = self.connector().chain("SPX", "2030-01-03")
        call = next(o for o in chain if o["strike"] == 5000.0 and o["right"] == "call")
        put = next(o for o in chain if o["strike"] == 5000.0 and o["right"] == "put")
        self.assertEqual(call["symbol"], "SPXW300103C05000000")
        self.assertEqual((call["bid"], call["ask"], call["last"], call["volume"]), (1.1, 1.3, 1.2, 40))
        self.assertEqual((call["open_interest"], put["open_interest"]), (900, 700))
        self.assertEqual((call["vendor_gamma"], call["vendor_iv"]), (0.004, 0.18))
        untraded = next(o for o in chain if o["strike"] == 5050.0)
        self.assertIsNone(untraded["last"])

    def test_refused_contract_is_zero_not_missing(self):
        gw = FakeGateway(refuse={("SPXW", 5000.0, "C")})
        chain = self.connector(gw).chain("SPX", "2030-01-03")
        call = next(o for o in chain if o["strike"] == 5000.0 and o["right"] == "call")
        self.assertEqual((call["bid"], call["open_interest"], call["vendor_gamma"]), (0.0, 0, None))

    def test_no_subscription_says_so(self):
        gw = FakeGateway(refuse={("SPXW", k, r) for k in (4950.0, 5000.0, 5050.0) for r in "CP"})
        with self.assertRaisesRegex(ConnectorError, "no market data subscription"):
            self.connector(gw).chain("SPX", "2030-01-03")

    def test_chain_is_cached_briefly(self):
        c = self.connector()
        c.chain("SPX", "2030-01-03")
        n = len(self.gateway.batches)
        c.chain("SPX", "2030-01-03")
        self.assertEqual(len(self.gateway.batches), n)

    def test_settings_are_checked(self):
        for settings, message in (({"port": "gateway"}, "port must be a whole number"),
                                  ({"strikes": "5"}, "between 10 and 500"),
                                  ({"lines": "0"}, "between 10 and 1000")):
            with self.assertRaisesRegex(ValueError, message):
                IbkrConnector(settings, gateway=FakeGateway())

    def test_intraday_bars_in_chunks_and_eastern_time(self):
        bars = self.connector().bars("SPY", 10, "1min")
        self.assertEqual([d for _, d, _ in self.gateway.history_calls], ["7 D", "3 D"])
        self.assertEqual(bars[0]["t"][11:], "09:30:00")
        self.assertEqual(bars[-1]["t"][11:], "15:59:00")
        self.assertEqual(len({b["t"] for b in bars}), len(bars))

    def test_extended_hours_bars(self):
        bars = self.connector().bars("SPY", 3, "5min", extended=True)
        self.assertFalse(self.gateway.rth)
        times = {b["t"][11:16] for b in bars}
        self.assertTrue({"04:00", "19:55"} <= times, sorted(times)[:3])
        self.connector().bars("SPY", 3, "5min")
        self.assertTrue(self.gateway.rth)

    def test_daily_bars(self):
        bars = self.connector().bars("SPX", 30, "daily")
        self.assertEqual(self.gateway.history_calls, [("", "30 D", "1 day")])
        self.assertTrue(all(b["t"].endswith("T00:00:00") for b in bars))
        self.assertEqual(bars[0]["v"], 0)   # an index's -1 volume

    def test_long_daily_lookback_is_years(self):
        self.connector().bars("SPY", 730, "daily")
        self.assertEqual(self.gateway.history_calls[0][1], "2 Y")


class Futures(IbkrCase):
    def test_front_month_quote(self):
        self.assertEqual(self.connector().quote("/ES")["last"], 5010.0)

    def test_roots_and_expirations(self):
        c = self.connector()
        self.assertEqual(c.option_roots("/ES"), ["ESW", "ES"])
        self.assertEqual(c.root_expirations("/ES"),
                         {"ESW": ["2030-01-02", "2030-01-04", "2030-03-15"],
                          "ES": ["2030-03-15", "2030-06-21"]})
        self.assertEqual(c.option_terms("/ES"), {"multiplier": 50.0, "futures": True})

    def test_quarterly_is_root_es_and_the_weekly_esw(self):
        chain = self.connector().chain("/ES", "2030-03-15")
        self.assertEqual({o["root"] for o in chain}, {"ES", "ESW"})
        self.assertIn("ES300315C05000000", {o["symbol"] for o in chain})
        self.assertIn("ESW300315P04950000", {o["symbol"] for o in chain})

    def test_two_pm_classes_on_a_date_keep_the_first_listed(self):
        spec = ibkr.FUTURES_OPTIONS["/MES"]
        # A Friday: /MES lists EX{n} before MS{n}E (connectors/futures_options.py).
        self.assertLess(ibkr._class_rank(spec, "2030-01-04", "EX1"),
                        ibkr._class_rank(spec, "2030-01-04", "MS1E"))

    def test_options_on_unknown_futures_fail_cleanly(self):
        with self.assertRaises(ConnectorError):
            self.connector().expirations("/CL")


# -- the real _Gateway, against a fake ib_async IB ---------------------------------------

class FakeIB:
    """ib_async.IB's few methods _Gateway uses. Market data arrives a little
    after each reqMktData; `refuse` gets an error instead, `slow` never
    gets open interest."""

    def __init__(self, refuse=(), slow=(), connect_error=None, codes=()):
        self.errorEvent = Event("errorEvent")
        self.refuse, self.slow = set(refuse), set(slow)
        self.connect_error, self.codes = connect_error, codes
        self.connected = False
        self.subscribed, self.cancelled, self.data_types = [], [], []
        self.RaiseRequestErrors = False

    async def connectAsync(self, host, port, clientId, timeout, readonly, fetchFields):
        assert readonly
        for code in self.codes:
            self.errorEvent.emit(-1, code, "made-up message", None)
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False

    def reqMarketDataType(self, kind):
        self.data_types.append(kind)

    def reqMktData(self, contract, generic=""):
        t = Ticker(contract=contract)
        self.subscribed.append((contract, generic))
        loop = asyncio.get_running_loop()
        if contract.conId in self.refuse:
            loop.call_later(0.02, self.errorEvent.emit, 7, 354, "Requested market data is not subscribed",
                            contract)
            return t

        def fill():
            t.bid, t.ask = 1.0, 1.2
            if contract.conId not in self.slow:
                t.callOpenInterest = 500.0
        loop.call_later(0.03, fill)
        return t

    def cancelMktData(self, contract):
        self.cancelled.append(contract)


class RealGateway(unittest.TestCase):
    def setUp(self):
        self.loop = _Loop()

    def gateway(self, ib, **kw):
        kw.setdefault("quiet_s", 0.3)
        kw.setdefault("max_s", 2.0)
        return _Gateway("127.0.0.1", 4002, 47, make_ib=lambda: ib, loop=self.loop, **kw)

    @staticmethod
    def options(*con_ids):
        return [Contract(secType="OPT", conId=i, symbol="SPX", right="C", strike=5000.0) for i in con_ids]

    def test_connects_read_only_and_asks_for_delayed_where_not_subscribed(self):
        ib = FakeIB()
        self.gateway(ib).snapshot(self.options(1), "101", need=("bid", "ask", "oi"))
        self.assertEqual(ib.data_types, [4])

    def test_snapshot_settles_and_cancels_everything(self):
        ib = FakeIB()
        rows = self.gateway(ib).snapshot(self.options(1, 2, 3), "101", need=("bid", "ask", "oi"))
        self.assertEqual([(r["bid"], r["ask"], r["call_oi"]) for r in rows], [(1.0, 1.2, 500.0)] * 3)
        self.assertEqual({g for _, g in ib.subscribed}, {"101"})
        self.assertEqual(len(ib.cancelled), 3)

    def test_missing_open_interest_is_waited_out_then_given_up(self):
        ib = FakeIB(slow={2})
        rows = self.gateway(ib).snapshot(self.options(1, 2), "101", need=("bid", "ask", "oi"))
        self.assertIsNone(rows[1]["oi"])
        self.assertEqual(rows[1]["bid"], 1.0)

    def test_one_refused_is_none(self):
        ib = FakeIB(refuse={2})
        rows = self.gateway(ib).snapshot(self.options(1, 2), "101", need=("bid", "ask", "oi"))
        self.assertIsNotNone(rows[0])
        self.assertIsNone(rows[1])

    def test_all_refused_says_why(self):
        ib = FakeIB(refuse={1, 2})
        with self.assertRaisesRegex(ConnectorError, "no market data subscription"):
            self.gateway(ib).snapshot(self.options(1, 2), "101", need=("bid", "ask", "oi"))
        self.assertEqual(len(ib.cancelled), 2)

    def test_not_running_says_which_port(self):
        gw = self.gateway(FakeIB(connect_error=ConnectionRefusedError(10061, "refused")))
        with self.assertRaisesRegex(ConnectorError, "port 4002: is it running"):
            gw.snapshot(self.options(1))

    def test_failed_connect_waits_before_trying_again(self):
        made = []

        def make():
            made.append(1)
            return FakeIB(connect_error=ConnectionRefusedError(10061, "refused"))
        gw = _Gateway("127.0.0.1", 4002, 47, make_ib=make, loop=self.loop, retry_s=60)
        for _ in range(3):
            with self.assertRaises(ConnectorError):
                gw.snapshot(self.options(1))
        self.assertEqual(len(made), 1)

    def test_client_id_in_use_says_so(self):
        gw = self.gateway(FakeIB(connect_error=TimeoutError(), codes=(326,)))
        with self.assertRaisesRegex(ConnectorError, "client ID"):
            gw.snapshot(self.options(1))

    def test_reconnects_after_a_drop(self):
        ibs = [FakeIB(), FakeIB()]
        gw = _Gateway("127.0.0.1", 4002, 47, make_ib=lambda: ibs.pop(0), loop=self.loop,
                      quiet_s=0.3, max_s=2.0)
        first = ibs[0]
        gw.snapshot(self.options(1))
        first.disconnect()   # IB Gateway's daily restart
        gw.snapshot(self.options(1))
        self.assertEqual(ibs, [])


# -- time & sales, against a fake ib_async IB that plays RTVolume ----------------------

PRINT_MS = 1_893_500_000_000
STREAM_OPTIONS = ["SPXW300102C05000000", "SPXW300102P05000000"]


class FakeWrapper:
    def __init__(self):
        self.reqId2Ticker = {}
        self.strings = []

    def tickString(self, req_id, tick_type, value):
        self.strings.append((req_id, tick_type, value))
        t = self.reqId2Ticker.get(req_id)
        if t is not None and tick_type == 48 and value.split(";")[0]:
            t.last = float(value.split(";")[0])


class FakeStreamIB:
    """ib_async.IB as the stream uses it. After each reqMktData it plays, on
    the ibkr loop: an option's quote, a print, the same print again, a
    placeholder; SPY's print; SPX's index price. `lose_after` seconds after
    the first subscribe, the connection drops."""

    def __init__(self, lose_after=0.3, refuse=()):
        self.errorEvent = Event("errorEvent")
        self.pendingTickersEvent = Event("pendingTickersEvent")
        self.disconnectedEvent = Event("disconnectedEvent")
        self.wrapper = FakeWrapper()
        self.lose_after, self.refuse = lose_after, set(refuse)
        self.connected = False
        self.subscribed, self.cancelled, self.client_ids = [], [], []
        self.tickers, self.tbt, self.tbt_cancelled, self.tbt_kinds = {}, [], [], []
        self._req = 0
        self._losing = False

    async def connectAsync(self, host, port, clientId, timeout, readonly, fetchFields):
        assert readonly
        self.client_ids.append(clientId)
        self.connected = True

    def isConnected(self):
        return self.connected

    def disconnect(self):
        if self.connected:
            self.connected = False
            self.disconnectedEvent.emit()

    def reqMarketDataType(self, kind):
        pass

    def reqTickByTickData(self, contract, kind, n, ignore_size):
        """Every print, on the ticker reqMktData made for the contract (as
        ib_async keeps one ticker per contract). `refuse_tbt`: IBKR's 10190."""
        self._req += 1
        t = self.tickers[id(contract)]
        self.tbt.append(contract.symbol)
        self.tbt_kinds.append((contract.symbol, kind))
        loop = asyncio.get_running_loop()
        if getattr(self, "refuse_tbt", False) or (kind == "BidAsk" and getattr(self, "refuse_bidask", False)):
            loop.call_later(0.01, self.errorEvent.emit, self._req, 10190,
                            "Max number of tick-by-tick requests has been reached.", contract)
            return t
        if kind == "BidAsk":
            # A quote that arrives before the print AllLast plays at 0.02.
            def quote():
                q = type("TickByTickBidAsk", (), {})()
                q.bidPrice, q.askPrice = 500.45, 500.5
                t.tickByTicks = [q]
                self.pendingTickersEvent.emit([t])
            loop.call_later(0.01, quote)
            return t

        def play():
            tk = type("TickByTickAllLast", (), {})()
            tk.price, tk.size, tk.exchange = 500.5, 200, "ARCA"
            tk.time = datetime.fromtimestamp(PRINT_MS / 1000, timezone.utc)
            t.bid, t.ask = 500.4, 500.5
            t.tickByTicks = [tk]
            self.pendingTickersEvent.emit([t])
        loop.call_later(0.02, play)
        return t

    def cancelTickByTickData(self, contract, kind):
        self.tbt_cancelled.append((contract.symbol, kind))

    def reqMktData(self, contract, generic=""):
        self._req += 1
        req, t = self._req, Ticker(contract=contract)
        self.wrapper.reqId2Ticker[req] = t
        self.tickers[id(contract)] = t
        self.subscribed.append((contract, generic))
        loop = asyncio.get_running_loop()
        if contract.conId in self.refuse:
            loop.call_later(0.01, self.errorEvent.emit, req, 354, "not subscribed", contract)
        elif contract.secType == "OPT":
            def play():
                t.bid, t.ask = 1.1, 1.3
                for v in (f"1.25;3;{PRINT_MS};10;1.2;true", f"1.25;3;{PRINT_MS};10;1.2;true",
                          f";0;{PRINT_MS};10;1.2;true"):
                    self.wrapper.tickString(req, 48, v)
                self.pendingTickersEvent.emit([t])
            loop.call_later(0.02, play)
        elif contract.secType == "STK":
            loop.call_later(0.02, self.wrapper.tickString, req, 48, f"500.5;100;{PRINT_MS};9;500.4;false")
        else:
            def index():
                t.last = 5003.0
                self.pendingTickersEvent.emit([t])
            loop.call_later(0.02, index)
        if self.lose_after is not None and not self._losing:
            self._losing = True
            loop.call_later(self.lose_after, self.disconnect)
        return t

    def cancelMktData(self, contract):
        self.cancelled.append(contract)


class StreamCase(IbkrCase):
    def setUp(self):
        super().setUp()
        for name, value in (("STREAM_START_WAIT_S", 0), ("HEARTBEAT_S", 0.05)):
            p = mock.patch.object(ibkr, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.loop = _Loop()

    def streaming(self, ib=None, **settings):
        self.ib = ib or FakeStreamIB()
        c = IbkrCase.connector(self, stream_gateway=lambda: _Gateway(
            "127.0.0.1", 4001, c._stream_client_id, make_ib=lambda: self.ib, loop=self.loop),
            **settings)
        c._heartbeat = Path(self.dir.name) / "streaming"
        return c


class IbkrContract(ConnectorContract, StreamCase):
    STREAM_OPTIONS = STREAM_OPTIONS
    STREAM_UNDERLYINGS = ["SPX", "SPY"]

    def connector(self):
        return IbkrCase.connector(self)

    def failing_connector(self):
        return IbkrCase.connector(self, FakeGateway(fail=True))

    def streaming_connector(self):
        return self.streaming()


class TimeAndSales(StreamCase):
    def events(self, c, options=STREAM_OPTIONS, underlyings=("SPX", "SPY"), during=None):
        async def run():
            stream = await c.open_stream()
            out = []
            try:
                await stream.subscribe(list(options), list(underlyings))
                if during:
                    during()
                while True:
                    out.extend(await stream.recv())
            except ConnectorError as e:
                self.lost = str(e)
            finally:
                await stream.close()
            return out
        return asyncio.run(run())

    def test_each_print_once_with_its_quote_and_exchange_time(self):
        prints = [e for e in self.events(self.streaming()) if e["kind"] == "option"]
        self.assertEqual(sorted(e["symbol"] for e in prints), STREAM_OPTIONS)
        for e in prints:
            self.assertEqual((e["ts_ms"], e["price"], e["size"], e["bid"], e["ask"]),
                             (PRINT_MS, 1.25, 3, 1.1, 1.3))

    def test_underlyings_are_ticks_a_stocks_at_its_print(self):
        ticks = {e["symbol"]: e for e in self.events(self.streaming()) if e["kind"] == "tick"}
        self.assertEqual(ticks["SPY"]["ts_ms"], PRINT_MS)
        self.assertEqual(ticks["SPX"]["price"], 5003.0)

    def test_a_stocks_own_prints_tick_by_tick_with_its_quote(self):
        # Stock order flow from IBKR (2026-11-24): every share print, not the
        # index's (SPX has none), and RTVolume still the price.
        c = self.streaming()
        ev = self.events(c)
        shares = [e for e in ev if e["kind"] == "stock"]
        self.assertEqual(self.ib.tbt_kinds, [("SPY", "AllLast"), ("SPY", "BidAsk")])   # prints first
        self.assertEqual(len(shares), 1)
        # The tick-by-tick quote that arrived before it, not the line's 500.4 (2026-11-25).
        self.assertEqual(shares[0], {"kind": "stock", "symbol": "SPY", "ts_ms": PRINT_MS, "price": 500.5,
                                     "size": 200, "bid": 500.45, "ask": 500.5, "exch": "ARCA"})
        self.assertNotIn("option", {e["kind"] for e in ev if e.get("symbol") == "SPY"})
        self.assertIn(("SPY", "AllLast"), self.ib.tbt_cancelled)
        self.assertIn(("SPY", "BidAsk"), self.ib.tbt_cancelled)

    def test_a_prints_special_conditions_ride_on_its_event(self):
        from types import SimpleNamespace as NS
        t = type("TickByTickAllLast", (), {})
        def tick(cond):
            k = t()
            k.price, k.size, k.time, k.exchange, k.specialConditions = 500.5, 200.0, PRINT_MS, "FINRA", cond
            return k
        ticker = NS(bid=500.4, ask=500.5, tickByTicks=[tick("4 W"), tick("")])
        a, b = ibkr._future_events("SPY", ticker, with_tick=False)
        self.assertEqual(a["cond"], "4 W")
        self.assertNotIn("cond", b)

    def test_no_slot_for_the_quotes_falls_back_to_the_lines_quote(self):
        ib = FakeStreamIB()
        ib.refuse_bidask = True
        with self.assertLogs("open-dashboard", "WARNING"):
            ev = self.events(self.streaming(ib=ib))
        shares = [e for e in ev if e["kind"] == "stock"]
        self.assertEqual([(e["bid"], e["ask"]) for e in shares], [(500.4, 500.5)])

    def quoted(self, stocks, **settings):
        p = mock.patch.dict(UNDERLYINGS, {"QQQ": ("STK", 3, 610.0, 609.0),
                                          "IWM": ("STK", 4, 220.0, 219.0)})
        p.start()
        self.addCleanup(p.stop)
        c = self.streaming(**settings)
        self.ib.lose_after = 0.5
        self.events(c, underlyings=("SPX", *stocks))
        for s in stocks:
            self.assertIn((s, "AllLast"), self.ib.tbt_kinds)   # prints for every stock
        return [k[0] for k in self.ib.tbt_kinds if k[1] == "BidAsk"]

    def test_stocks_get_tick_by_tick_quotes_while_the_accounts_streams_allow(self):
        # IBKR: about 5 tick-by-tick streams per 100 lines (2026-11-30); prints
        # first, two kept for the futures recorder (a future's prints and
        # quote), the first stock always.
        self.assertEqual(self.quoted(("SPY",)), ["SPY"])                       # 1 + 1 + 2 = 4
        self.assertEqual(self.quoted(("SPY", "QQQ"), account_lines="120"), ["SPY", "QQQ"])  # 2 + 2 + 2 = 6

    def test_past_the_streams_only_the_first_stock_gets_quotes(self):
        self.assertEqual(self.quoted(("SPY", "QQQ")), ["SPY"])                 # 2 + 1 + 2 = 5
        self.assertEqual(self.quoted(("SPY", "QQQ", "IWM")), ["SPY"])

    def test_a_futures_prints_take_its_tick_by_tick_quote(self):
        # /ES's line quote gave a side against the price's move 38% of the
        # time; tick-by-tick, 13% (2026-12-06).
        c = self.streaming()
        self.ib.lose_after = 0.5
        self.events(c, options=(), underlyings=("/ES",))
        self.assertEqual(self.ib.tbt_kinds, [("ES", "AllLast"), ("ES", "BidAsk")])

    def test_more_lines_more_stocks_with_quotes(self):
        self.assertEqual(self.quoted(("SPY", "QQQ", "IWM"), account_lines="200"), ["SPY", "QQQ", "IWM"])

    def test_each_print_takes_the_quote_before_it_in_arrival_order(self):
        def tick(name, **kw):
            t = type(name, (), {})()
            t.__dict__.update(kw)
            return t
        at = datetime.fromtimestamp(PRINT_MS / 1000, timezone.utc)
        t = Ticker(contract=None)
        t.bid, t.ask = 1.0, 2.0                       # the line's stale quote
        t.tickByTicks = [tick("TickByTickBidAsk", bidPrice=500.40, askPrice=500.41),
                         tick("TickByTickAllLast", price=500.41, size=100, exchange="ARCA", time=at),
                         tick("TickByTickBidAsk", bidPrice=500.41, askPrice=500.42),
                         tick("TickByTickAllLast", price=500.41, size=300, exchange="NYSE", time=at),
                         tick("TickByTickBidAsk", bidPrice=0, askPrice=500.42)]   # unusable: ignored
        quote = [None, None]
        ev = ibkr._future_events("SPY", t, with_tick=False, quote=quote)
        self.assertEqual([(e["size"], e["bid"], e["ask"]) for e in ev],
                         [(100, 500.40, 500.41), (300, 500.41, 500.42)])
        self.assertEqual(quote, [500.41, 500.42])     # carried to the next packet
        t.tickByTicks = [tick("TickByTickAllLast", price=500.42, size=5, exchange="IEX", time=at)]
        self.assertEqual(ibkr._future_events("SPY", t, with_tick=False, quote=quote)[0]["bid"], 500.41)
        # Before any tick-by-tick quote, the line's.
        self.assertEqual(ibkr._future_events("SPY", t, with_tick=False, quote=[None, None])[0]["bid"], 1.0)

    def test_no_tick_by_tick_slot_left_says_so_and_keeps_the_price(self):
        ib = FakeStreamIB()
        ib.refuse_tbt = True
        c = self.streaming(ib=ib)
        with self.assertLogs("open-dashboard", "WARNING") as logs:
            ev = self.events(c)
        self.assertTrue(any("no tick-by-tick slot left for SPY" in m for m in logs.output))
        self.assertFalse([e for e in ev if e["kind"] == "stock"])
        self.assertIn("SPY", {e["symbol"] for e in ev if e["kind"] == "tick"})

    def test_rtvolume_for_options_and_shares_none_for_the_index(self):
        c = self.streaming()
        self.events(c)
        ticks = {ct.secType: g for ct, g in self.ib.subscribed}
        self.assertEqual(ticks, {"OPT": "233", "STK": "233", "IND": ""})

    def test_its_own_client_id_two_past_the_connections(self):
        c = self.streaming(client_id="47")
        self.events(c)
        self.assertEqual(self.ib.client_ids, [49])

    def test_lost_connection_ends_recv_and_the_heartbeat(self):
        c = self.streaming()
        seen = []
        self.events(c, during=lambda: seen.append(c._heartbeat.exists()))
        self.assertIn("lost", self.lost)
        self.assertEqual(seen, [True])
        self.assertFalse(c._heartbeat.exists())

    def test_resubscribe_cancels_only_whats_gone(self):
        c = self.streaming(ib=FakeStreamIB(lose_after=None))

        async def run():
            stream = await c.open_stream()
            await stream.subscribe(STREAM_OPTIONS, ["SPX"])
            await stream.subscribe(STREAM_OPTIONS[:1], ["SPX"])
            await stream.close()
        asyncio.run(run())
        first = [ct for ct, _ in self.ib.subscribed]
        self.assertEqual(len(first), 3)    # nothing asked for twice
        self.assertEqual(self.ib.cancelled[0].right, "P")

    def test_fits_its_lines(self):
        c = self.connector(tns_lines="3")
        self.assertTrue(c.stream_fits(["a", "b", "c"]))
        self.assertFalse(c.stream_fits(["a", "b", "c", "d"]))


class ChainTurns(IbkrCase):
    """One chain read at a time per IB Gateway, waited for in the app: side
    by side they piled into Gateway and swamped it (2026-11-24)."""

    def test_chains_read_one_at_a_time_and_a_waiting_one_reuses_the_read(self):
        import threading
        import time as _time

        class Slow(FakeGateway):
            def __init__(self):
                super().__init__()
                self.now = self.most = 0
                self.guard = threading.Lock()

            def snapshot(self, contracts, generic="", need=("bid", "ask")):
                with self.guard:
                    self.now += 1
                    self.most = max(self.most, self.now)
                    for x in contracts:
                        if x.secType == "OPT":
                            self.by_exp[x.lastTradeDateOrContractMonth] = \
                                self.by_exp.get(x.lastTradeDateOrContractMonth, 0) + 1
                _time.sleep(0.02)
                try:
                    return super().snapshot(contracts, generic, need)
                finally:
                    with self.guard:
                        self.now -= 1

        gw = Slow()
        gw.by_exp = {}
        c = self.connector(gw)
        c._spot = lambda symbol: 5000.0      # the quote isn't what's measured
        exps = ("2030-01-02", "2030-01-03")
        for e in exps:                        # listing and contracts cached; one read's size
            c.chain("SPX", e)
        one_read = dict(gw.by_exp)
        for e in exps:
            c._cache.pop(("chain", "SPX", e))
        gw.by_exp = {}
        threads = [threading.Thread(target=c.chain, args=("SPX", e)) for e in exps * 3]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(gw.most, 1)
        # Each expiration read once, though three asked for it at once.
        self.assertEqual(gw.by_exp, one_read)

    def test_a_turn_not_had_in_time_is_an_error(self):
        c = self.connector()
        turn = ibkr._chain_turn(c._host, c._port)
        turn.acquire()
        try:
            with mock.patch.object(ibkr, "CHAIN_TURN_WAIT_S", 0.01):
                with self.assertRaisesRegex(ConnectorError, "still reading other option chains"):
                    c.chain("SPX", "2030-01-02")
        finally:
            turn.release()

    def test_slow_source_settings(self):
        c = self.connector()
        self.assertEqual((c.max_expirations, c.fetch_workers), (4, 1))

    def test_more_lines_more_gex_expirations(self):
        # 4 for each expiration of `strikes` one batch holds, up to 10 (2026-11-30).
        self.assertEqual(self.connector(lines="180").max_expirations, 8)
        self.assertEqual(self.connector(lines="300").max_expirations, 10)
        self.assertEqual(self.connector(lines="180", strikes="90").max_expirations, 4)
        with tempfile.TemporaryDirectory() as d:
            c = self.connector(lines="180")
            c._heartbeat = Path(d) / "streaming"
            c._heartbeat.write_text("now")          # recording: 15 lines a batch
            self.assertEqual(c.max_expirations, 4)

    def test_the_next_expirations_ride_along_in_the_same_batch(self):
        c = self.connector(strikes="10")             # 20 contracts; 90 lines hold more
        c._spot = lambda symbol: 5000.0
        chain = c.chain("SPX", "2030-01-02")
        self.assertEqual({o["expiration"] for o in chain}, {"2030-01-02"})
        self.assertEqual(self.gateway.batches, [20 + 6 + 6])   # + 01-03 and the 01-18 monthly
        later = c.chain("SPX", "2030-01-03")                   # already read
        self.assertEqual(self.gateway.batches, [32])
        self.assertEqual(len(later), 6)
        self.assertEqual({o["expiration"] for o in c.chain("SPX", "2030-01-18")}, {"2030-01-18"})
        self.assertEqual(self.gateway.batches, [32])

    def test_no_room_no_ride_along(self):
        c = self.connector()                         # 45 strikes x 2 = the whole 90
        c._spot = lambda symbol: 5000.0
        c.chain("SPX", "2030-01-02")
        self.assertEqual(self.gateway.batches, [90])
        self.assertFalse(any(k[3] == "20300103" for k in self.gateway.calls if k[0] == "details"))

    def test_allowances_follow_the_accounts_lines(self):
        c = self.connector()
        self.assertEqual((c._tick_by_tick_streams(), c._depth_streams()), (5, 3))
        c = self.connector(account_lines="500")
        self.assertEqual((c._tick_by_tick_streams(), c._depth_streams()), (25, 5))


class Lines(IbkrCase):
    def test_zero_turns_time_and_sales_off(self):
        self.assertNotIn("trade_stream", IbkrConnector.offered({"tns_lines": "0"}))
        self.assertIn("trade_stream", IbkrConnector.offered({}))
        c = self.connector(tns_lines="0", recording_lines="99", recorder_lines="99")   # no budget then
        with self.assertRaisesRegex(ConnectorError, "off"):
            asyncio.run(c.open_stream())

    def test_a_second_choice_for_time_and_sales(self):
        self.assertEqual(IbkrConnector.second_choice, ("trade_stream",))

    def test_the_recording_lines_must_fit_the_account(self):
        with self.assertRaisesRegex(ValueError, "add up to 101 lines, over your account's 100"):
            self.connector(tns_lines="81")
        self.connector(tns_lines="200", recording_lines="20", account_lines="300")

    def test_chains_batch_smaller_while_the_recorder_streams(self):
        with tempfile.TemporaryDirectory() as d:
            c = self.connector()
            c._heartbeat = Path(d) / "streaming"
            c.chain("SPX", "2030-01-02")
            self.assertEqual(max(self.gateway.batches), 90)
            c._heartbeat.write_text("now")
            c._cache.clear()
            before = len(self.gateway.batches)
            c.chain("SPX", "2030-01-02")
            self.assertEqual(max(self.gateway.batches[before:]), 15)
            old = c._heartbeat.stat().st_mtime - 60
            os.utime(c._heartbeat, (old, old))   # a recorder that died without cleaning up
            self.assertEqual(c._batch_lines(), 90)

    def test_in_the_recorder_the_next_client_ids_and_its_own_batches(self):
        with mock.patch.dict(os.environ, {"OPEN_DASHBOARD_RECORDER": "stocks"}):
            with mock.patch.object(ibkr, "_shared_gateway") as shared:
                c = IbkrConnector({"client_id": "47"})
        self.assertEqual(shared.call_args.args[2], 48)
        self.assertEqual(c._stream_client_id, 49)
        self.assertEqual(c._batch_lines(), 5)
        with mock.patch.dict(os.environ, {"OPEN_DASHBOARD_RECORDER": "futures"}):
            with mock.patch.object(ibkr, "_shared_gateway") as shared:
                c = IbkrConnector({"client_id": "47"})
        self.assertEqual((shared.call_args.args[2], c._stream_client_id), (50, 51))

    def test_occ_symbols_back_to_their_parts(self):
        self.assertEqual(ibkr._parse_occ("SPXW300102C05000000"), ("SPXW", "2030-01-02", "C", 5000.0))
        self.assertIsNone(ibkr._parse_occ("SPY"))


class Explain(unittest.TestCase):
    def test_codes_members_can_act_on(self):
        self.assertIn("Market Data Subscriptions", explain(354, "not subscribed"))
        self.assertIn("second IBKR username", explain(10197, "competing session"))
        self.assertIn("lines setting", explain(101, "max tickers"))
        self.assertEqual(explain(9999, "odd"), "IBKR error 9999: odd")


if __name__ == "__main__":
    unittest.main()
