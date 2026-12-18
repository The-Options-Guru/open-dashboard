"""The Schwab connector against a fake Schwab API: the shared contract plus
Schwab's own quirks and its browser login (connectors/schwab.py's header
lists them).

Every number here is made up. Real responses in the repo would be
redistribution (ROADMAP.md, boundary 1).
"""

import base64
import json
import re
import time
import unittest
from datetime import date, datetime
from unittest import mock
from urllib.parse import parse_qs, urlparse

import requests

from connectors import schwab
from connectors.base import ConnectorError
from connectors.futures_options import FUTURES_OPTIONS, candidate_expirations
from connectors.schwab import QUOTE_BATCH, REFRESH_TOKEN_LIFE_S, SchwabConnector
from core.sessions import ET, now_et, session_date_of
from tests.contract import CHAIN_KEYS, OCC, ConnectorContract

LOGIN = json.dumps({"refresh_token": "refresh-1", "issued": int(time.time())})
SETTINGS = {"app_key": "key-1", "app_secret": "secret-1", "callback_url": "https://127.0.0.1",
            "login": LOGIN}


def _ms(day, hhmm):
    return int(datetime.fromisoformat(f"2030-01-0{day}T{hhmm}").replace(tzinfo=ET).timestamp() * 1000)


def _contract(root, strike, right, **over):
    o = {"putCall": right.upper(), "symbol": f"{root:<6}300102{right[0].upper()}{int(strike * 1000):08d}",
         "optionRoot": root, "strikePrice": strike, "bid": 1.1, "ask": 1.3, "last": 1.2,
         "totalVolume": 40, "openInterest": 900, "gamma": 0.004, "volatility": 18.0,
         "nonStandard": False}
    o.update(over)
    return o


def _side(right):
    strikes = {}
    for root in ("SPXW", "SPX"):
        for k in (4990.0, 5000.0, 5010.0):
            strikes.setdefault(f"{k}", []).append(_contract(root, k, right))
    # Quiet and odd ones: placeholders for undefined greeks, and an adjusted contract.
    strikes["5020.0"] = [_contract("SPXW", 5020.0, right, gamma=-999.0, volatility=-999.0,
                                   last=None, totalVolume=None, openInterest=None),
                         _contract("SPXW1", 5020.0, right, nonStandard=True)]
    return {"2030-01-02:5": strikes, "2030-01-03:6": {"5000.0": [_contract("SPXW", 5000.0, right)]}}


def _fop_listing() -> tuple[dict, str]:
    """A made-up /ES options listing near today: {series code: the date its
    contracts say they expire}. The first three dates a series might expire
    on are listed; the fourth's code answers too, but for another date (as
    an expired or moved series would), so it must not count. Also the code
    that must not count."""
    today = date.fromisoformat(session_date_of(now_et(), futures=True))
    spec = FUTURES_OPTIONS["/ES"]
    listed = {}
    dates = [d for d in candidate_expirations(today) if spec.series(date.fromisoformat(d))]
    for exp in dates[:3]:
        listed[spec.series(date.fromisoformat(exp))[0][1]] = exp
    stale = spec.series(date.fromisoformat(dates[3]))[0][1]
    listed[stale] = "2001-01-02"
    return listed, stale


FOP_LISTED, FOP_STALE = _fop_listing()
FOP_STRIKES = [4900.0 + 25 * i for i in range(9)]       # 4900..5100
_FOP_RE = re.compile(r"^\./([A-Z0-9]+)([CP])(\d+(?:\.\d+)?)$")


def _fop_item(sym):
    """A futures option's /quotes item, or None if it isn't listed."""
    m = _FOP_RE.match(sym)
    if not m or m[1] not in FOP_LISTED or float(m[3]) not in FOP_STRIKES:
        return None
    expires = datetime.fromisoformat(FOP_LISTED[m[1]]).replace(tzinfo=ET).timestamp() * 1000
    return {"assetMainType": "FUTURE_OPTION", "symbol": sym,
            "quote": {"bidPrice": 4.5, "askPrice": 5.0, "lastPrice": 4.75, "totalVolume": 12,
                      "openInterest": 300},
            "reference": {"contractType": m[2], "multiplier": 50.0, "underlying": "/ESH30",
                          "strikePrice": float(m[3]), "expirationDate": int(expires)}}


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.ok = 200 <= status < 300
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not JSON")
        return self._body


