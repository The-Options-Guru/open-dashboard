"""The Tradier connector against a fake Tradier API: the shared contract plus
Tradier's own quirks (connectors/tradier.py's header lists them).

Every number here is made up. Real responses in the repo would be
redistribution (ROADMAP.md, boundary 1).
"""

import asyncio
import json
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

import requests

from connectors import tradier as tradier_mod
from connectors.base import ConnectorError
from connectors.tradier import STREAM_MAX_SYMBOLS, TradierConnector, _live_last
from tests.contract import ConnectorContract

LISTED = ["2030-01-02", "2030-01-03"]


def occ(root, strike, right="call"):
    return f"{root}300102{right[0].upper()}{int(strike * 1000):08d}"


def _option(root, strike, right, **over):
    o = {"symbol": occ(root, strike, right), "expiration_date": "2030-01-02",
         "root_symbol": root, "strike": strike, "option_type": right,
         "bid": 1.1, "ask": 1.3, "last": 1.2, "volume": 40, "open_interest": 900,
         "greeks": {"gamma": 0.004, "mid_iv": 0.18}}
    o.update(over)
    return o


def _chain():
    out = [_option(root, k, right) for root in ("SPXW", "SPX")
           for k in (4990.0, 5000.0, 5010.0) for right in ("call", "put")]
    # Fields Tradier sends as null on quiet contracts.
    out.append(_option("SPXW", 5020.0, "call", bid=None, ask=None, last=None,
                       volume=None, open_interest=None, greeks=None))
    return out


def _bars(times):
    return [{"time": f"2030-01-02T{t}:00", "timestamp": 0, "open": 5000.0, "high": 5002.0,
             "low": 4998.0, "close": 5001.0, "volume": 0, "price": 5000.0} for t in times]


CASH = ["09:30", "09:35", "15:55", "16:00"]
EXTENDED = ["04:00", "09:25", *CASH, "16:05", "19:55"]


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.ok = 200 <= status < 300
        self.text = body if isinstance(body, str) else repr(body)

    def json(self):
        return self._body


class FakeTradier:
    """Stands in for requests.Session. GET for data; POST only to open a
    stream session. Anything else fails the test: the connector has no
    business sending orders."""

    def __init__(self, fail=None):
        self.fail = fail          # None | "http" | "network" | "quota"
        self.requests = []
        self.headers = {}
        self.open_filter_empty = False
        self.one_expiration = False
        self.one_option = False

    def get(self, url, params=None, timeout=None):
        path = url.split("/v1", 1)[1]
        self.requests.append((path, dict(params or {})))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "http":
            return Response(500, "fake: internal error")
        if self.fail == "quota":
            expires = int((time.time() + 30) * 1000)
            return Response(400, f"Quota Violation: expires {expires}")
        return Response(200, self._route(path, params or {}))

    def post(self, url, params=None, timeout=None):
        path = url.split("/v1", 1)[1]
        assert path == "/markets/events/session", f"unexpected POST {path}"
        self.requests.append((path, {}))
        if self.fail == "http":
            return Response(500, "fake: internal error")
        self.sessions = getattr(self, "sessions", 0) + 1
        return Response(200, {"stream": {"url": "https://fake.invalid/v1/markets/events",
                                         "sessionid": f"fake-session-{self.sessions}"}})

    def _route(self, path, params):
        if path == "/markets/quotes" and "," in params["symbols"]:
            # A board: BRK.B is spelled BRK/B, one Tradier doesn't know is named apart.
            known = [s for s in params["symbols"].split(",") if s != "NOPE"]
            return {"quotes": {"quote": [{"symbol": s, "last": 102.0, "prevclose": 100.0} for s in known],
                               "unmatched_symbols": {"symbol": "NOPE"}}}
        if path == "/markets/quotes":
            # One symbol comes back as an object, not a list.
            return {"quotes": {"quote": {"symbol": params["symbols"], "last": 5000.0,
                                         "close": None, "prevclose": 4990.0,
                                         "root_symbols": "SPXW,SPX"}}}
        if path == "/markets/options/expirations":
            return {"expirations": {"date": LISTED[0] if self.one_expiration else LISTED}}
        if path == "/markets/options/chains":
            if params["expiration"] not in LISTED:
                return {"options": None}
            chain = _chain()
            return {"options": {"option": chain[0] if self.one_option else chain}}
        if path == "/markets/timesales":
            if params.get("session_filter") == "open":
                return {"series": None if self.open_filter_empty else {"data": _bars(CASH)}}
            return {"series": {"data": _bars(EXTENDED)}}
        if path == "/markets/history":
            return {"history": {"day": [
                {"date": "2030-01-02", "open": 5000.0, "high": 5010.0, "low": 4990.0, "close": 5005.0,
                 "volume": 0},
                {"date": "2030-01-03", "open": 5005.0, "high": 5020.0, "low": 5000.0, "close": 5015.0,
                 "volume": 0}]}}
        raise AssertionError(f"unexpected Tradier call {path}")


