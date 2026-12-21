"""The tastytrade connector against a fake tastytrade (REST and DXLink): the
shared contract plus tastytrade's own quirks (connectors/tastytrade.py's
header lists them).

Every number here is made up. Real responses in the repo would be
redistribution (ROADMAP.md, boundary 1).
"""

import asyncio
import json
import time
import unittest
from datetime import datetime
from unittest import mock

import requests

from connectors import tastytrade as ttmod
from connectors.base import ConnectorError, QuotesRefused
from connectors.tastytrade import TastytradeConnector, occ_to_streamer, streamer_to_occ
from tests.contract import ConnectorContract

EXP, EXP2 = "2030-01-02", "2030-01-03"
SECRET = "fake-client-secret-123"


def occ_padded(root, exp, right, strike):
    return f"{root:<6}{exp[2:4]}{exp[5:7]}{exp[8:10]}{right}{round(strike * 1000):08d}"


def streamer(root, exp, right, strike):
    s = f"{strike:.3f}".rstrip("0").rstrip(".")
    return f".{root}{exp[2:4]}{exp[5:7]}{exp[8:10]}{right}{s}"


def strike_row(root, exp, k):
    return {"strike-price": f"{k:.1f}",
            "call": occ_padded(root, exp, "C", k), "call-streamer-symbol": streamer(root, exp, "C", k),
            "put": occ_padded(root, exp, "P", k), "put-streamer-symbol": streamer(root, exp, "P", k)}


def nested(strikes=(4990.0, 5000.0, 5002.5, 5010.0)):
    def item(root, exps):
        return {"root-symbol": root, "underlying-symbol": "SPX", "option-chain-type": "Standard",
                "expirations": [{"expiration-date": e, "expiration-type": "Weekly", "days-to-expiration": 1,
                                 "settlement-type": "PM", "strikes": [strike_row(root, e, k) for k in strikes]}
                                for e in exps]}
    # Like the real thing: one item per root, SPXW (dailies) and SPX (monthlies).
    return {"data": {"items": [item("SPXW", [EXP2, EXP]), item("SPX", [EXP])]}}


def option_md(symbol):
    k = int(symbol[-8:]) / 1000
    quiet = k == 5010.0  # a contract the endpoint sends with nothing filled in
    return {"symbol": symbol, "instrument-type": "Equity Option",
            "bid": None if quiet else "1.1", "ask": None if quiet else "1.3",
            "last": None if quiet else "1.2", "volume": "0.0" if quiet else "40.0",
            "open-interest": 0 if quiet else 900,
            "gamma": None if quiet else "0.004", "volatility": None if quiet else "0.18"}


def fop_strike(series, exp, k, exch="XCME"):
    """A futures option strike as /futures-option-chains lists it: the
    contract's symbol and its stream symbol, both carrying the series code."""
    ymd, code = f"{exp[2:4]}{exp[5:7]}{exp[8:10]}", f"{series}F0"
    text = f"{k:.3f}".rstrip("0").rstrip(".")
    return {"strike-price": f"{k:.1f}",
            "call": f"./ESH0 {code} {ymd}C{text}", "call-streamer-symbol": f"./{series}F30C{text}:{exch}",
            "put": f"./ESH0 {code} {ymd}P{text}", "put-streamer-symbol": f"./{series}F30P{text}:{exch}"}


def futures_nested():
    """/ES's options on two dates: on EXP a PM weekly (E1A) and, sharing its
    root and date, a second PM series (kept out: the first listed wins); on
    EXP2 the AM quarterly (root ES) beside a PM weekly."""
    def exp(series, date, settlement, strikes=(4990.0, 5000.0)):
        return {"underlying-symbol": "/ESH0", "root-symbol": "/ES", "option-root-symbol": series,
                "expiration-date": date, "expiration-type": "Weekly", "settlement-type": settlement,
                "notional-value": "0.5", "display-factor": "0.01",
                "strikes": [fop_strike(series, date, k) for k in strikes]}
    return {"data": {"futures": [], "option-chains": [{"underlying-symbol": "/ES", "root-symbol": "/ES",
        "expirations": [exp("E1A", EXP, "PM"), exp("EW1", EXP, "PM", (5000.0, 5010.0)),
                        exp("ES", EXP2, "AM"), exp("E1B", EXP2, "PM")]}]}}


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.ok = 200 <= status < 300
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not JSON")
        return self._body