class FakeSchwab:
    """Stands in for requests.Session: GETs to market data, POSTs to the
    token endpoint only. Anything else fails the test."""

    def __init__(self, fail=None):
        self.fail = fail          # None | "http" | "network"
        self.headers = {}
        self.gets, self.posts = [], []
        self.refresh_refused = False
        self.unauthorized_once = False
        self.retry_after = {}     # a 429's headers

    def post(self, url, data=None, headers=None, timeout=None):
        assert url == "https://api.schwabapi.com/v1/oauth/token", url
        self.posts.append((dict(data), headers))
        if self.fail == "network":
            raise requests.ConnectionError("down")
        auth = base64.b64decode(headers["Authorization"].split()[1]).decode()
        if auth != "key-1:secret-1":
            return Response(401, {"error": "invalid_client"})
        if data["grant_type"] == "authorization_code":
            if data["code"] != "C0.good@":
                return Response(400, {"error": "invalid_grant"})
            return Response(200, {"access_token": "access-new", "refresh_token": "refresh-new",
                                  "expires_in": 1800})
        if self.refresh_refused or data["refresh_token"] not in ("refresh-1", "refresh-new"):
            return Response(400, {"error": "refresh_token_authentication_error"})
        return Response(200, {"access_token": f"access-{len(self.posts)}",
                              "refresh_token": data["refresh_token"], "expires_in": 1800})

    def get(self, url, params=None, headers=None, timeout=None):
        prefix = "https://api.schwabapi.com/marketdata/v1"
        assert url.startswith(prefix), url
        path = url[len(prefix):]
        self.gets.append((path, dict(params or {}), headers["Authorization"]))
        if self.fail == "network":
            raise requests.ConnectionError("down")
        if self.fail == "http":
            return Response(500, "boom")
        if self.fail == "429":
            r = Response(429, {"errors": [{"title": "Too Many Requests"}]})
            r.headers = self.retry_after
            return r
        if self.unauthorized_once:
            self.unauthorized_once = False
            return Response(401, {"errors": [{"title": "Unauthorized"}]})
        p = params or {}
        if path == "/quotes" and (p["symbols"].startswith("./") or "," in p["symbols"]):
            syms = p["symbols"].split(",")
            assert len(syms) <= QUOTE_BATCH, len(syms)
            out = {s: _fop_item(s) if s.startswith("./") else None if s == "NOPE" else
                   {"symbol": s, "quote": {"lastPrice": 103.0, "closePrice": 100.0},
                    "regular": {"regularMarketLastPrice": 102.0}} for s in syms}
            bad = [s for s, v in out.items() if v is None]
            out = {s: v for s, v in out.items() if v is not None}
            if bad:
                out["errors"] = {"invalidSymbols": bad}
            return Response(200, out)
        if path == "/quotes":
            sym = p["symbols"]
            if sym == "NOPE":
                return Response(200, {"errors": {"invalidSymbols": ["NOPE"]}})
            if sym == "/ES":   # answered as the front month
                return Response(200, {"/ESH30": {"symbol": "/ESH30", "quote": {"lastPrice": 5010.25,
                                                                               "closePrice": 5000.0}}})
            item = {"symbol": sym, "quote": {"lastPrice": 5001.5, "closePrice": 4990.0}}
            if not sym.startswith("$"):
                item["regular"] = {"regularMarketLastPrice": 5001.0}
            return Response(200, {sym: item})
        if path == "/expirationchain":
            return Response(200, {"expirationList": [
                {"expirationDate": "2030-01-02", "optionRoots": "SPXW"},
                {"expirationDate": "2030-01-03", "optionRoots": "SPXW"},
                {"expirationDate": "2030-01-17", "optionRoots": "SPX, SPXW"},
            ]})
        if path == "/chains":
            if p["fromDate"] not in ("2030-01-02", "2030-01-03", "2030-01-17"):
                return Response(200, {"status": "FAILED", "callExpDateMap": {}, "putExpDateMap": {}})
            return Response(200, {"status": "SUCCESS", "callExpDateMap": _side("call"),
                                  "putExpDateMap": _side("put")})
        if path == "/pricehistory":
            candles = [{"datetime": _ms(day, t), "open": 5000.0, "high": 5002.0, "low": 4998.0,
                        "close": 5001.0, "volume": 0}
                       for day in (3, 2) for t in ("09:30", "09:35", "15:55", "16:00", "16:05")]
            return Response(200, {"symbol": p["symbol"], "candles": candles, "empty": False})
        raise AssertionError(f"unexpected GET {path}")