def tradier(fail=None):
    c = TradierConnector({"token": "fake-token", "base_url": "https://fake.invalid/v1"})
    fake = FakeTradier(fail)
    fake.headers = c._http.headers  # keep what the connector set up
    c._http = fake
    return c, fake


# -- the stream ----------------------------------------------------------------

OPT_C, OPT_P = occ("SPXW", 5000.0, "call"), occ("SPXW", 5000.0, "put")
T = 1893600000000  # 2030-01-02, epoch ms


def timesale(symbol, last, size, bid="1.1", ask="1.3", ts=T + 1, exch="C", **more):
    return {"type": "timesale", "symbol": symbol, "exch": exch, "bid": bid, "ask": ask,
            "last": last, "size": size, "date": str(ts), **more}


def trade(symbol, price, size, ts=T + 1):
    return {"type": "trade", "symbol": symbol, "exch": "Q", "price": price, "size": size,
            "cvol": "1", "date": str(ts), "last": price}


def frame(*msgs):
    return "\n".join(m if isinstance(m, str) else json.dumps(m) for m in msgs)


# Played after subscribe, one frame per recv(), then the connection drops.
# Shapes as the stream sends them (docs/tape-notes.md 6.5, 6.10, 6.16); all
# values made up.
FRAMES = [
    # Subscribe placeholders: an option's and the index's. Dropped silently.
    frame({"type": "trade", "symbol": OPT_C, "exch": "", "price": "", "size": "0",
           "cvol": "0", "date": "0"},
          {"type": "trade", "symbol": "SPX", "exch": "", "price": "", "size": "0",
           "cvol": "0", "date": "0"}),
    # An option print, then its `trade` copy, which carries no quote.
    frame(timesale(OPT_C, "1.3", "2"), trade(OPT_C, "1.3", "2")),
    # The index: only ever a `trade`, size "0".
    frame(trade("SPX", "5000.5", "0")),
    # A share print: timesale (tick + stock print), then its trade copy (tick only).
    frame(timesale("SPY", "500.02", "100", bid="500.01", ask="500.02", exch="Q"),
          trade("SPY", "500.02", "100")),
    # Several messages in one frame, with a blank line, and a quote event.
    frame(timesale(OPT_P, "1.2", "5"), "", {"type": "quote", "symbol": OPT_P, "bid": "1.1"}),
    # Not JSON.
    frame("not json"),
    # A print with no quote: kept, bid/ask None.
    frame(timesale(OPT_P, "1.25", "1", bid="", ask="")),
    # Not prints: size 0, empty price, NaN, zero time.
    frame(timesale(OPT_C, "1.3", "0"), timesale(OPT_C, "", "1"), timesale(OPT_C, "NaN", "1"),
          timesale(OPT_C, "1.3", "1", ts=0)),
]

EXPECTED = [
    {"kind": "option", "symbol": OPT_C, "ts_ms": T + 1, "price": 1.3, "size": 2,
     "bid": 1.1, "ask": 1.3, "exch": "C"},
    {"kind": "tick", "symbol": "SPX", "ts_ms": T + 1, "price": 5000.5},
    {"kind": "tick", "symbol": "SPY", "ts_ms": T + 1, "price": 500.02},
    {"kind": "stock", "symbol": "SPY", "ts_ms": T + 1, "price": 500.02, "size": 100,
     "bid": 500.01, "ask": 500.02, "exch": "Q"},
    {"kind": "tick", "symbol": "SPY", "ts_ms": T + 1, "price": 500.02},
    {"kind": "option", "symbol": OPT_P, "ts_ms": T + 1, "price": 1.2, "size": 5,
     "bid": 1.1, "ask": 1.3, "exch": "C"},
    {"kind": "other"},
    {"kind": "other"},
    {"kind": "option", "symbol": OPT_P, "ts_ms": T + 1, "price": 1.25, "size": 1,
     "bid": None, "ask": None, "exch": "C"},
    {"kind": "other"}, {"kind": "other"}, {"kind": "other"}, {"kind": "other"},
]


