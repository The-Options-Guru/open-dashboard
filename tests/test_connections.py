"""The connector registry: reading settings, routing capabilities, and never
leaking a key. Uses made-up connectors, so no account or network is needed.

    python -m unittest discover -s tests -t .
"""

import os
import unittest
from unittest import mock

from connectors import NotConnected, connection_settings, load_connections, register
from connectors.base import Bars, Connector, Field, OptionChains, Quotes


class FakeChains(Connector, Quotes, OptionChains):
    name = "fake_chains"
    title = "Fake chains"
    fields = (Field("token", "Token", secret=True, env="FAKE_CHAINS_TOKEN"),
              Field("region", "Region", default="us"))

    def __init__(self, settings):
        if not settings["token"]:
            raise ValueError("fake_chains token is empty")
        self.settings = settings

    def quote(self, symbol): return {"last": 1.0, "close": None, "prevclose": None}
    def option_roots(self, symbol): return [symbol]
    def expirations(self, symbol): return []
    def chain(self, symbol, expiration): return []


class FakeBars(Connector, Quotes, Bars):
    name = "fake_bars"
    title = "Fake bars"

    def __init__(self, settings):
        self.settings = settings

    def quote(self, symbol): return {"last": 2.0, "close": None, "prevclose": None}
    def bars(self, symbol, days): return []


class FakeSwitched(Connector, Quotes, Bars):
    """Bars it offers only as a second choice, and only with a setting on."""
    name = "fake_switched"
    title = "Fake switched"
    fields = (Field("bar_lines", "Bar lines", default="5"),)
    switches = {"bars": "bar_lines"}
    second_choice = ("bars",)

    def __init__(self, settings):
        self.settings = settings

    def quote(self, symbol): return {"last": 3.0, "close": None, "prevclose": None}
    def bars(self, symbol, days): return []


register(FakeChains)
register(FakeBars)
register(FakeSwitched)

TWO = {"connections": [{"connector": "fake_chains", "token": "secret-1"},
                       {"connector": "fake_bars"}]}


class Capabilities(unittest.TestCase):
    def test_come_from_the_mixins(self):
        self.assertEqual(FakeChains.capabilities(), ["option_chains", "quotes"])
        self.assertEqual(FakeBars.capabilities(), ["bars", "quotes"])

    def test_tradier_provides_what_the_dashboard_and_recorder_use(self):
        from connectors.tradier import TradierConnector
        self.assertEqual(TradierConnector.capabilities(),
                         ["bars", "option_chains", "quote_board", "quotes", "stock_stream", "trade_stream"])


class Settings(unittest.TestCase):
    def test_no_connections_is_none(self):
        for settings in ({}, {"server": {"port": 8787}}, {"connections": []}):
            self.assertEqual(connection_settings(settings), [])
            self.assertEqual(load_connections(settings).describe()["connections"], [])

    def test_old_single_provider_form_is_one_connection(self):
        old = {"provider": {"name": "fake_chains"}, "fake_chains": {"token": "t"}}
        self.assertEqual(connection_settings(old),
                         [{"token": "t", "connector": "fake_chains", "id": "fake_chains"}])

    def test_old_form_defaults_to_tradier(self):
        self.assertEqual(connection_settings({"tradier": {"token": "t"}})[0]["connector"], "tradier")

    def test_a_retired_connector_is_left_out_without_a_word(self):
        # Cboe, removed 2026-12-21: a member who had added it starts as before.
        old = {"connections": [{"connector": "fake_bars"}, {"connector": "cboe", "id": "cboe"}],
               "capabilities": {"option_chains": "cboe", "quotes": "fake_bars"}}
        self.assertEqual([c["id"] for c in connection_settings(old)], ["fake_bars"])
        routes = load_connections(old).describe()
        self.assertEqual([c["id"] for c in routes["connections"]], ["fake_bars"])

    def test_a_saved_retired_connection_is_dropped_with_its_routes(self):
        import json
        import tempfile
        from pathlib import Path
        from connectors import saved
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "connections.json"
            path.write_text(json.dumps({
                "connections": [{"id": "fake_bars", "connector": "fake_bars", "values": {}},
                                {"id": "cboe", "connector": "cboe", "values": {}}],
                "capabilities": {"option_chains": "cboe", "quotes": "fake_bars"}}), encoding="utf-8")
            data = saved.read(path)
            self.assertEqual([e["id"] for e in data["connections"]], ["fake_bars"])
            self.assertEqual(data["capabilities"], {"quotes": "fake_bars"})
            eff = saved.effective({}, path, None)
            self.assertEqual([c["id"] for c in load_connections(eff).describe()["connections"]], ["fake_bars"])

    def test_id_defaults_to_connector_name(self):
        self.assertEqual([c["id"] for c in connection_settings(TWO)], ["fake_chains", "fake_bars"])

    def test_two_connections_of_one_vendor_need_their_own_ids(self):
        dup = {"connections": [{"connector": "fake_bars"}, {"connector": "fake_bars"}]}
        with self.assertRaisesRegex(ValueError, "own id"):
            connection_settings(dup)
        ok = {"connections": [{"connector": "fake_bars"}, {"connector": "fake_bars", "id": "b2"}]}
        self.assertEqual([c["id"] for c in connection_settings(ok)], ["fake_bars", "b2"])

    def test_entry_without_connector_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no connector"):
            connection_settings({"connections": [{"token": "x"}]})

    def test_unknown_connector_is_named(self):
        with self.assertRaisesRegex(ValueError, "unknown connector 'nope'"):
            load_connections({"connections": [{"connector": "nope"}]})

    def test_connector_refusal_reaches_the_user(self):
        with self.assertRaisesRegex(ValueError, "token is empty"):
            load_connections({"connections": [{"connector": "fake_chains"}]})

    def test_one_missing_key_leaves_the_others_working(self):
        # Deny on one key's Keychain prompt took every connection down (Mac, 0.9.18).
        settings = {"connections": [{"connector": "fake_chains"}, {"connector": "fake_bars"}],
                    "capabilities": {"quotes": "fake_chains"}}
        broken = []
        conns = load_connections(settings, broken)
        self.assertEqual([c["id"] for c in conns.describe()["connections"]], ["fake_bars"])
        self.assertIsInstance(conns.get("quotes"), FakeBars, "its route goes to one that works")
        self.assertEqual(len(broken), 1)
        self.assertIn("'fake_chains'", broken[0])
        with self.assertRaisesRegex(ValueError, "token is empty"):
            load_connections(settings)   # saving the list stays strict