def connector(fake=None, **over):
    c = SchwabConnector({**SETTINGS, **over})
    c._http = fake or FakeSchwab()
    return c


class SchwabContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector(FakeSchwab(fail="http"))


class RateLimit(unittest.TestCase):
    def test_a_429_pauses_every_call_for_a_minute(self):
        fake = FakeSchwab(fail="429")
        c = connector(fake)
        with self.assertRaisesRegex(ConnectorError, r"over the rate limit \(120 calls a minute\); pausing for 60s"):
            c.quote("SPY")
        asked = len(fake.gets)
        fake.fail = None
        with self.assertRaisesRegex(ConnectorError, "skipped: over the rate limit .* asking again in"):
            c.expirations("SPY")
        self.assertEqual(len(fake.gets), asked, "nothing asked while paused")
        c._blocked_until = 0.0     # a minute later
        self.assertIsNotNone(c.quote("SPY")["last"], "asked again once the pause is over")

    def test_retry_after_is_honoured_within_reason(self):
        fake = FakeSchwab(fail="429")
        fake.retry_after = {"Retry-After": "12"}
        with self.assertRaisesRegex(ConnectorError, "pausing for 12s"):
            connector(fake).quote("SPY")
        fake.retry_after = {"Retry-After": "86400"}
        with self.assertRaisesRegex(ConnectorError, "pausing for 300s"):
            connector(fake).quote("SPY")


class Symbols(unittest.TestCase):
    def test_indices_get_a_dollar_and_shares_dont(self):
        fake = FakeSchwab()
        c = connector(fake)
        c.quote("SPX")
        c.quote("SPY")
        self.assertEqual([g[1]["symbols"] for g in fake.gets], ["$SPX", "SPY"])

    def test_index_quote_has_no_regular_session_price(self):
        self.assertEqual(connector().quote("SPX"), {"last": 5001.5, "close": None, "prevclose": 4990.0})

    def test_a_future_is_quoted_as_its_front_month(self):
        self.assertEqual(connector().quote("/ES"), {"last": 5010.25, "close": None, "prevclose": 5000.0})

    def test_unknown_symbol_fails_cleanly(self):
        with self.assertRaises(ConnectorError):
            connector().quote("NOPE")

    def test_futures_have_cash_session_bars(self):
        fake = FakeSchwab()
        bars = connector(fake).bars("/ES", 5)
        self.assertEqual(fake.gets[-1][1]["symbol"], "/ES")
        self.assertTrue(bars and all("09:30" <= b["t"][11:16] < "16:00" for b in bars))
        self.assertEqual(fake.gets[-1][1]["needExtendedHoursData"], "false")

    def test_extended_hours_bars(self):
        fake = FakeSchwab()
        bars = connector(fake).bars("SPY", 5, extended=True)
        self.assertEqual(fake.gets[-1][1]["needExtendedHoursData"], "true")
        self.assertIn("16:05", {b["t"][11:16] for b in bars})