class FakeSocket:
    def __init__(self, frames):
        self.frames = list(frames)
        self.sent = []
        self.closed = 0

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def recv(self):
        if not self.frames:
            raise OSError("fake: connection reset")
        return self.frames.pop(0)

    async def close(self):
        self.closed += 1


class StreamFake:
    """Patches websockets.connect to hand out FakeSockets."""

    def __init__(self, frames=FRAMES, refuse=False):
        self.frames, self.refuse, self.sockets = frames, refuse, []

    async def connect(self, url, **kwargs):
        if self.refuse:
            raise OSError("fake: refused")
        self.sockets.append(FakeSocket(self.frames))
        return self.sockets[-1]


class TradierContract(ConnectorContract, unittest.TestCase):
    STREAM_OPTIONS = [OPT_C, OPT_P]
    STREAM_UNDERLYINGS = ["SPX", "SPY"]

    def setUp(self):
        self.enterContext(mock.patch("websockets.connect", StreamFake().connect))

    def connector(self):
        return tradier()[0]

    def failing_connector(self):
        return tradier("http")[0]

    def streaming_connector(self):
        return tradier()[0]


class TradierStream(unittest.TestCase):
    def run_stream(self, fake=None, conn=None):
        fake = fake or StreamFake()
        c, http = conn or tradier()

        async def go():
            with mock.patch("websockets.connect", fake.connect):
                stream = await c.open_stream()
                await stream.subscribe([OPT_P, OPT_C], ["SPY", "SPX"])
                events = []
                with self.assertRaises(ConnectorError):
                    while True:
                        events.extend(await stream.recv())
                await stream.close()
                return events
        return asyncio.run(go()), fake, http

    def test_events(self):
        events, _, _ = self.run_stream()
        self.assertEqual(events, EXPECTED)

    def test_subscribe_message(self):
        _, fake, _ = self.run_stream()
        self.assertEqual(fake.sockets[0].sent, [{
            "symbols": ["SPX", OPT_C, OPT_P, "SPY"], "sessionid": "fake-session-1",
            "filter": ["timesale", "trade"], "linebreak": True, "advancedDetails": True}])
        self.assertEqual(fake.sockets[0].closed, 1)

    def test_shares_alone_ask_for_every_print(self):
        # A stock-trades-only run: odd lots, average-price and contingent
        # prints too (validOnly false). With options in it, as before.
        shares = json.loads(tradier_mod._subscribe_message(["NVDA", "QQQ", "SPY"], "s"))
        self.assertIs(shares["validOnly"], False)
        self.assertIs(shares["advancedDetails"], True)
        mixed = json.loads(tradier_mod._subscribe_message(["SPY", OPT_C], "s"))
        self.assertNotIn("validOnly", mixed)

    def test_an_average_price_print_moves_no_price_but_is_kept(self):
        msg = timesale("SPY", "499.20", "900", exch="D", flag="@4W")
        events = tradier_mod._events(msg, frozenset({"SPY"}))
        self.assertEqual([e["kind"] for e in events], ["stock"])
        self.assertEqual(events[0]["cond"], "@4W")
        plain = tradier_mod._events(timesale("SPY", "500.0", "100", flag="@F"), frozenset({"SPY"}))
        self.assertEqual([e["kind"] for e in plain], ["tick", "stock"])

    def test_a_cancel_or_correction_is_not_another_print(self):
        for more in ({"cancel": True}, {"correction": True}):
            self.assertIsNone(tradier_mod._print(timesale("SPY", "500.0", "100", **more), "stock"))
        self.assertIsNotNone(tradier_mod._print(timesale("SPY", "500.0", "100", cancel=False), "stock"))

    def test_every_connection_gets_a_fresh_session(self):
        conn = tradier()
        self.run_stream(conn=conn)
        _, fake, http = self.run_stream(conn=conn)
        self.assertEqual(fake.sockets[0].sent[0]["sessionid"], "fake-session-2")
        self.assertEqual([p for p, _ in http.requests], ["/markets/events/session"] * 2)

    def test_session_refused(self):
        c, _ = tradier("http")
        with self.assertRaises(ConnectorError):
            asyncio.run(c.open_stream())

    def test_connect_refused(self):
        c, _ = tradier()
        with mock.patch("websockets.connect", StreamFake(refuse=True).connect):
            with self.assertRaises(ConnectorError):
                asyncio.run(c.open_stream())

    def test_a_timesales_flag_is_its_conditions(self):
        ev = tradier_mod._print(timesale("SPY", "500.0", "100", exch="D", flag="W"), "stock")
        self.assertEqual(ev["cond"], "W")
        for msg in (timesale("SPY", "500.0", "100"), timesale("SPY", "500.0", "100", flag="")):
            self.assertNotIn("cond", tradier_mod._print(msg, "stock"))

    def test_underlying_edge_cases(self):
        from connectors.tradier import _events
        under = frozenset({"SPX", "SPY"})
        index = trade("SPX", "5000.5", "0")
        no_last = {k: v for k, v in index.items() if k != "last"}
        self.assertEqual(_events(no_last, under)[0]["price"], 5000.5)  # falls back to `price`
        # A broken `trade` is dropped like a placeholder (never a tick, never
        # counted, as the recorder always did); other event types are counted.
        for bad in (dict(index, last="NaN", price="NaN"), dict(index, date="0")):
            self.assertEqual(_events(bad, under), [], bad)
        for other in (dict(index, type="quote"), dict(index, type="summary")):
            self.assertEqual(_events(other, under), [{"kind": "other"}], other)
        # A symbol nobody subscribed to as an underlying isn't a stock print.
        self.assertEqual(_events(timesale("IWM", "200.0", "10"), under), [{"kind": "other"}])
        self.assertEqual(_events("not a dict", under), [{"kind": "other"}])

    def test_expirations_include_every_root(self):
        # Without includeAllRoots, SPX lists its monthlies only (probed
        # 2026-10-01): the dailies the recorder's 1DTE needs would vanish.
        c, fake = tradier()
        c.expirations("SPX")
        self.assertEqual(fake.requests[0][1].get("includeAllRoots"), "true")

    def test_stream_fits_the_symbol_cap(self):
        c, _ = tradier()
        syms = [occ("SPXW", 1000.0 + k) for k in range(STREAM_MAX_SYMBOLS + 1)]
        self.assertTrue(c.stream_fits(syms[:STREAM_MAX_SYMBOLS]))
        self.assertFalse(c.stream_fits(syms))

    def test_recorder_streams(self):
        c, _ = tradier()
        self.assertEqual(c.recorder_streams, 6)
        self.assertEqual(TradierConnector({"token": "t", "recorder_streams": "2"}).recorder_streams, 2)
        for bad in ("0", "9", "two"):
            with self.assertRaises(ValueError):
                TradierConnector({"token": "t", "recorder_streams": bad})

    def test_stream_fits_the_size_cap(self):
        # Under the count cap, over 60,000 characters: long symbols.
        c, _ = tradier()
        self.assertFalse(c.stream_fits(["X" * 40 + str(k) for k in range(1500)]))
        self.assertTrue(c.stream_fits(["X" * 40 + str(k) for k in range(1000)]))


