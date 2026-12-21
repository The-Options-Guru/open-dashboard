"""The Chain tab (modules/chain/), the example module: its route against a
fake connection with made-up contracts.

    python -m unittest discover -s tests -t .
"""

import json
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from starlette.requests import Request

from core.blackscholes import bs_delta, bs_price
from core.gex import ET, years_to_expiry

from connectors import ConnectorError, Connections, NotConnected
from server.modules import ModuleContext, _load_router, discover

ROOT = Path(__file__).resolve().parent.parent
EXP = "2030-01-18"


def contract(root, strike, right, bid=1.0):
    return {"symbol": f"{root}300118{right[0].upper()}{int(strike * 1000):08d}", "root": root,
            "expiration": EXP, "strike": strike, "right": right, "bid": bid, "ask": bid + 0.1,
            "last": None, "volume": 3, "open_interest": 40, "vendor_gamma": None, "vendor_iv": 0.2}


class FakeChains:
    name = title = "fake"

    def __init__(self, caps=("option_chains", "quotes"), fail=False):
        self.caps, self.fail, self.calls = list(caps), fail, 0
        self.contracts = [contract("XYZW", 105.0, "put"), contract("XYZW", 95.0, "call"),
                          contract("XYZW", 95.0, "put"), contract("XYZW", 100.0, "call"),
                          contract("XYZ", 100.0, "call", bid=9.0)]

    def capabilities(self):
        return self.caps

    def chain(self, symbol, expiration):
        self.calls += 1
        if self.fail:
            raise ConnectorError("timed out")
        return self.contracts

    def quote(self, symbol):
        if self.fail:
            raise ConnectorError("timed out")
        return {"last": None, "close": 101.5, "prevclose": 100.0}


def request(query):
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [],
                    "query_string": query.encode()})


def chain_route(conns, store=None, **dashboard):
    m = next(m for m in discover(ROOT / "modules") if m.name == "chain")
    router = _load_router(m, ModuleContext(conns, store, {}, {"default_symbol": "XYZ", **dashboard}))
    return next(r.endpoint for r in router.routes if r.path == "/chain")


def body(res):
    return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)


Q = f"symbol=XYZ&root=XYZW&expiration={EXP}"