class FakeTasty:
    """Stands in for requests.Session: POST only to log in, GET for data.
    Anything else fails the test: the connector has no business trading."""

    def __init__(self, fail=None, strikes=None):
        self.fail = fail        # None | "http" | "network" | "expire-once" | "refuse-login" | "unfunded"
        self.strikes = strikes
        self.headers = {}
        self.logins, self.gets, self.batches = [], [], []

    def post(self, url, data=None, timeout=None):
        path = url.split("tastyworks.com", 1)[1]
        assert path == "/oauth/token", f"unexpected POST {path}"
        self.logins.append(dict(data))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail in ("http", "refuse-login"):
            return Response(401, {"error": f"invalid client_secret {data.get('client_secret')}"})
        return Response(200, {"access_token": f"fake-access-{len(self.logins)}", "expires_in": 900,
                              "token_type": "Bearer"})

    def get(self, url, params=None, headers=None, timeout=None):
        path = url.split("tastyworks.com", 1)[1]
        self.gets.append((path, params, (headers or {}).get("Authorization")))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "http":
            return Response(500, "fake: internal error")
        if self.fail == "expire-once" and len(self.gets) == 1:
            return Response(401, {"error": "token expired"})
        if self.fail == "limited" or (self.fail == "limited-once" and len(self.gets) == 1):
            return Response(429, "<html>\r\n<head><title>429 Too Many Requests</title></head>\r\n"
                                 "<body><center><h1>429 Too Many Requests</h1></center></body></html>")
        if path == "/option-chains/SPX/nested":
            return Response(200, nested(self.strikes) if self.strikes else nested())
        if path.startswith("/option-chains/"):
            return Response(404, "fake: no chain")
        if path == "/futures-option-chains/ES/nested":
            return Response(200, futures_nested())
        if path.startswith("/futures-option-chains/"):
            return Response(404, "fake: no chain")
        if path == "/market-data/by-type":
            if self.fail == "unfunded":
                return Response(403, {"error": {"code": "fake_unfunded", "message": "fake: no quotes"}})
            if "equity-option" in params:
                syms = params["equity-option"]
                self.batches.append(len(syms))
                if len(syms) > 100:
                    return Response(400, "fake: more than 100 symbols")
                return Response(200, {"data": {"items": [option_md(s) for s in syms]}})
            if "future-option" in params:
                syms = params["future-option"]
                self.batches.append(len(syms))
                return Response(200, {"data": {"items": [
                    {"symbol": s, "instrument-type": "Future Option", "bid": "10.0", "ask": "10.5",
                     "last": "10.25", "volume": "7.0", "open-interest": 300, "gamma": "0.001",
                     "volatility": "0.2"} for s in syms]}})
            if "equity" in params and "index" not in params:
                # A board: BRK.B is spelled BRK/B; after hours `last` has moved on from last-mkt.
                return Response(200, {"data": {"items": [
                    {"symbol": s, "instrument-type": "Equity", "last": "103.0", "last-mkt": "102.0",
                     "prev-close": "100.0"} for s in params["equity"].split(",") if s != "NOPE"]}})
            if params.get("future") == "/ESZ9":
                return Response(200, {"data": {"items": [
                    {"symbol": "/ESZ9", "instrument-type": "Future", "last": "5001.25",
                     "prev-close": "4995.0"}]}})
            if params.get("index") == "SPX":
                return Response(200, {"data": {"items": [
                    {"symbol": "SPX", "instrument-type": "Index", "last": "5000.5", "prev-close": "4990.0"}]}})
            return Response(200, {"data": {"items": []}})
        if path == "/instruments/futures":
            code = params["product-code[]"]
            return Response(200, {"data": {"items": [
                {"symbol": f"/{code}H0", "streamer-symbol": f"/{code}H30:XCME", "active-month": False},
                {"symbol": f"/{code}Z9", "streamer-symbol": f"/{code}Z29:XCME", "active-month": True}]}})
        if path == "/api-quote-tokens":
            return Response(200, {"data": {"token": f"fake-dx-{len(self.logins)}", "level": "api",
                                           "dxlink-url": "wss://fake.invalid/realtime"}})
        raise AssertionError(f"unexpected GET {path}")


def tasty(fail=None, strikes=None, client_id=""):
    c = TastytradeConnector({"client_id": client_id, "client_secret": SECRET,
                             "refresh_token": "fake-refresh", "base_url": "https://api.tastyworks.com"})
    fake = FakeTasty(fail, strikes)
    c._http = fake
    return c, fake


# -- the stream -----------------------------------------------------------------

T = 1893600000000  # 2030-01-02, epoch ms
OPT_C = "SPXW300102C05000000"
OPT_P = "SPY300102P00512500"


def tas(sym, price=1.3, size=2.0, **over):
    return {"eventType": "TimeAndSale", "eventSymbol": sym, "time": T + 1, "price": price, "size": size,
            "bidPrice": 1.2, "askPrice": 1.3, "exchangeCode": "C", "type": "NEW", "validTick": True,
            "aggressorSide": "BUY", "spreadLeg": False, **over}


# One FEED_DATA frame per entry, played after subscribe; all values made up.
FRAMES = [
    [tas(".SPXW300102C5000")],
    # An odd lot marked validTick false: still a real trade, kept.
    [tas(".SPY300102P512.5", price=0.5, size=1.0, validTick=False, bidPrice=0.45, askPrice=0.5)],
    # Corrections, cancels and unusable prices are not prints.
    [tas(".SPXW300102C5000", type="CORRECTION"), tas(".SPXW300102C5000", type="CANCEL"),
     tas(".SPXW300102C5000", price="NaN"), tas(".SPXW300102C5000", size=0.0)],
    # The index's price, and a Trade with no usable price (dropped silently).
    [{"eventType": "Trade", "eventSymbol": "SPX", "time": T + 2, "price": 5000.5},
     {"eventType": "Trade", "eventSymbol": "SPX", "time": T + 3, "price": "NaN"}],
    # A share print: reported since 2026-11-25 (a Nasdaq-only tape, kept to compare).
    [tas("SPY", price=512.0, size=100.0, bidPrice=511.99, askPrice=512.0, exchangeCode="Q")],
    # Not ours to report: a Quote, a compact-format row, a symbol that isn't OCC.
    [{"eventType": "Quote", "eventSymbol": ".SPXW300102C5000", "bidPrice": 1.2},
     ["TimeAndSale", ".SPXW300102C5000", 1.3], tas(".NOTASYMBOL")],
]
EXPECTED = [
    {"kind": "option", "symbol": OPT_C, "ts_ms": T + 1, "price": 1.3, "size": 2, "bid": 1.2, "ask": 1.3,
     "exch": "C"},
    {"kind": "option", "symbol": OPT_P, "ts_ms": T + 1, "price": 0.5, "size": 1, "bid": 0.45, "ask": 0.5,
     "exch": "C"},
    {"kind": "other"}, {"kind": "other"}, {"kind": "other"}, {"kind": "other"},
    {"kind": "tick", "symbol": "SPX", "ts_ms": T + 2, "price": 5000.5},
    {"kind": "stock", "symbol": "SPY", "ts_ms": T + 1, "price": 512.0, "size": 100, "bid": 511.99,
     "ask": 512.0, "exch": "Q"},
    {"kind": "other"}, {"kind": "other"}, {"kind": "other"},
]