class TradierQuirks(unittest.TestCase):
    def test_empty_token_is_refused(self):
        with self.assertRaisesRegex(ValueError, "token is empty"):
            TradierConnector({"token": ""})

    def test_sends_the_token(self):
        _, fake = tradier()
        self.assertEqual(fake.headers["Authorization"], "Bearer fake-token")

    def test_network_failure_is_a_connector_error(self):
        c, _ = tradier("network")
        with self.assertRaises(ConnectorError):
            c.quote("SPX")

    def test_quota_violation_stops_calling_until_reset(self):
        c, fake = tradier("quota")
        with self.assertRaises(ConnectorError):
            c.expirations("SPX")
        sent = len(fake.requests)
        with self.assertRaisesRegex(ConnectorError, "quota"):
            c.chain("SPX", LISTED[0])
        self.assertEqual(len(fake.requests), sent, "called Tradier while blocked")

    def test_single_items_arrive_unwrapped(self):
        c, fake = tradier()
        fake.one_expiration = fake.one_option = True
        self.assertEqual(c.expirations("SPX"), [LISTED[0]])
        self.assertEqual(len(c.chain("SPX", LISTED[0])), 1)

    def test_nulls_become_zeros_or_none(self):
        c, _ = tradier()
        quiet = next(o for o in c.chain("SPX", LISTED[0]) if o["strike"] == 5020.0)
        self.assertEqual((quiet["bid"], quiet["ask"], quiet["volume"], quiet["open_interest"]),
                         (0, 0, 0, 0))
        self.assertIsNone(quiet["vendor_gamma"])
        self.assertIsNone(quiet["last"])

    def test_quote_and_roots_share_one_call(self):
        c, fake = tradier()
        c.quote("SPX")
        self.assertEqual(c.option_roots("SPX"), ["SPXW", "SPX"])
        self.assertEqual(len(fake.requests), 1)

    def test_bars_fall_back_when_the_open_filter_comes_back_empty(self):
        c, fake = tradier()
        fake.open_filter_empty = True
        bars = c.bars("SPX", 5)
        self.assertEqual([b["t"][11:16] for b in bars], CASH)
        filters = [p.get("session_filter") for path, p in fake.requests]
        self.assertEqual(filters, ["open", "all"])
        # The symbol is pinned to `all` for a while, so the next call skips `open`.
        c.bars("SPX", 5)
        self.assertEqual(fake.requests[-1][1]["session_filter"], "all")
        self.assertEqual(len(fake.requests), 3)

    def test_extended_hours_bars_keep_the_whole_day(self):
        c, fake = tradier()
        bars = c.bars("SPX", 5, extended=True)
        self.assertEqual([b["t"][11:16] for b in bars], EXTENDED)
        self.assertEqual([p.get("session_filter") for _, p in fake.requests], ["all"])

    def test_other_bar_sizes(self):
        c, fake = tradier()
        c.bars("SPX", 5, "1min")
        self.assertEqual(fake.requests[-1][1]["interval"], "1min")
        # Asked for no further back than Tradier keeps (it refuses otherwise).
        c.bars("SPX", 400, "15min")
        start = fake.requests[-1][1]["start"][:10]
        self.assertGreaterEqual(start, (datetime.now() - timedelta(days=57)).strftime("%Y-%m-%d"))
        daily = c.bars("SPX", 30, "daily")
        self.assertEqual(fake.requests[-1][0], "/markets/history")
        self.assertEqual([b["t"] for b in daily], ["2030-01-02T00:00:00", "2030-01-03T00:00:00"])
        with self.assertRaises(ValueError):
            c.bars("SPX", 5, "30min")