class FuturesOptions(unittest.TestCase):
    """Options on /ES: no chain to ask for, so contracts are quoted by CME's
    names and kept when they answer (connectors/schwab.py's docstring)."""

    def listed_dates(self):
        return sorted(d for c, d in FOP_LISTED.items() if c != FOP_STALE)

    def test_expirations_are_the_series_that_answer_for_their_own_date(self):
        c = connector()
        self.assertEqual(c.expirations("/ES"), self.listed_dates())
        self.assertEqual(c.option_roots("/ES"), ["ESW"])
        self.assertEqual(c.root_expirations("/ES"), {"ESW": self.listed_dates()})

    def test_terms_are_the_futures(self):
        self.assertEqual(connector().option_terms("/ES"), {"multiplier": 50.0, "futures": True})
        self.assertEqual(connector().option_terms("SPX"), {"multiplier": 100.0, "futures": False})

    def test_chain_has_every_listed_strike_both_ways_in_the_shared_shape(self):
        exp = self.listed_dates()[0]
        chain = connector().chain("/ES", exp)
        self.assertEqual(sorted({o["strike"] for o in chain}), FOP_STRIKES)
        self.assertEqual(len(chain), 2 * len(FOP_STRIKES))
        for o in chain:
            self.assertEqual(set(o), CHAIN_KEYS)
            m = OCC.match(o["symbol"])
            self.assertTrue(m, o["symbol"])
            self.assertEqual((m[1], o["root"], o["expiration"]), ("ESW", "ESW", exp))
            self.assertEqual(int(m[6]) / 1000, o["strike"])
            self.assertEqual((o["bid"], o["ask"], o["volume"], o["open_interest"]), (4.5, 5.0, 12, 300))
            self.assertIsNone(o["vendor_gamma"])

    def test_only_the_nearest_strikes_are_kept(self):
        with mock.patch.object(schwab, "FOP_STRIKES", 3):
            chain = connector().chain("/ES", self.listed_dates()[0])
        self.assertEqual(sorted({o["strike"] for o in chain}), [4975.0, 5000.0, 5025.0])

    def test_a_refresh_is_one_quote_call(self):
        fake = FakeSchwab()
        c = connector(fake)
        exp = self.listed_dates()[0]
        c.chain("/ES", exp)
        fake.gets.clear()
        c.chain("/ES", exp)
        self.assertEqual([g[0] for g in fake.gets], ["/quotes"])

    def test_unlisted_expiration_is_empty(self):
        self.assertEqual(connector().chain("/ES", "1999-01-15"), [])

    def test_a_future_without_known_options_says_so(self):
        with self.assertRaisesRegex(ConnectorError, "aren't known"):
            connector().expirations("/CL")

    def test_failures_are_clean(self):
        c = connector(FakeSchwab(fail="http"))
        for call in (lambda: c.expirations("/ES"), lambda: c.chain("/ES", "2030-01-02")):
            with self.assertRaises(ConnectorError):
                call()


class Chains(unittest.TestCase):
    def test_symbols_are_compact_and_only_the_asked_expiration(self):
        chain = connector().chain("SPX", "2030-01-02")
        self.assertTrue(all(" " not in o["symbol"] for o in chain))
        self.assertEqual({o["expiration"] for o in chain}, {"2030-01-02"})

    def test_adjusted_contracts_are_left_out(self):
        self.assertNotIn("SPXW1", {o["root"] for o in connector().chain("SPX", "2030-01-02")})

    def test_iv_is_a_fraction_and_placeholders_are_none(self):
        chain = connector().chain("SPX", "2030-01-02")
        normal = next(o for o in chain if o["strike"] == 5000.0)
        self.assertAlmostEqual(normal["vendor_iv"], 0.18)
        quiet = next(o for o in chain if o["strike"] == 5020.0)
        self.assertEqual((quiet["vendor_gamma"], quiet["vendor_iv"], quiet["volume"],
                          quiet["open_interest"]), (None, None, 0, 0))

    def test_roots_and_their_expirations(self):
        c = connector()
        self.assertEqual(c.option_roots("SPX"), ["SPXW", "SPX"])
        self.assertEqual(c.root_expirations("SPX"),
                         {"SPXW": ["2030-01-02", "2030-01-03", "2030-01-17"], "SPX": ["2030-01-17"]})


class BarsTest(unittest.TestCase):
    def test_eastern_wall_clock_regular_session_oldest_first(self):
        bars = connector().bars("SPX", 5)
        self.assertEqual([b["t"][5:16] for b in bars],
                         ["01-02T09:30", "01-02T09:35", "01-02T15:55",
                          "01-03T09:30", "01-03T09:35", "01-03T15:55"])


    def test_daily_bars_are_dated_and_keep_every_candle(self):
        fake = FakeSchwab()
        bars = connector(fake).bars("SPX", 30, "daily")
        sent = fake.gets[-1][1]
        self.assertEqual((sent["periodType"], sent["frequencyType"], sent["frequency"]), ("year", "daily", 1))
        self.assertTrue(all(b["t"].endswith("T00:00:00") for b in bars))

    def test_minute_sizes_go_as_frequency(self):
        fake = FakeSchwab()
        connector(fake).bars("SPX", 5, "15min")
        self.assertEqual(fake.gets[-1][1]["frequency"], 15)