def candle_history(symbol, since_ms, quiet_first=False):
    """Made-up 5-minute candles from `since_ms` to now, the way DXLink sends a
    Candle subscription's history: newest first, the first flagged
    SNAPSHOT_BEGIN, the last SNAPSHOT_END; an overnight bar (dropped: not the
    regular session), a REMOVE_EVENT and an unpriced bar among them."""
    step = 5 * 60_000
    start = since_ms // step * step + step
    times = list(range(start, int(time.time() * 1000), step))[::-1]
    out = []
    for i, ms in enumerate(times):
        c = 5000 + (ms // step) % 7
        out.append({"eventType": "Candle", "eventSymbol": symbol, "time": ms, "open": c,
                    "high": c + 2, "low": c - 2, "close": c + 1,
                    "volume": "NaN" if symbol.startswith("SPX") else 100,
                    "eventFlags": 4 if i == 0 else 8 if i == len(times) - 1 else 0})
    if out:
        out.insert(1, dict(out[1], eventFlags=2, close=1.0))     # a removal: not a bar
        out.insert(2, dict(out[2], open="NaN"))                  # unpriced: not a bar
    return out


class FakeDXLink:
    """A DXLink server: answers the handshake in order, refuses a channel
    before AUTH, plays FRAMES after the first subscription, then drops.
    Answers a Candle subscription with its history (candle_history), unless
    `silent`, as DXLink does while a future's history is being prepared."""

    def __init__(self, frames=FRAMES, silent=False):
        self.silent = silent
        self.frames = [list(f) for f in frames]
        self.sent, self.out = [], []
        self.authorized = False
        self.closed = 0
        self.out.append({"type": "SETUP", "channel": 0, "version": "fake", "keepaliveTimeout": 60})
        self.out.append({"type": "AUTH_STATE", "channel": 0, "state": "UNAUTHORIZED"})

    async def send(self, text):
        msg = json.loads(text)
        self.sent.append(msg)
        t = msg["type"]
        if t == "AUTH":
            self.authorized = True
            self.out.append({"type": "AUTH_STATE", "channel": 0, "state": "AUTHORIZED"})
        elif t == "CHANNEL_REQUEST":
            if not self.authorized:
                self.out.append({"type": "ERROR", "channel": 0, "error": "BAD_ACTION",
                                 "message": "AUTH step missing"})
            else:
                self.out.append({"type": "CHANNEL_OPENED", "channel": msg["channel"], "service": "FEED"})
        elif t == "FEED_SETUP":
            self.out.append({"type": "FEED_CONFIG", "channel": msg["channel"], "dataFormat": "FULL"})
        elif t == "FEED_SUBSCRIPTION" and any(a.get("type") == "Candle" for a in msg.get("add") or []):
            if self.silent:
                return
            for a in msg["add"]:
                hist = candle_history(a["symbol"], a["fromTime"])
                for i in range(0, len(hist), 100):   # in frames, as the real one does
                    self.out.append({"type": "FEED_DATA", "channel": msg["channel"], "data": hist[i:i + 100]})
        elif t == "FEED_SUBSCRIPTION" and msg.get("add") and self.frames:
            self.out.append({"type": "KEEPALIVE", "channel": 0})
            for f in self.frames:
                self.out.append({"type": "FEED_DATA", "channel": msg["channel"], "data": f})
            self.frames = []

    async def recv(self):
        if not self.out:
            if self.silent:
                await asyncio.sleep(3600)   # nothing, ever: the caller gives up
            raise OSError("fake: connection reset")
        return json.dumps(self.out.pop(0))

    async def close(self):
        self.closed += 1


class DXLinkPatch:
    def __init__(self, **kw):
        self.kw, self.servers, self.urls = kw, [], []

    async def connect(self, url, **kwargs):
        self.urls.append(url)
        self.servers.append(FakeDXLink(**self.kw))
        return self.servers[-1]


class TastytradeContract(ConnectorContract, unittest.TestCase):
    STREAM_OPTIONS = [OPT_C, OPT_P]
    STREAM_UNDERLYINGS = ["SPX", "SPY"]

    def setUp(self):
        self.enterContext(mock.patch("websockets.connect", DXLinkPatch().connect))

    def connector(self):
        return tasty()[0]

    def failing_connector(self):
        return tasty("http")[0]

    def streaming_connector(self):
        return tasty()[0]


class TastytradeBars(unittest.TestCase):
    def bars(self, symbol, interval="5min", extended=False, **patch):
        dx = DXLinkPatch(**patch)
        with mock.patch("websockets.connect", dx.connect):
            c, fake = tasty()
            return c.bars(symbol, 5, interval, extended=extended), dx, fake

    def test_daily_candles_are_dated_in_utc(self):
        bars, dx, _ = self.bars("SPY", "daily")
        add = next(m for m in dx.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION")["add"]
        self.assertEqual([a["symbol"] for a in add], ["SPY{=1d}"])
        self.assertTrue(bars)
        for b in bars:   # the made-up candles span all hours: none dropped as out of session
            self.assertTrue(b["t"].endswith("T00:00:00"), b["t"])
            self.assertLess(datetime.fromisoformat(b["t"]).weekday(), 5)

    def test_regular_session_bars_in_eastern_time(self):
        bars, dx, _ = self.bars("SPY")
        self.assertTrue(bars)
        for b in bars:
            t = datetime.fromisoformat(b["t"])
            self.assertTrue(t.weekday() < 5 and "09:30" <= b["t"][11:16] < "16:00", b["t"])
            self.assertEqual(b["h"], b["o"] + 2)          # never the removed or unpriced ones
        self.assertEqual(bars, sorted(bars, key=lambda b: b["t"]))
        add = next(m for m in dx.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION")["add"]
        self.assertEqual([a["symbol"] for a in add], ["SPY{=5m}"])

    def test_extended_hours_bars_are_the_stock_week(self):
        bars, _, _ = self.bars("SPY", extended=True)
        times = {b["t"][11:16] for b in bars}
        self.assertTrue(any(t < "09:30" for t in times) and any(t >= "16:00" for t in times), times)
        for b in bars:   # the made-up candles run around the clock: overnight kept (the
            t = datetime.fromisoformat(b["t"])   # chart trims it), the weekend left out
            hm = b["t"][11:16]
            self.assertTrue(t.weekday() <= 3 or (t.weekday() == 4 and hm < "20:00")
                            or (t.weekday() == 6 and hm >= "20:00"), b["t"])
        self.assertTrue(any(b["t"][11:16] < "04:00" for b in bars))

    def test_a_futures_overnight_session_is_asked_for_when_extended(self):
        _, dx, _ = self.bars("/ES", extended=True)
        add = next(m for m in dx.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION")["add"]
        self.assertEqual([a["symbol"] for a in add], ["/ESZ29:XCME{=5m}"])

    def test_an_index_has_no_volume(self):
        bars, _, _ = self.bars("SPX")
        self.assertEqual({b["v"] for b in bars}, {0})

    def test_a_future_is_asked_by_its_active_contract(self):
        _, dx, fake = self.bars("/ES")
        add = next(m for m in dx.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION")["add"]
        self.assertEqual([a["symbol"] for a in add], ["/ESZ29:XCME{=5m,tho=true}"])
        self.assertIn(("/instruments/futures", {"product-code[]": "ES"}), [g[:2] for g in fake.gets])

    def test_no_answer_is_asked_again_then_fails_cleanly(self):
        with mock.patch.object(ttmod, "CANDLE_FIRST_S", 0.2), mock.patch.object(ttmod, "CANDLE_RETRY_S", 0):
            with self.assertRaises(ConnectorError):
                self.bars("/ES", silent=True)


class TastytradeQuirks(unittest.TestCase):
    def test_credentials_required(self):
        with self.assertRaisesRegex(ValueError, "client secret and refresh token"):
            TastytradeConnector({"client_secret": "", "refresh_token": "x"})

    def test_extra_requests_wait_for_a_connection(self):
        # Not a throwaway connection each, reloading the certificate bundle.
        c = TastytradeConnector({"client_secret": "s", "refresh_token": "r"})
        pool = c._http.get_adapter("https://api.tastyworks.com").poolmanager.connection_from_url(
            "https://api.tastyworks.com")
        self.assertTrue(pool.block)
        self.assertEqual(pool.pool.maxsize, ttmod.HTTP_POOL_SIZE)

    def test_logs_in_once_and_reuses_the_token(self):
        c, fake = tasty()
        c.quote("SPX")
        c.expirations("SPX")
        self.assertEqual(len(fake.logins), 1)
        self.assertEqual({a for _, _, a in fake.gets}, {"Bearer fake-access-1"})
        self.assertEqual(fake.logins[0]["grant_type"], "refresh_token")
        self.assertNotIn("client_id", fake.logins[0])

    def test_client_id_sent_when_set(self):
        c, fake = tasty(client_id="fake-id")
        c.quote("SPX")
        self.assertEqual(fake.logins[0]["client_id"], "fake-id")

    def test_expired_token_logs_in_again_once(self):
        c, fake = tasty("expire-once")
        self.assertEqual(c.quote("SPX")["last"], 5000.5)
        self.assertEqual(len(fake.logins), 2)
        self.assertEqual(fake.gets[-1][2], "Bearer fake-access-2")

    def test_a_rate_limit_pauses_and_tries_again(self):
        c, fake = tasty("limited-once")
        with mock.patch.object(ttmod, "RATE_LIMIT_WAITS_S", (0.05, 0.05, 0.05)):
            self.assertEqual(c.quote("SPX")["last"], 5000.5)
        self.assertEqual(len(fake.gets), 2)
        self.assertEqual(len(fake.logins), 1)   # a 429 isn't a reason to log in again

    def test_a_lasting_rate_limit_says_so_without_the_html(self):
        c, fake = tasty("limited")
        with mock.patch.object(ttmod, "RATE_LIMIT_WAITS_S", (0.01, 0.01, 0.01)):
            with self.assertRaisesRegex(ConnectorError, "rate limit") as cm:
                c.quote("SPX")
        self.assertNotIn("<", str(cm.exception))
        self.assertEqual(len(fake.gets), 4)

    def test_an_error_page_is_reported_by_its_title(self):
        c, fake = tasty()
        fake.get = lambda *a, **k: Response(502, "<html><head><title>502 Bad Gateway</title></head><body>x</body></html>")
        with self.assertRaises(ConnectorError) as cm:
            c.quote("SPX")
        self.assertIn("(502): 502 Bad Gateway", str(cm.exception))

    def test_refused_login_never_echoes_a_secret(self):
        c, _ = tasty("refuse-login")
        with self.assertRaises(ConnectorError) as cm:
            c.quote("SPX")
        self.assertNotIn(SECRET, str(cm.exception))
        self.assertIn("401", str(cm.exception))

    def test_quote_shape(self):
        c, _ = tasty()
        self.assertEqual(c.quote("SPX"), {"last": 5000.5, "close": None, "prevclose": 4990.0})

    def test_roots_and_expirations_cover_every_root(self):
        c, _ = tasty()
        self.assertEqual(c.option_roots("SPX"), ["SPXW", "SPX"])
        self.assertEqual(c.expirations("SPX"), [EXP, EXP2])

    def test_each_root_lists_its_own_expirations(self):
        c, _ = tasty()
        self.assertEqual(c.root_expirations("SPX"), {"SPXW": [EXP, EXP2], "SPX": [EXP]})

    def test_chain_is_compact_occ_from_every_root(self):
        c, _ = tasty()
        chain = c.chain("SPX", EXP)
        self.assertEqual({o["root"] for o in chain}, {"SPXW", "SPX"})
        self.assertIn("SPXW300102C05002500", {o["symbol"] for o in chain})
        self.assertTrue(all(" " not in o["symbol"] for o in chain))

    def test_chain_numbers(self):
        c, _ = tasty()
        by = {o["symbol"]: o for o in c.chain("SPX", EXP)}
        busy, quiet = by["SPXW300102C05000000"], by["SPXW300102C05010000"]
        self.assertEqual((busy["bid"], busy["ask"], busy["last"], busy["volume"], busy["open_interest"],
                          busy["vendor_gamma"], busy["vendor_iv"]), (1.1, 1.3, 1.2, 40, 900, 0.004, 0.18))
        self.assertEqual((quiet["bid"], quiet["ask"], quiet["last"], quiet["volume"], quiet["open_interest"],
                          quiet["vendor_gamma"]), (0, 0, None, 0, 0, None))

    def test_market_data_goes_in_batches_of_100(self):
        strikes = [4000.0 + 5 * k for k in range(130)]  # 130 x 2 rights x 2 roots = 520 contracts
        c, fake = tasty(strikes=strikes)
        chain = c.chain("SPX", EXP)
        self.assertEqual(len(chain), 520)
        self.assertEqual(sorted(fake.batches), [20, 100, 100, 100, 100, 100])
        self.assertTrue(all(o["open_interest"] == 900 for o in chain if o["strike"] != 5010.0))

    def test_an_unfunded_account_gets_the_contracts_without_prices(self):
        # A member's unfunded account, 2026-12-21: /market-data/by-type 403.
        c, _ = tasty(fail="unfunded")
        with self.assertRaises(QuotesRefused) as caught:
            c.chain("SPX", EXP)
        self.assertIn("funded accounts", str(caught.exception))
        self.assertIn("fake_unfunded", str(caught.exception))       # tastytrade's own words kept
        rows = caught.exception.rows
        self.assertEqual({o["root"] for o in rows}, {"SPXW", "SPX"})
        self.assertIn("SPXW300102C05000000", {o["symbol"] for o in rows})
        self.assertTrue(all(o["open_interest"] is None and o["bid"] == 0 for o in rows))
        with self.assertRaises(QuotesRefused) as futures:
            c.chain("/ES", EXP)
        self.assertTrue(futures.exception.rows)
        with self.assertRaises(QuotesRefused) as quote:             # a plain quote: no rows
            c.quote("SPX")
        self.assertIsNone(quote.exception.rows)

    def test_a_refusal_is_not_asked_again_for_a_while(self):
        # Asking again and again got the member's account 400 "too many attempts".
        strikes = [4000.0 + 5 * k for k in range(130)]                 # 6 batches of prices
        c, fake = tasty(fail="unfunded", strikes=strikes)
        for _ in range(3):
            with self.assertRaises(QuotesRefused):
                c.chain("SPX", EXP)
        with self.assertRaises(QuotesRefused):
            c.quote("SPX")
        asked = [p for p, _, _ in fake.gets if p.startswith("/market-data/")]
        self.assertLessEqual(len(asked), ttmod.MARKET_DATA_WORKERS)  # only those already under way
        with mock.patch("time.time", return_value=time.time() + ttmod.REFUSED_HOLD_S + 1):
            with self.assertRaises(QuotesRefused):
                c.quote("SPX")
        self.assertEqual(len([p for p, _, _ in fake.gets if p.startswith("/market-data/")]), len(asked) + 1)

    def test_nested_chain_is_fetched_once_per_window(self):
        c, fake = tasty()
        c.chain("SPX", EXP)
        c.chain("SPX", EXP2)
        c.expirations("SPX")
        self.assertEqual(sum(p == "/option-chains/SPX/nested" for p, _, _ in fake.gets), 1)

    def test_unknown_underlying_fails_cleanly(self):
        c, _ = tasty()
        with self.assertRaises(ConnectorError):
            c.option_roots("NOPE")


class PrevClose(unittest.TestCase):
    """A day summary that hasn't rolled: on Monday 2026-12-21 after the open
    tastytrade still said summary-date 2026-12-18 (Friday), prev-close
    Thursday's 376.03, close Friday's 393.33 (TSLA)."""

    Q = {"summary-date": "2026-12-18", "prev-close": "376.03", "prev-close-date": "2026-12-17",
         "close": "393.33", "last-mkt": "398.91"}

    def test_a_lagging_summary_uses_its_close(self):
        self.assertEqual(TastytradeConnector._prev_close(self.Q, "2026-12-21"), 393.33)

    def test_todays_summary_uses_prev_close(self):
        q = dict(self.Q, **{"summary-date": "2026-12-21", "close": "398.91", "prev-close": "393.33"})
        self.assertEqual(TastytradeConnector._prev_close(q, "2026-12-21"), 393.33)

    def test_no_summary_date_or_close_keeps_prev_close(self):
        self.assertEqual(TastytradeConnector._prev_close({"prev-close": "100.0"}, "2026-12-21"), 100.0)
        q = {"summary-date": "2026-12-18", "prev-close": "100.0"}
        self.assertEqual(TastytradeConnector._prev_close(q, "2026-12-21"), 100.0)

    def test_the_board_uses_it(self):
        c, fake = tasty()
        real = fake.get

        def lagging(url, params=None, **kw):
            res = real(url, params=params, **kw)
            if params and "equity" in params and "index" not in params:
                for q in res.json()["data"]["items"]:
                    q.update({"summary-date": "2000-01-03", "close": "101.0"})
            return res
        fake.get = lagging
        self.assertEqual(c.quote_board(["AAPL", "MSFT"])["AAPL"], {"last": 102.0, "prevclose": 101.0})


class TastytradeFutures(unittest.TestCase):
    """Options on futures, named as connectors/futures_options.py names them."""

    def test_roots_are_pm_weeklies_then_the_am_quarterly(self):
        c, _ = tasty()
        self.assertEqual(c.option_roots("/ES"), ["ESW", "ES"])
        self.assertEqual(c.root_expirations("/ES"), {"ESW": [EXP, EXP2], "ES": [EXP2]})
        self.assertEqual(c.expirations("/ES"), [EXP, EXP2])

    def test_contract_size_from_the_listing(self):
        c, _ = tasty()
        self.assertEqual(c.option_terms("/ES"), {"multiplier": 50.0, "futures": True})
        self.assertEqual(c.option_terms("SPX"), {"multiplier": 100.0, "futures": False})

    def test_chain_reports_occ_symbols_and_keeps_the_first_series_per_root(self):
        c, fake = tasty()
        chain = c.chain("/ES", EXP)
        # E1A's 4990 and 5000, then EW1's 5010 (its 5000 is E1A's, kept).
        self.assertEqual(sorted(o["symbol"] for o in chain), [
            "ESW300102C04990000", "ESW300102C05000000", "ESW300102C05010000",
            "ESW300102P04990000", "ESW300102P05000000", "ESW300102P05010000"])
        o = next(o for o in chain if o["symbol"] == "ESW300102C05000000")
        self.assertEqual((o["root"], o["strike"], o["right"], o["bid"], o["open_interest"]),
                         ("ESW", 5000.0, "call", 10.0, 300))
        asked = [p for p, params, _ in fake.gets if params and "future-option" in params]
        self.assertTrue(asked)
        self.assertEqual({r["root"] for r in c.chain("/ES", EXP2)}, {"ES", "ESW"})

    def test_quote_is_the_active_month(self):
        c, _ = tasty()
        self.assertEqual(c.quote("/ES"), {"last": 5001.25, "close": None, "prevclose": 4995.0})

    def test_a_future_without_options_fails_cleanly(self):
        c, _ = tasty()
        with self.assertRaises(ConnectorError):
            c.option_roots("/ZZ")

    def test_stream_carries_the_future_and_its_options(self):
        """The future subscribes as its active month, for Trade and its
        TimeAndSale (its whole tape, reported as `stock`); its options by
        the stream symbols the chain gave them, reported under OCC symbols."""
        frames = [
            [tas("./E1AF30C5000:XCME", price=10.25, size=3.0, bidPrice=10.0, askPrice=10.5)],
            [tas("/ESZ29:XCME", price=5001.25, size=4.0, bidPrice=5001.0, askPrice=5001.25)],
            [{"eventType": "Trade", "eventSymbol": "/ESZ29:XCME", "time": T + 2, "price": 5001.25}],
        ]
        dx = DXLinkPatch(frames=frames)
        c, _ = tasty()
        c.chain("/ES", EXP)

        async def go():
            with mock.patch("websockets.connect", dx.connect):
                stream = await c.open_stream()
                await stream.subscribe(["ESW300102C05000000"], ["/ES"])
                events = []
                with self.assertRaises(ConnectorError):
                    while True:
                        events.extend(await stream.recv())
                return events
        events = [e for e in asyncio.run(go()) if e["kind"] != "other"]
        self.assertEqual(events, [
            {"kind": "option", "symbol": "ESW300102C05000000", "ts_ms": T + 1, "price": 10.25, "size": 3,
             "bid": 10.0, "ask": 10.5, "exch": "C"},
            {"kind": "stock", "symbol": "/ES", "ts_ms": T + 1, "price": 5001.25, "size": 4,
             "bid": 5001.0, "ask": 5001.25, "exch": "C"},
            {"kind": "tick", "symbol": "/ES", "ts_ms": T + 2, "price": 5001.25},
        ])
        adds = {(x["symbol"], x["type"]) for m in dx.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION"
                for x in m.get("add", [])}
        self.assertEqual(adds, {("./E1AF30C5000:XCME", "TimeAndSale"), ("/ESZ29:XCME", "Trade"),
                                ("/ESZ29:XCME", "TimeAndSale")})
        self.assertTrue(c.streams_futures)


class Symbols(unittest.TestCase):
    def test_round_trip(self):
        for occ, st in (("SPXW261008C07555000", ".SPXW261008C7555"), ("SPY261008P00512500", ".SPY261008P512.5"),
                        ("NDXP261008P21012500", ".NDXP261008P21012.5"), ("QQQ261008C00748000", ".QQQ261008C748")):
            self.assertEqual(occ_to_streamer(occ), st)
            self.assertEqual(streamer_to_occ(st), occ)

    def test_junk(self):
        self.assertIsNone(occ_to_streamer("SPX"))
        self.assertIsNone(streamer_to_occ("SPY"))
        self.assertIsNone(streamer_to_occ(".NOTASYMBOL"))


class NasdaqCrosses(unittest.TestCase):
    """Prints as tastytrade sent them on NVDA, 2026-12-14 (tas_probe on Mint)."""

    def tas(self, cond, size, valid, sym="NVDA"):
        return {"eventType": "TimeAndSale", "eventSymbol": sym, "time": 1797258601534,
                "price": 127.37, "size": size, "bidPrice": 127.34, "askPrice": 127.39,
                "exchangeCode": "Q", "exchangeSaleConditions": cond, "validTick": valid,
                "type": "NEW"}

    def sizes(self, prints, under=None):
        under = under or {"NVDA": "NVDA"}
        return [e["size"] for d in prints for e in ttmod._events(d, under) if e["kind"] == "stock"]

    def test_the_cross_counts_once(self):
        prints = [self.tas("@  Q", 1957748.0, False),    # opening cross summary
                  self.tas("@O X", 60550.0, True),       # its pieces, round lots
                  self.tas("@O x", 7.0, False),          # and odd lots
                  self.tas("@  M", 14624737.0, False),   # closing cross summary
                  self.tas("@6 X", 683447.0, True),
                  self.tas("@6 x", 12.0, False)]
        self.assertEqual(self.sizes(prints), [1957748, 14624737])

    def test_other_prints_are_kept(self):
        prints = [self.tas(c, 100.0, v) for c, v in
                  [("@   ", True), ("@F  ", True), ("@  o", False), ("@4 o", False), ("@ TP", False),
                   ("@ TW", False), ("@7 V", False), ("@FTo", False)]]
        prints.append({k: v for k, v in self.tas("@   ", 100.0, True).items()
                       if k != "exchangeSaleConditions"})   # field missing: kept
        self.assertEqual(self.sizes(prints), [100] * 9)

    def test_futures_ignore_conditions(self):
        d = self.tas("@O X", 3.0, True, sym="/ESZ26:XCME")
        self.assertEqual(self.sizes([d], {"/ESZ26:XCME": "/ES"}), [3])

    def test_the_field_is_requested(self):
        self.assertIn("exchangeSaleConditions", ttmod._TAS_FIELDS)

    def test_a_prints_conditions_ride_on_its_event_raw(self):
        under = {"NVDA": "NVDA"}
        [ev] = [e for e in ttmod._events(self.tas("@ TW", 127_072.0, False), under) if e["kind"] == "stock"]
        self.assertEqual(ev["cond"], "@ TW")
        [ev] = [e for e in ttmod._events(self.tas("    ", 100.0, True), under) if e["kind"] == "stock"]
        self.assertEqual(ev["cond"], "    ")                      # a regular sale, spaces kept
        bare = {k: v for k, v in self.tas("@   ", 100.0, True).items() if k != "exchangeSaleConditions"}
        [ev] = [e for e in ttmod._events(bare, under) if e["kind"] == "stock"]
        self.assertNotIn("cond", ev)                              # none sent: no key


class TastytradeStream(unittest.TestCase):
    def run_stream(self, options=(OPT_C, OPT_P), underlyings=("SPX", "SPY"), resubscribe=None, conn=None):
        patch = DXLinkPatch()
        c, http = conn or tasty()

        async def go():
            with mock.patch("websockets.connect", patch.connect):
                stream = await c.open_stream()
                await stream.subscribe(list(options), list(underlyings))
                if resubscribe:
                    await stream.subscribe(*resubscribe)
                events = []
                with self.assertRaises(ConnectorError):
                    while True:
                        events.extend(await stream.recv())
                await stream.close()
                return events
        return asyncio.run(go()), patch, http

    def test_events(self):
        events, _, _ = self.run_stream()
        self.assertEqual(events, EXPECTED)

    def test_handshake_order(self):
        _, patch, _ = self.run_stream()
        types = [m["type"] for m in patch.servers[0].sent]
        self.assertEqual(types[:5], ["SETUP", "AUTH", "CHANNEL_REQUEST", "FEED_SETUP", "FEED_SUBSCRIPTION"])
        self.assertEqual(patch.servers[0].sent[1]["token"], "fake-dx-1")
        self.assertEqual(patch.urls, ["wss://fake.invalid/realtime"])  # the URL from the token, not a constant
        setup = patch.servers[0].sent[3]
        self.assertEqual(setup["acceptDataFormat"], "FULL")

    def test_answers_keepalives(self):
        _, patch, _ = self.run_stream()
        self.assertIn({"type": "KEEPALIVE", "channel": 0}, patch.servers[0].sent)

    def test_sends_its_own_keepalive_when_due(self):
        with mock.patch.object(ttmod, "KEEPALIVE_S", 0):
            _, patch, _ = self.run_stream()
        self.assertGreaterEqual(sum(m["type"] == "KEEPALIVE" for m in patch.servers[0].sent), 3)

    def test_subscribes_options_by_streamer_symbol_and_underlyings_by_trade(self):
        _, patch, _ = self.run_stream()
        adds = [x for m in patch.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION" for x in m.get("add", [])]
        self.assertEqual(sorted((x["symbol"], x["type"]) for x in adds), sorted([
            (".SPXW300102C5000", "TimeAndSale"), (".SPY300102P512.5", "TimeAndSale"),
            ("SPX", "Trade"), ("SPY", "Trade"), ("SPX", "TimeAndSale"), ("SPY", "TimeAndSale")]))

    def test_resubscribe_sends_only_the_difference(self):
        _, patch, _ = self.run_stream(resubscribe=([OPT_C, "SPXW300102P05000000"], ["SPX"]))
        subs = [m for m in patch.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION"][1:]  # after the first
        removed = sorted(x["symbol"] for m in subs for x in m.get("remove", []))
        added = sorted(x["symbol"] for m in subs for x in m.get("add", []))
        self.assertEqual(removed, [".SPY300102P512.5", "SPY", "SPY"])   # its Trade and TimeAndSale
        self.assertEqual(added, [".SPXW300102P5000"])

    def test_large_subscriptions_are_chunked(self):
        opts = [f"SPXW300102C{4000000 + 5000 * k:08d}" for k in range(1000)]
        _, patch, _ = self.run_stream(options=opts, underlyings=["SPX"])
        frames = [m for m in patch.servers[0].sent if m["type"] == "FEED_SUBSCRIPTION"]
        self.assertTrue(all(len(m["add"]) <= 400 for m in frames))
        self.assertEqual(sum(len(m["add"]) for m in frames), 1002)   # SPX's Trade and TimeAndSale

    def test_a_reconnect_reuses_the_stream_token(self):
        # Good ~24 h: not fetched again for every connection (2026-11-09).
        conn = tasty()
        self.run_stream(conn=conn)
        _, patch, http = self.run_stream(conn=conn)
        self.assertEqual(patch.servers[0].sent[1]["token"], "fake-dx-1")
        self.assertEqual(sum(p == "/api-quote-tokens" for p, _, _ in http.gets), 1)

    def test_a_refused_stream_token_is_fetched_again(self):
        conn = tasty()
        refused = mock.AsyncMock(side_effect=ConnectorError("tastytrade stream: unauthorized"))
        with mock.patch.object(ttmod._TastytradeStream, "_handshake", refused),                 mock.patch("websockets.connect", DXLinkPatch().connect):
            with self.assertRaises(ConnectorError):
                asyncio.run(conn[0].open_stream())
        _, _, http = self.run_stream(conn=conn)
        self.assertEqual(sum(p == "/api-quote-tokens" for p, _, _ in http.gets), 2)

    def test_an_old_stream_token_is_fetched_again(self):
        conn = tasty()
        self.run_stream(conn=conn)
        later = time.time() + ttmod.QUOTE_TOKEN_KEEP_S + 1
        with mock.patch.object(ttmod.time, "time", lambda: later):
            _, _, http = self.run_stream(conn=conn)
        self.assertEqual(sum(p == "/api-quote-tokens" for p, _, _ in http.gets), 2)

    def test_recorder_streams(self):
        c, _ = tasty()
        self.assertEqual((c.recorder_streams, ttmod.STREAM_MAX_SYMBOLS), (2, 8_000))
        settings = {"client_secret": SECRET, "refresh_token": "x"}
        self.assertEqual(TastytradeConnector({**settings, "recorder_streams": "3"}).recorder_streams, 3)
        with self.assertRaises(ValueError):
            TastytradeConnector({**settings, "recorder_streams": "4"})

    def test_stream_fits_the_symbol_cap(self):
        c, _ = tasty()
        self.assertTrue(c.stream_fits(["x"] * ttmod.STREAM_MAX_SYMBOLS))
        self.assertFalse(c.stream_fits(["x"] * (ttmod.STREAM_MAX_SYMBOLS + 1)))

    def test_connect_refused(self):
        c, _ = tasty()

        async def refuse(url, **kw):
            raise OSError("fake: refused")
        with mock.patch("websockets.connect", refuse):
            with self.assertRaises(ConnectorError):
                asyncio.run(c.open_stream())


if __name__ == "__main__":
    unittest.main()
