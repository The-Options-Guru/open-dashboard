"""Insider prices checked against the stock's price now: the rule
(core/insiders.py misfiled), the quotes kept and paced (server/price_check.py),
the whole market's rows set aside (server/insiders_market.py check_prices),
and the Insiders tab's routes (modules/insiders/).

A real case: LeonaBio's 2026-10-28 Form 4 filed a warrant exercise of
3,149,470 shares at $0.001 as an open-market buy at $3,149.47 a share (the
exercise's total), a $9.9B "buy" at the top of the whole market's list.

    python -m unittest discover -s tests -t .
"""

import unittest

from connectors import Connections
from connectors.base import ConnectorError
from core.insiders import checked, misfiled, totals
from server import price_check
from server.insiders_market import check_prices
from tests.test_ai import filing, market_row
from tests.test_sec_edgar import body, connector, request, trades_route


class FakeQuotes:
    name = title = "fake_quotes"

    def __init__(self, prices=None, fail=()):
        self.prices, self.fail, self.asked = prices or {}, set(fail), []

    def capabilities(self):
        return ["quotes"]

    def quote(self, symbol):
        self.asked.append(symbol)
        if symbol in self.fail:
            raise ConnectorError("fake: no such symbol")
        return {"last": self.prices.get(symbol), "close": None, "prevclose": 2.0}


class Rule(unittest.TestCase):
    def test_five_times_either_way(self):
        self.assertTrue(misfiled(3149.47, 2.10))
        self.assertTrue(misfiled(0.30, 2.0))
        self.assertFalse(misfiled(9.9, 2.0))
        self.assertFalse(misfiled(0.41, 2.0))
        self.assertFalse(misfiled(None, 2.0))
        self.assertFalse(misfiled(3149.47, None), "no price now: not checked")

    def test_a_misfiled_trade_adds_shares_but_no_value(self):
        trades = checked([filing("P", 3149470, 3149.47), filing("P", 1000, 2.0),
                          filing("M", 776648, 3149.47, derivative=True)], 2.10)
        self.assertEqual([t["misfiled"] for t in trades], [True, False, False], "open-market trades only")
        buy = totals(trades)["buy"]
        self.assertEqual((buy["value"], buy["shares"], buy["misfiled"]), (2000.0, 3150470.0, 1))
        self.assertFalse(any(t["misfiled"] for t in checked(trades, None)))


class Kept(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.check = price_check.PriceCheck(clock=lambda: self.clock[0])

    def test_kept_paced_and_failures_retried_sooner(self):
        q = FakeQuotes({"AAA": 10.0}, fail={"BAD"})
        self.assertEqual(self.check.prices("q", q, ["AAA", "BAD", "NOLAST"]),
                         {"AAA": 10.0, "BAD": None, "NOLAST": 2.0})
        self.check.prices("q", q, ["AAA", "BAD"])
        self.assertEqual(len(q.asked), 3, "kept")
        self.clock[0] += price_check.RETRY_S + 1
        self.check.prices("q", q, ["AAA", "BAD"])
        self.assertEqual(q.asked[3:], ["BAD"], "a failure is asked again sooner")

    def test_a_long_list_is_read_over_several_asks(self):
        q = FakeQuotes()
        many = [f"S{i}" for i in range(100)]
        self.assertEqual(len(self.check.prices("q", q, many)), price_check.PER_ASK)
        self.assertEqual(q.asked, many[:price_check.PER_ASK], "in the order asked")
        for _ in range(5):
            self.check.prices("q", q, many)
        self.assertEqual(len(q.asked), price_check.PER_MINUTE, "paced over a minute")
        self.clock[0] += 61
        self.check.prices("q", q, many)
        self.assertEqual(len(q.asked), price_check.PER_MINUTE + price_check.PER_ASK)

    def test_no_quotes_connection(self):
        self.assertIsNone(self.check.lookup(Connections({}, {}), ["AAA"]))


class WholeMarket(unittest.TestCase):
    ROWS = [market_row("LONA", "LeonaBio, Inc.", "Portman David J.", "P", 9.919e9, shares=3149470.0),
            market_row("GBX", "Globex Corp", "SMITH JOHN", "P", 5e6),
            market_row("NONE", "Private Co", "DOE JANE", "S", 1e6)]

    def test_set_aside_with_the_price_now(self):
        asked = []

        def price_now(symbols):
            asked.append(symbols)
            return {"LONA": 2.10, "GBX": 5000.0}

        rows, aside, unchecked = check_prices(self.ROWS, price_now)
        self.assertEqual(asked, [["LONA", "GBX"]], "largest first, real tickers only")
        self.assertEqual([r["symbol"] for r in rows], ["GBX", "NONE"])
        self.assertEqual([(r["symbol"], r["now"]) for r in aside], [("LONA", 2.10)])
        self.assertEqual(unchecked, 0)

    def test_not_yet_checked_and_no_quotes(self):
        rows, aside, unchecked = check_prices(self.ROWS, lambda s: {})
        self.assertEqual((len(rows), aside, unchecked), (3, [], 2))
        self.assertEqual(check_prices(self.ROWS, lambda s: None), (self.ROWS, [], 0))
        self.assertEqual(len(check_prices(self.ROWS, lambda s: {}, top=1)[0]), 3)


class Routes(unittest.TestCase):
    def test_trades_marked_against_the_stock(self):
        # The fake EDGAR's ACME buy is 1000 x 20.00: 10.00 now is fine, 1.00 isn't.
        for now, wrong in ((10.0, 0), (1.0, 1)):
            q = FakeQuotes({"ACME": now})
            route = trades_route(Connections({"sec": connector(), "q": q}, {"insider_trades": "sec", "quotes": "q"}))
            status, res = body(route(request("symbol=ACME&days=90")))
            self.assertEqual((status, res["price_now"], res["prices_checked"]), (200, now, True))
            self.assertEqual(res["totals"]["buy"]["misfiled"], wrong)
            self.assertEqual(res["totals"]["buy"]["value"], 0.0 if wrong else 20000.0)

    def test_without_quotes_nothing_is_checked(self):
        route = trades_route(Connections({"sec": connector()}, {"insider_trades": "sec"}))
        res = body(route(request("symbol=ACME&days=90")))[1]
        self.assertEqual((res["price_now"], res["prices_checked"]), (None, False))
        self.assertFalse(any(t["misfiled"] for t in res["trades"]))

    def test_market_sets_aside(self):
        import time
        q = FakeQuotes({"ACME": 1.0, "GBX": 50.0})
        route = trades_route(Connections({"sec": connector(), "q": q}, {"insider_trades": "sec", "quotes": "q"}),
                             "/market")
        deadline = time.time() + 10
        while True:
            res = body(route(request("days=5")))[1]
            if not (res["scanning"] or res["checking"]) or time.time() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual([r["symbol"] for r in res["misfiled"]], ["ACME"])
        self.assertEqual(res["misfiled"][0]["now"], 1.0)
        self.assertEqual([r["symbol"] for r in res["buys"]], ["NONE"])
        self.assertEqual([r["symbol"] for r in res["sells"]], ["GBX"])
        self.assertTrue(res["prices_checked"])


if __name__ == "__main__":
    unittest.main()
