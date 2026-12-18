"""server/app.py futures_source: which connection the futures recorder
records from, and connectors/ibkr.py's futures prints as recorder events.
Made-up connections, no network.

    python -m unittest discover -s tests -t .
"""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

from connectors import _routes
from connectors.base import Connector, TradeStream
from connectors.ibkr import _future_events
from modules.flow.api import recorded_by
from server.app import futures_compare_sources, futures_source, stock_trades_source


class Conns:
    """Connections' serving / describe / by_id, from {id: object}."""

    def __init__(self, conns: dict, trade_stream: str | None):
        self.conns, self.trade_stream = conns, trade_stream

    def serving(self, capability, symbol=None):
        return self.trade_stream

    def describe(self):
        return {"connections": [{"id": cid} for cid in self.conns]}

    def by_id(self, cid):
        return self.conns[cid]


TASTY = NS(streams_futures=True)                                   # futures and their options
IBKR = NS(streams_futures=True, streams_futures_options=False)     # the futures' own prints only
TRADIER = NS()                                                     # no futures


class Stream(Connector, TradeStream):
    name = "fake"


class Tasty(Stream):
    streams_futures = True                     # futures and their options


class Ibkr(Stream):
    streams_futures, streams_futures_options = True, False   # the futures' own prints only


class Tradier(Stream):
    pass                                       # no futures


class FuturesSource(unittest.TestCase):
    """connectors/__init__.py _routes: futures_stream, which futures_source
    serves."""

    def route(self, conns: dict, trade_stream: str | None = None, futures: str | None = None,
              stocks: str | None = None, what: str = "futures_stream"):
        offers = {cid: (cls, cls.capabilities()) for cid, cls in conns.items()}
        caps = {**({"trade_stream": trade_stream} if trade_stream else {}),
                **({"futures_stream": futures} if futures else {}),
                **({"stock_stream": stocks} if stocks else {})}
        return _routes(offers, {"capabilities": caps}).get(what)

    def test_offered_by_connections_that_stream_futures(self):
        self.assertIn("futures_stream", Tasty.capabilities())
        self.assertIn("futures_stream", Ibkr.capabilities())
        self.assertNotIn("futures_stream", Tradier.capabilities())

    def test_the_trade_stream_choice_when_it_streams_futures(self):
        self.assertEqual(self.route({"tastytrade": Tasty, "ibkr": Ibkr}, "tastytrade"), "tastytrade")

    def test_ibkr_picked_is_ibkr_used(self):
        # 2026-11-25: picking IBKR for time & sales records the futures from
        # IBKR too, though tastytrade is saved and would add /ES's options.
        self.assertEqual(self.route({"tastytrade": Tasty, "ibkr": Ibkr}, "ibkr"), "ibkr")

    def test_a_pick_without_futures_falls_back_to_options_flow_first(self):
        self.assertEqual(self.route({"tradier": Tradier, "ibkr": Ibkr, "tastytrade": Tasty}, "tradier"),
                         "tastytrade")

    def test_ibkr_alone_records_the_futures(self):
        self.assertEqual(self.route({"ibkr": Ibkr}), "ibkr")
        self.assertEqual(self.route({"tradier": Tradier, "ibkr": Ibkr}, "tradier"), "ibkr")

    def test_none_without_a_futures_stream(self):
        self.assertIsNone(self.route({"tradier": Tradier}, "tradier"))

    def test_chosen_futures_from_another_connection(self):
        # 2026-12-10, Mint: stocks from IBKR, /ES and its options from tastytrade
        self.assertEqual(self.route({"ibkr": Ibkr, "tastytrade": Tasty}, "ibkr", "tastytrade"), "tastytrade")
        with self.assertRaises(ValueError):
            self.route({"ibkr": Ibkr, "tradier": Tradier}, "ibkr", "tradier")

    def test_futures_source_is_what_serves_it(self):
        self.assertEqual(futures_source(NS(serving={"futures_stream": "tastytrade"}.get)), "tastytrade")

    def test_flow_prefers_the_futures_recorders_tape_for_a_future(self):
        # 2026-12-10: IBKR's stopped /ES tape was shown over tastytrade's live one
        conns = NS(serving={"futures_stream": "tastytrade", "trade_stream": "ibkr", "stock_stream": "ibkr"}.get)
        self.assertEqual(recorded_by(conns, "/ES"), "tastytrade")
        self.assertEqual(recorded_by(conns, "/ES", own=True), "tastytrade")
        self.assertEqual(recorded_by(conns, "NVDA"), "ibkr")

    def test_flow_prefers_each_kinds_recorder_for_a_stock(self):
        # options from tastytrade, NVDA's own prints (footprint) from IBKR
        conns = NS(serving={"trade_stream": "tastytrade", "stock_stream": "ibkr"}.get)
        self.assertEqual(recorded_by(conns, "NVDA"), "tastytrade")
        self.assertEqual(recorded_by(conns, "NVDA", own=True), "ibkr")