class ChainRoute(unittest.TestCase):
    def test_module_toml(self):
        m = next(m for m in discover(ROOT / "modules") if m.name == "chain")
        self.assertEqual((m.error, m.requires, m.optional), ("", ["option_chains"], ["quotes"]))

    def test_calls_and_puts_side_by_side_for_one_root(self):
        fake = FakeChains()
        status, res = body(chain_route(Connections({"a": fake}, {"option_chains": "a", "quotes": "a"}))(request(Q)))
        self.assertEqual(status, 200)
        self.assertEqual((res["source"], res["spot"], res["root"]), ("a", 101.5, "XYZW"))   # close when no last
        self.assertEqual([r["strike"] for r in res["strikes"]], [95.0, 100.0, 105.0])
        s95, s100, s105 = res["strikes"]
        self.assertEqual((s95["call"]["bid"], s95["put"]["oi"], s95["call"]["iv"]), (1.0, 40, 0.2))
        self.assertIsNone(s100["put"])
        self.assertIsNone(s105["call"])
        self.assertEqual(s100["call"]["bid"], 1.0)   # XYZW's, not the XYZ root's 9.0

    def test_iv_is_solved_where_the_vendor_sends_none(self):
        # Priced by the model at 25% vol, two weeks out, around spot 100; at a
        # 0% rate, so the parity forward the solve starts from is exactly 100.
        now = datetime(2030, 1, 4, 16, 0, tzinfo=ET)
        t = years_to_expiry(EXP, now)
        fake = FakeChains()
        fake.contracts = []
        for k in (95.0, 100.0, 105.0):
            for right in ("call", "put"):
                c = contract("XYZW", k, right)
                c["bid"] = c["ask"] = bs_price(100.0, k, t, 0.0, 0.25, right)
                c["vendor_iv"] = None
                fake.contracts.append(c)
        fake.contracts[0]["vendor_iv"] = 0.33   # the vendor's own wins where it has one
        with mock.patch("core.sessions.now_et", lambda: now):   # the route binds it when loaded
            route = chain_route(Connections({"a": fake}, {"option_chains": "a"}), risk_free_rate=0.0)
            _, res = body(route(request(Q)))
        ivs = [side["iv"] for row in res["strikes"] for side in (row["call"], row["put"])]
        self.assertEqual(ivs[0], 0.33)
        for iv in ivs[1:]:
            self.assertAlmostEqual(iv, 0.25, places=4)

    def test_greeks_16_delta_strikes_and_the_expected_move(self):
        # Every strike from 70 to 130 priced at 25% vol two weeks out, at a 0%
        # rate around 100: the greeks are the model's at that IV.
        now = datetime(2030, 1, 4, 16, 0, tzinfo=ET)
        t = years_to_expiry(EXP, now)
        fake = FakeChains()
        fake.contracts = []
        for k in range(70, 131, 1):
            for right in ("call", "put"):
                c = contract("XYZW", float(k), right)
                c["bid"] = c["ask"] = bs_price(100.0, k, t, 0.0, 0.25, right)
                c["vendor_iv"] = 0.25
                fake.contracts.append(c)
        with mock.patch("core.sessions.now_et", lambda: now):
            route = chain_route(Connections({"a": fake}, {"option_chains": "a"}), risk_free_rate=0.0)
            _, res = body(route(request(Q)))
        self.assertAlmostEqual(res["forward"], 100.0, places=6)
        s100 = next(r for r in res["strikes"] if r["strike"] == 100.0)
        self.assertAlmostEqual(s100["call"]["delta"], bs_delta(100.0, 100.0, t, 0.0, 0.25, "call"), places=6)
        self.assertAlmostEqual(s100["call"]["delta"] - s100["put"]["delta"], 1.0, places=6)
        self.assertGreater(s100["call"]["gamma"], 0)
        self.assertLess(s100["put"]["theta"], 0)
        self.assertAlmostEqual(s100["call"]["vega"], s100["put"]["vega"], places=9)
        # 16 delta sits about one standard deviation out: 100 x 25% x sqrt(t), about 4.8.
        sd = 100.0 * 0.25 * t ** 0.5
        def nearest(side, aim):
            return min(res["strikes"], key=lambda r: abs(r[side]["delta"] - aim))["strike"]
        self.assertEqual(res["sd16"], {"call": nearest("call", 0.16), "put": nearest("put", -0.16)})
        self.assertEqual(res["sd2"], {"call": nearest("call", 0.025), "put": nearest("put", -0.025)})
        self.assertGreater(res["sd2"]["call"], res["sd16"]["call"])
        self.assertLess(res["sd2"]["put"], res["sd16"]["put"])
        self.assertLess(abs(res["sd16"]["call"] - (100 + sd)), 1.5)
        self.assertLess(abs(res["sd16"]["put"] - (100 - sd)), 1.5)
        move = res["move"]
        self.assertEqual(move["strike"], 100.0)
        self.assertAlmostEqual(move["ivMove"], sd, places=3)
        self.assertAlmostEqual(move["straddle"], 2 * bs_price(100.0, 100.0, t, 0.0, 0.25, "call"), places=6)

    def test_a_side_without_an_iv_has_no_greeks(self):
        fake = FakeChains()
        for c in fake.contracts:
            c["vendor_iv"], c["bid"], c["ask"] = None, None, None   # no IV and no mid to solve one
        _, res = body(chain_route(Connections({"a": fake}, {"option_chains": "a"}))(request(Q)))
        side = res["strikes"][0]["call"]
        self.assertEqual([side[k] for k in ("delta", "gamma", "theta", "vega")], [None] * 4)
        self.assertEqual(res["sd16"], {"call": None, "put": None})
        self.assertEqual(res["sd2"], {"call": None, "put": None})
        self.assertIsNone(res["move"])

    def test_spot_is_optional(self):
        fake = FakeChains(caps=["option_chains"])
        status, res = body(chain_route(Connections({"a": fake}, {"option_chains": "a"}))(request(Q)))
        self.assertEqual((status, res["spot"], len(res["strikes"])), (200, None, 3))

    def test_a_failing_quote_still_gives_the_chain(self):
        good, bad = FakeChains(), FakeChains(fail=True)
        conns = Connections({"a": good, "b": bad}, {"option_chains": "a", "quotes": "b"})
        status, res = body(chain_route(conns)(request(Q)))
        self.assertEqual((status, res["spot"], len(res["strikes"])), (200, None, 3))

    def test_provider_failure_is_a_502_not_a_crash(self):
        conns = Connections({"a": FakeChains(fail=True)}, {"option_chains": "a"})
        status, res = body(chain_route(conns)(request(Q)))
        self.assertEqual((status, res["error"]), (502, "data provider unavailable"))

    def test_not_connected_is_left_to_the_app(self):
        with self.assertRaises(NotConnected):
            chain_route(Connections({}, {}))(request(Q))

    def test_all_expirations_is_refused(self):
        status, _ = body(chain_route(Connections({"a": FakeChains()}, {"option_chains": "a"}))(
            request("symbol=XYZ&root=XYZW&expiration=ALL")))
        self.assertEqual(status, 400)

    def test_repeat_requests_share_one_fetch_until_it_ages(self):
        fake = FakeChains()
        route = chain_route(Connections({"a": fake}, {"option_chains": "a"}))
        with mock.patch("time.time", return_value=1000.0):
            route(request(Q))
            route(request(Q.replace("XYZW", "XYZ")))   # same chain, other root
        self.assertEqual(fake.calls, 1)
        with mock.patch("time.time", return_value=1011.0):
            route(request(Q))
        self.assertEqual(fake.calls, 2)

    def test_the_cache_is_per_source(self):
        a, b = FakeChains(), FakeChains()
        b.contracts = [contract("XYZW", 100.0, "call", bid=5.0)]
        conns = Connections({"a": a, "b": b}, {"option_chains": "a"})
        route = chain_route(conns)
        route(request(Q))
        conns.replace(Connections({"a": a, "b": b}, {"option_chains": "b"}))
        status, res = body(route(request(Q)))
        self.assertEqual((res["source"], res["strikes"][0]["call"]["bid"]), ("b", 5.0))