class Values(unittest.TestCase):
    def test_defaults_fill_missing_fields(self):
        c = load_connections(TWO).get("option_chains")
        self.assertEqual(c.settings, {"token": "secret-1", "region": "us"})

    def test_environment_wins_over_the_file(self):
        with mock.patch.dict(os.environ, {"FAKE_CHAINS_TOKEN": "from-env"}):
            c = load_connections(TWO).get("option_chains")
        self.assertEqual(c.settings["token"], "from-env")

    def test_environment_applies_to_the_first_of_a_vendor_only(self):
        two = {"connections": [{"connector": "fake_chains", "token": "a"},
                               {"connector": "fake_chains", "id": "second", "token": "b"}],
               "capabilities": {"quotes": "second"}}
        with mock.patch.dict(os.environ, {"FAKE_CHAINS_TOKEN": "from-env"}):
            conns = load_connections(two)
        self.assertEqual(conns.get("option_chains").settings["token"], "from-env")
        self.assertEqual(conns.get("quotes").settings["token"], "b")


class Routing(unittest.TestCase):
    def test_first_connection_offering_a_capability_serves_it(self):
        conns = load_connections(TWO)
        self.assertIsInstance(conns.get("quotes"), FakeChains)
        self.assertIsInstance(conns.get("bars"), FakeBars)
        self.assertIsInstance(conns.get("option_chains"), FakeChains)

    def test_capabilities_table_overrides(self):
        conns = load_connections({**TWO, "capabilities": {"quotes": "fake_bars"}})
        self.assertIsInstance(conns.get("quotes"), FakeBars)

    def test_route_to_unknown_id_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no connection has that id"):
            load_connections({**TWO, "capabilities": {"quotes": "nobody"}})

    def test_route_to_connection_lacking_the_capability_is_refused(self):
        with self.assertRaisesRegex(ValueError, "doesn't provide bars"):
            load_connections({**TWO, "capabilities": {"bars": "fake_chains"}})

    def test_a_second_choice_serves_only_when_nothing_else_offers_it(self):
        both = {"connections": [{"connector": "fake_switched"}, {"connector": "fake_bars"}]}
        conns = load_connections(both)
        self.assertIsInstance(conns.get("bars"), FakeBars)
        self.assertIsInstance(conns.get("quotes"), FakeSwitched)   # not a second choice
        alone = load_connections({"connections": [{"connector": "fake_switched"}]})
        self.assertIsInstance(alone.get("bars"), FakeSwitched)
        picked = load_connections({**both, "capabilities": {"bars": "fake_switched"}})
        self.assertIsInstance(picked.get("bars"), FakeSwitched)

    def test_a_switch_at_zero_turns_its_capability_off(self):
        off = {"connections": [{"connector": "fake_switched", "bar_lines": "0"}]}
        conns = load_connections(off)
        self.assertEqual(conns.offers("fake_switched"), ["quotes"])
        self.assertEqual(conns.describe()["connections"][0]["capabilities"], ["quotes"])
        with self.assertRaises(NotConnected):
            conns.get("bars")
        with self.assertRaisesRegex(ValueError, "doesn't provide bars"):
            load_connections({**off, "capabilities": {"bars": "fake_switched"}})
        from connectors import serving_id
        self.assertIsNone(serving_id(off, "bars"))
        self.assertEqual(serving_id({"connections": [{"connector": "fake_switched"}]}, "bars"),
                         "fake_switched")

    def test_a_connection_for_another_system_is_left_out(self):
        # A TOS RTD connection in settings copied from Windows, on a Mac: the
        # app starts without it, and a route to it is dropped, not refused.
        settings = {"connections": [{"connector": "tos_rtd"}, {"connector": "fake_bars"}],
                    "capabilities": {"quotes": "tos_rtd"}}
        from connectors import connector_class, serving_id
        tos = connector_class("tos_rtd")
        self.assertTrue(tos.runs_here("win32"))
        self.assertFalse(tos.runs_here("darwin"))
        self.assertTrue(FakeBars.runs_here("darwin"))
        with mock.patch("sys.platform", "darwin"):
            conns = load_connections(settings)
            self.assertEqual([c["id"] for c in conns.describe()["connections"]], ["fake_bars"])
            self.assertIsInstance(conns.get("quotes"), FakeBars)
            self.assertEqual(serving_id(settings, "quotes"), "fake_bars")
        with mock.patch("sys.platform", "win32"):
            self.assertEqual(load_connections(settings).serving("quotes"), "tos_rtd")

    def test_a_future_goes_to_a_connection_whose_data_covers_futures(self):
        # Mint, 2026-11-20: Tradier picked for quotes and chains, tastytrade
        # beside it recording /ES; /ES couldn't be shown at all.
        settings = {**TWO, "capabilities": {"quotes": "fake_bars"}}
        conns = load_connections(settings)
        self.assertEqual(conns.serving("quotes", "SPY"), "fake_bars")
        self.assertEqual(conns.serving("quotes", "/ES"), "fake_bars", "nobody covers futures: the pick")
        with mock.patch.object(FakeChains, "futures_capabilities", frozenset({"quotes", "option_chains"})):
            self.assertEqual(conns.serving("quotes", "/ES"), "fake_chains")
            self.assertIsInstance(conns.get("quotes", "/ES"), FakeChains)
            self.assertEqual(conns.serving("quotes", "SPY"), "fake_bars", "stocks keep the pick")
            self.assertEqual(conns.serving("quotes"), "fake_bars")
            self.assertEqual(conns.serving("bars", "/ES"), "fake_bars", "it doesn't cover bars")
            with mock.patch.object(FakeBars, "futures_capabilities", frozenset({"quotes"})):
                self.assertEqual(conns.serving("quotes", "/ES"), "fake_bars", "the pick covers it")
        only_bars = load_connections({"connections": [{"connector": "fake_bars"}]})
        with mock.patch.object(FakeChains, "futures_capabilities", frozenset({"option_chains"})):
            with self.assertRaises(NotConnected):
                only_bars.get("option_chains", "/ES")

    def test_missing_capability_raises_not_connected(self):
        conns = load_connections({"connections": [{"connector": "fake_bars"}]})
        with self.assertRaises(NotConnected) as cm:
            conns.get("option_chains")
        self.assertEqual(cm.exception.capability, "option_chains")