class StockTradesSource(unittest.TestCase):
    """stock_stream, Recorder (stock trades): a stock's own prints apart
    from its options."""

    def route(self, conns, trade_stream=None, stocks=None):
        return FuturesSource.route(None, conns, trade_stream, stocks=stocks, what="stock_stream")

    def test_offered_by_every_trade_stream(self):
        for cls in (Tasty, Ibkr, Tradier):
            self.assertIn("stock_stream", cls.capabilities())

    def test_unless_chosen_it_follows_the_options_recorder(self):
        self.assertEqual(self.route({"tradier": Tradier, "ibkr": Ibkr}, "tradier"), "tradier")
        self.assertEqual(self.route({"tradier": Tradier, "ibkr": Ibkr}, "ibkr"), "ibkr")

    def test_chosen_apart(self):
        self.assertEqual(self.route({"tastytrade": Tasty, "ibkr": Ibkr}, "tastytrade", "ibkr"), "ibkr")

    def test_a_run_of_its_own_only_when_apart(self):
        same = NS(serving={"trade_stream": "ibkr", "stock_stream": "ibkr"}.get)
        apart = NS(serving={"trade_stream": "tastytrade", "stock_stream": "ibkr"}.get)
        self.assertIsNone(stock_trades_source(same))
        self.assertEqual(stock_trades_source(apart), "ibkr")


class FuturesCompare(unittest.TestCase):
    """[recorder] futures_compare: the same futures from more connections."""

    def test_named_ones_that_stream_futures_besides_the_main_one(self):
        conns = Conns({"ibkr": IBKR, "tastytrade": TASTY, "tradier": TRADIER}, "ibkr")
        self.assertEqual(futures_compare_sources(conns, ["tastytrade"]), ["tastytrade"])
        self.assertEqual(futures_compare_sources(conns, "tastytrade"), ["tastytrade"])     # one, as a string
        # The main one (already recorded), one without futures, one not
        # connected and a repeat are left out.
        self.assertEqual(futures_compare_sources(conns, ["ibkr", "tradier", "schwab", "tastytrade", "tastytrade"]),
                         ["tastytrade"])

    def test_nothing_asked_nothing_more(self):
        conns = Conns({"ibkr": IBKR, "tastytrade": TASTY}, "ibkr")
        self.assertEqual(futures_compare_sources(conns, None), [])
        self.assertEqual(futures_compare_sources(conns, []), [])


def last(price, size, sec, exch="CME"):
    t = type("TickByTickAllLast", (), {})()
    t.price, t.size, t.exchange = price, size, exch
    t.time = datetime.fromtimestamp(sec, timezone.utc)
    return t


class FutureEvents(unittest.TestCase):
    def test_each_print_a_stock_event_with_the_quote_and_the_last_a_tick(self):
        other = type("TickByTickBidAsk", (), {})()
        ticker = NS(bid=6000.0, ask=6000.25,
                    tickByTicks=[last(6000.25, 3, 100), other, last(6000.0, 1.0, 101.5)])
        ev = _future_events("/ES", ticker)
        self.assertEqual([e["kind"] for e in ev], ["stock", "stock", "tick"])
        self.assertEqual(ev[0], {"kind": "stock", "symbol": "/ES", "ts_ms": 100_000, "price": 6000.25,
                                 "size": 3, "bid": 6000.0, "ask": 6000.25, "exch": "CME"})
        self.assertEqual(ev[2], {"kind": "tick", "symbol": "/ES", "ts_ms": 101_500, "price": 6000.0})

    def test_bad_values_and_no_prints_give_nothing(self):
        nan = float("nan")
        ticker = NS(bid=nan, ask=None, tickByTicks=[last(0, 5, 1), last(6000.0, 0, 2)])
        self.assertEqual(_future_events("/ES", ticker), [])
        self.assertEqual(_future_events("/ES", NS(bid=1, ask=2, tickByTicks=[])), [])
        ev = _future_events("/NQ", NS(bid=nan, ask=None, tickByTicks=[last(21000.0, 2, 3)]))
        self.assertEqual((ev[0]["bid"], ev[0]["ask"]), (None, None))


if __name__ == "__main__":
    unittest.main()