class ChainOpenInterestChange(unittest.TestCase):
    def test_each_side_carries_its_change_once_the_figures_have_moved(self):
        import tempfile
        from server.store import Store
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "t.db")
            fake = FakeChains()
            route = chain_route(Connections({"a": fake}, {"option_chains": "a", "quotes": "a"}), store)
            day = 86_400.0   # 1_894_000_000 is 2030-01-07, before EXP: an expired one is dropped
            with mock.patch("server.chain_oi.time.time", return_value=1_894_000_000.0):
                _, first = body(route(request(Q)))
            self.assertIsNone(first["oiChange"])
            self.assertIsNone(first["strikes"][0]["call"]["oiChange"])
            # In place: the route's 10-second cache holds this same list.
            fake.contracts[3] = {**fake.contracts[3], "open_interest": 55}   # XYZW 100 call
            with mock.patch("server.chain_oi.time.time", return_value=1_894_000_000.0 + day):
                _, res = body(route(request(Q)))
            store.close()
        self.assertEqual(res["oiChange"], {"fromMs": 1_894_000_000_000, "toMs": 1_894_000_000_000 + 86_400_000})
        by = {r["strike"]: r for r in res["strikes"]}
        self.assertEqual((by[100.0]["call"]["oiChange"], by[95.0]["put"]["oiChange"]), (15, 0))


if __name__ == "__main__":
    unittest.main()