class Login(unittest.TestCase):
    def test_login_url_asks_for_the_app_and_callback(self):
        url = urlparse(connector().login_url("st-1"))
        q = parse_qs(url.query)
        self.assertEqual(url.netloc + url.path, "api.schwabapi.com/v1/oauth/authorize")
        self.assertEqual((q["client_id"], q["redirect_uri"], q["state"]),
                         (["key-1"], ["https://127.0.0.1"], ["st-1"]))

    def test_pasted_address_is_traded_for_a_login_to_keep(self):
        fake = FakeSchwab()
        c = connector(fake, login="")
        value = c.finish_login("https://127.0.0.1/?code=C0.good%40&session=abc&state=st-1", "st-1")
        kept = json.loads(value)
        self.assertEqual(kept["refresh_token"], "refresh-new")
        self.assertEqual(fake.posts[0][0], {"grant_type": "authorization_code", "code": "C0.good@",
                                            "redirect_uri": "https://127.0.0.1"})
        self.assertAlmostEqual(SchwabConnector.login_expires(value),
                               time.time() + REFRESH_TOKEN_LIFE_S, delta=5)
        # And it works straight away, with the access token that came with it.
        c.quote("SPY")
        self.assertEqual(fake.gets[-1][2], "Bearer access-new")

    def test_an_address_without_a_code_is_explained(self):
        with self.assertRaisesRegex(ValueError, "no login code"):
            connector().finish_login("https://127.0.0.1/", "st-1")

    def test_an_address_from_another_login_is_refused(self):
        with self.assertRaisesRegex(ValueError, "earlier login"):
            connector().finish_login("https://127.0.0.1/?code=C0.good%40&state=old", "st-1")

    def test_a_stale_code_says_to_be_quick(self):
        with self.assertRaisesRegex(ConnectorError, "30 seconds"):
            connector(login="").finish_login("https://127.0.0.1/?code=C0.stale%40", "")

    def test_not_logged_in_says_so_but_still_builds(self):
        c = connector(login="")
        self.assertIsNone(SchwabConnector.login_expires(""))
        with self.assertRaisesRegex(ConnectorError, "Not logged in"):
            c.quote("SPY")

    def test_a_week_old_login_says_to_log_in_again_without_calling(self):
        fake = FakeSchwab()
        old = json.dumps({"refresh_token": "refresh-1", "issued": int(time.time()) - REFRESH_TOKEN_LIFE_S - 1})
        with self.assertRaisesRegex(ConnectorError, "log in again"):
            connector(fake, login=old).quote("SPY")
        self.assertEqual(fake.posts, [])

    def test_a_refused_refresh_says_to_log_in_again(self):
        fake = FakeSchwab()
        fake.refresh_refused = True
        with self.assertRaisesRegex(ConnectorError, "Log in again"):
            connector(fake).quote("SPY")

    def test_access_token_is_reused_until_it_runs_out(self):
        fake = FakeSchwab()
        c = connector(fake)
        c.quote("SPY")
        c.quote("QQQ")
        self.assertEqual(len(fake.posts), 1)
        c._access = (c._access[0], time.time() + 30)    # inside the margin
        c.quote("IWM")
        self.assertEqual(len(fake.posts), 2)

    def test_a_401_gets_a_fresh_token_once(self):
        fake = FakeSchwab()
        c = connector(fake)
        c.quote("SPY")
        fake.unauthorized_once = True
        c._cache.clear()
        c.quote("SPY")
        self.assertEqual(len(fake.posts), 2)

    def test_app_key_and_secret_are_required(self):
        with self.assertRaisesRegex(ValueError, "App Key"):
            SchwabConnector({**SETTINGS, "app_secret": ""})


if __name__ == "__main__":
    unittest.main()