class Replace(unittest.TestCase):
    def test_one_object_serves_the_new_connections(self):
        conns = load_connections({"connections": [{"connector": "fake_bars"}]})
        held = conns                     # what a module keeps from its ctx
        with self.assertRaises(NotConnected):
            held.get("option_chains")
        conns.replace(load_connections(TWO))
        self.assertIsInstance(held.get("option_chains"), FakeChains)
        self.assertEqual(held.serving("option_chains"), "fake_chains")
        self.assertEqual([c["id"] for c in held.describe()["connections"]], ["fake_chains", "fake_bars"])

    def test_listeners_hear_each_change(self):
        conns = load_connections(TWO)
        heard = []
        conns.on_change(lambda c: heard.append(c.serving("quotes")))
        conns.replace(load_connections({**TWO, "capabilities": {"quotes": "fake_bars"}}))
        conns.replace(load_connections({"connections": []}))
        self.assertEqual(heard, ["fake_bars", None])


class Describe(unittest.TestCase):
    def test_lists_connections_and_routes(self):
        d = load_connections(TWO).describe()
        self.assertEqual(d["capabilities"], {"bars": "fake_bars", "option_chains": "fake_chains",
                                             "quotes": "fake_chains"})
        self.assertEqual([c["id"] for c in d["connections"]], ["fake_chains", "fake_bars"])

    def test_never_contains_a_setting_value(self):
        self.assertNotIn("secret-1", repr(load_connections(TWO).describe()))


if __name__ == "__main__":
    unittest.main()