class TradierStaleLast(unittest.TestCase):
    """Overnight /markets/quotes keeps `last` at the close while bid/ask move."""

    CLOSE, NIGHT = 1_765_400_100_000, 1_765_400_100_000 + 8 * 3600_000

    def quote(self, last, bid, ask, traded, quoted):
        return {"last": last, "bid": bid, "ask": ask, "trade_date": traded,
                "bid_date": quoted, "ask_date": quoted}

    def test_stale_last_outside_the_quote_gives_the_midpoint(self):
        q = self.quote(653.69, 646.60, 646.70, self.CLOSE, self.NIGHT)   # QQQ, 2026-12-10 00:47 ET
        self.assertEqual(_live_last(q), 646.65)

    def test_a_fresh_or_inside_last_stands(self):
        self.assertEqual(_live_last(self.quote(646.65, 646.60, 646.70, self.CLOSE, self.NIGHT)), 646.65)
        # just traded through a quote not yet updated: daytime, keep it
        self.assertEqual(_live_last(self.quote(646.80, 646.60, 646.70, self.NIGHT, self.NIGHT + 5_000)), 646.80)

    def test_no_or_wild_quote_keeps_the_last(self):
        self.assertEqual(_live_last(self.quote(100.0, None, None, self.CLOSE, self.NIGHT)), 100.0)
        self.assertEqual(_live_last(self.quote(100.0, 0, 0, self.CLOSE, self.NIGHT)), 100.0)
        self.assertEqual(_live_last(self.quote(120.0, 90.0, 110.0, self.CLOSE, self.NIGHT)), 120.0)
        self.assertIsNone(_live_last({"last": None}))


if __name__ == "__main__":
    unittest.main()
