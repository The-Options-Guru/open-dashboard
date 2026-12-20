"""The contract every connector must meet, one test per promise in
connectors/base.py.

To check a connector, subclass ConnectorContract together with
unittest.TestCase and say how to build it against a fake of its vendor:

    class TestAcme(ConnectorContract, unittest.TestCase):
        SYMBOL, ROOT = "SPX", "SPXW"
        def connector(self): ...          # healthy fake vendor
        def failing_connector(self): ...  # every vendor call fails
        def streaming_connector(self): ...  # trade_stream only, see below

The fake must serve made-up data in the vendor's own format: real responses
in the repo would be redistribution (ROADMAP.md, boundary 1). Tests for a
capability the connector doesn't provide are skipped.

For trade_stream, streaming_connector() returns a connector whose
open_stream() plays a fixed set of the vendor's messages after subscribe --
including the kinds it must drop or count as "other" -- and then reports the
connection lost.
"""

import asyncio
import math
import re
from datetime import date, datetime, timedelta

from connectors.base import Connector, ConnectorError

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ISO_MINUTE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$")
OCC = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
CHAIN_KEYS = {"symbol", "root", "expiration", "strike", "right", "bid", "ask", "last", "volume",
              "open_interest", "vendor_gamma", "vendor_iv"}
PRINT_KEYS = {"kind", "symbol", "ts_ms", "price", "size", "bid", "ask", "exch"}
PRINT_OPTIONAL = {"cond"}       # sale conditions, raw, when the vendor sends them
NUMBER = (int, float)


def _number_or_none(x):
    return x is None or (isinstance(x, NUMBER) and not isinstance(x, bool))


class ConnectorContract:
    SYMBOL = "SPX"
    ROOT = "SPXW"
    BAR_DAYS = 5

    def connector(self) -> Connector:
        raise NotImplementedError

    def failing_connector(self) -> Connector:
        raise NotImplementedError

    def needs(self, capability):
        c = self.connector()
        if capability not in c.capabilities():
            self.skipTest(f"{c.name} doesn't provide {capability}")
        return c

    def assertFailsCleanly(self, call):
        """A vendor failure must surface as ConnectorError, never as the HTTP
        library's exception or a KeyError from a half-parsed body."""
        with self.assertRaises(ConnectorError):
            call()

    # -- identity -------------------------------------------------------------

    def test_identity(self):
        cls = type(self.connector())
        self.assertRegex(cls.name, r"^[a-z][a-z0-9_]*$")
        self.assertTrue(cls.title)
        self.assertTrue(cls.capabilities(), "a connector must provide something")
        for f in cls.fields:
            self.assertTrue(f.key and f.label)

    # -- quotes ---------------------------------------------------------------

    def test_quote_shape(self):
        q = self.needs("quotes").quote(self.SYMBOL)
        self.assertEqual(set(q), {"last", "close", "prevclose"})
        for k, v in q.items():
            self.assertTrue(_number_or_none(v), f"{k}={v!r}")
        self.assertTrue(any(v for v in q.values()), "a quote with no price at all")

    def test_quote_failure(self):
        self.needs("quotes")
        self.assertFailsCleanly(lambda: self.failing_connector().quote(self.SYMBOL))

    # -- quote board ----------------------------------------------------------

    BOARD = ["AAPL", "BRK.B"]

    def test_quote_board_shape(self):
        rows = self.needs("quote_board").quote_board(self.BOARD)
        self.assertEqual(set(rows), set(self.BOARD), "keyed as asked, share classes too")
        for symbol, row in rows.items():
            self.assertLessEqual({"last", "prevclose"}, set(row), symbol)
            self.assertLessEqual(set(row), {"last", "prevclose", "market_cap"}, symbol)
            for k, v in row.items():
                self.assertTrue(isinstance(v, float) and v > 0, f"{symbol} {k}={v!r}")

    def test_quote_board_failure(self):
        self.needs("quote_board")
        self.assertFailsCleanly(lambda: self.failing_connector().quote_board(self.BOARD))

    # -- bars -----------------------------------------------------------------

    def test_bars_shape_and_order(self):
        bars = self.needs("bars").bars(self.SYMBOL, self.BAR_DAYS)
        self.assertTrue(bars)
        for b in bars:
            self.assertEqual(set(b), {"t", "o", "h", "l", "c", "v"})
            self.assertRegex(b["t"], ISO_MINUTE)
            for k in "ohlcv":
                self.assertTrue(isinstance(b[k], NUMBER), f"{k}={b[k]!r}")
            self.assertLessEqual(b["l"], min(b["o"], b["c"]))
            self.assertGreaterEqual(b["h"], max(b["o"], b["c"]))
        times = [datetime.fromisoformat(b["t"]) for b in bars]
        self.assertEqual(times, sorted(times), "bars must be oldest first")

    def test_bars_are_regular_session(self):
        for b in self.needs("bars").bars(self.SYMBOL, self.BAR_DAYS):
            self.assertTrue("09:30" <= b["t"][11:16] <= "16:00", b["t"])

    def test_bars_failure(self):
        self.needs("bars")
        self.assertFailsCleanly(lambda: self.failing_connector().bars(self.SYMBOL, self.BAR_DAYS))

    # -- option chains --------------------------------------------------------

    def test_option_roots(self):
        roots = self.needs("option_chains").option_roots(self.SYMBOL)
        self.assertTrue(roots)
        self.assertTrue(all(isinstance(r, str) and r for r in roots))
        self.assertIn(self.ROOT, roots)

    def test_expirations(self):
        exps = self.needs("option_chains").expirations(self.SYMBOL)
        self.assertTrue(exps)
        for e in exps:
            self.assertRegex(e, ISO_DATE)

    def test_chain_shape(self):
        c = self.needs("option_chains")
        expiration = c.expirations(self.SYMBOL)[0]
        chain = c.chain(self.SYMBOL, expiration)
        self.assertTrue(chain)
        for o in chain:
            self.assertEqual(set(o), CHAIN_KEYS)
            self.assertIsInstance(o["root"], str)
            self.assertEqual(o["expiration"], expiration)
            # The OCC symbol must say the same thing as the other fields.
            m = OCC.match(o["symbol"] or "")
            self.assertTrue(m, f"not a compact OCC symbol: {o['symbol']!r}")
            self.assertEqual(m[1], o["root"])
            self.assertEqual(f"20{m[2]}-{m[3]}-{m[4]}", o["expiration"])
            self.assertEqual(m[5], o["right"][0].upper())
            self.assertEqual(int(m[6]) / 1000, o["strike"])
            self.assertIsInstance(o["strike"], float)
            self.assertIn(o["right"], ("call", "put"))
            for k in ("bid", "ask"):
                self.assertTrue(isinstance(o[k], NUMBER) and o[k] >= 0, f"{k}={o[k]!r}")
            for k in ("volume", "open_interest"):
                self.assertTrue(isinstance(o[k], int) and o[k] >= 0, f"{k}={o[k]!r}")
            for k in ("last", "vendor_gamma", "vendor_iv"):
                self.assertTrue(_number_or_none(o[k]), f"{k}={o[k]!r}")

    def test_chain_has_both_rights_for_the_root(self):
        c = self.needs("option_chains")
        chain = [o for o in c.chain(self.SYMBOL, c.expirations(self.SYMBOL)[0])
                 if o["root"] == self.ROOT]
        self.assertEqual({o["right"] for o in chain}, {"call", "put"})

    def test_root_expirations(self):
        c = self.needs("option_chains")
        by_root = c.root_expirations(self.SYMBOL)
        self.assertEqual(set(by_root), set(c.option_roots(self.SYMBOL)))
        listed = set(c.expirations(self.SYMBOL))
        for root, exps in by_root.items():
            self.assertTrue(exps, f"{root} lists nothing")
            self.assertEqual(exps, sorted(exps))
            self.assertLessEqual(set(exps), listed)
        self.assertEqual(set().union(*by_root.values()), listed)

    def test_option_terms(self):
        terms = self.needs("option_chains").option_terms(self.SYMBOL)
        self.assertEqual(set(terms), {"multiplier", "futures"})
        self.assertTrue(isinstance(terms["multiplier"], float) and terms["multiplier"] > 0)
        self.assertIsInstance(terms["futures"], bool)

    def test_chain_for_unlisted_expiration_is_empty(self):
        self.assertEqual(self.needs("option_chains").chain(self.SYMBOL, "1999-01-15"), [])

    def test_option_chain_failures(self):
        self.needs("option_chains")
        f = self.failing_connector()
        self.assertFailsCleanly(lambda: f.option_roots(self.SYMBOL))
        self.assertFailsCleanly(lambda: f.expirations(self.SYMBOL))
        self.assertFailsCleanly(lambda: f.chain(self.SYMBOL, "2026-10-09"))

    # -- trade stream ---------------------------------------------------------

    STREAM_OPTIONS: list[str] = []
    STREAM_UNDERLYINGS: list[str] = []

    def streaming_connector(self) -> Connector:
        raise NotImplementedError

    def stream_events(self) -> list[dict]:
        """Every event the fake stream produces, until it reports the loss."""
        async def run():
            stream = await self.streaming_connector().open_stream()
            await stream.subscribe(self.STREAM_OPTIONS, self.STREAM_UNDERLYINGS)
            events = []
            try:
                for _ in range(10_000):
                    events.extend(await stream.recv())
            except ConnectorError:
                pass  # the fake's end: a lost connection, reported cleanly
            else:
                self.fail("recv() never reported the lost connection as ConnectorError")
            finally:
                await stream.close()
                await stream.close()  # safe to call twice
            return events
        return asyncio.run(run())

    def test_stream_event_shapes(self):
        self.needs("trade_stream")
        events = self.stream_events()
        kinds = {e["kind"] for e in events}
        self.assertLessEqual(kinds, {"option", "stock", "tick", "other"})
        self.assertIn("option", kinds, "the fake should play at least one option print")
        for e in events:
            if e["kind"] in ("option", "stock"):
                self.assertTrue(PRINT_KEYS <= set(e) <= PRINT_KEYS | PRINT_OPTIONAL, set(e) ^ PRINT_KEYS)
                self.assertTrue("cond" not in e or (isinstance(e["cond"], str) and e["cond"]))
                self.assertIsInstance(e["ts_ms"], int)
                self.assertGreater(e["ts_ms"], 0)
                self.assertIsInstance(e["size"], int)
                self.assertGreater(e["size"], 0)
                self.assertTrue(isinstance(e["price"], float) and math.isfinite(e["price"])
                                and e["price"] > 0)
                self.assertTrue(_number_or_none(e["bid"]) and _number_or_none(e["ask"]))
                self.assertTrue(e["exch"] is None or isinstance(e["exch"], str))
            elif e["kind"] == "tick":
                self.assertEqual(set(e), {"kind", "symbol", "ts_ms", "price"})
                self.assertGreater(e["price"], 0)
            else:
                self.assertEqual(e, {"kind": "other"})

    def test_stream_events_are_for_subscribed_symbols(self):
        self.needs("trade_stream")
        for e in self.stream_events():
            if e["kind"] == "option":
                self.assertRegex(e["symbol"], OCC)
                self.assertIn(e["symbol"], self.STREAM_OPTIONS)
            elif e["kind"] in ("stock", "tick"):
                self.assertIn(e["symbol"], self.STREAM_UNDERLYINGS)

    def test_stream_fits_a_small_subscription(self):
        c = self.needs("trade_stream")
        small = self.STREAM_OPTIONS[:1] + self.STREAM_UNDERLYINGS[:1]
        self.assertTrue(c.stream_fits(small))
        self.assertTrue(c.stream_fits([]))

    # -- llm ------------------------------------------------------------------

    LLM_MESSAGES = [{"role": "system", "content": "Explain; never advise."},
                    {"role": "user", "content": "What is a gamma flip?"}]

    def test_llm_reply(self):
        c = self.needs("llm")
        pieces = list(c.chat(self.LLM_MESSAGES))
        self.assertTrue(pieces, "a healthy fake should give a reply")
        for p in pieces:
            self.assertIsInstance(p, str)
            self.assertTrue(p, "pieces are never empty strings")
        self.assertIsInstance(c.model, str)

    def test_llm_failure(self):
        self.needs("llm")
        self.assertFailsCleanly(lambda: list(self.failing_connector().chat(self.LLM_MESSAGES)))

    # -- insider trades -------------------------------------------------------

    INSIDER_SYMBOL = "ACME"   # a ticker the healthy fake has filings for
    TRADE_KEYS = {"filed", "date", "insider", "role", "code", "acquired", "shares", "price",
                  "owned_after", "direct", "derivative", "security", "planned", "amendment", "url"}

    def test_insider_trades_shape(self):
        res = self.needs("insider_trades").insider_trades(self.INSIDER_SYMBOL, 90)
        self.assertEqual(set(res), {"company", "cik", "more", "trades"})
        self.assertTrue(res["company"] and res["trades"], "a healthy fake should have filings")
        self.assertIsInstance(res["more"], int)
        filed = [t["filed"] for t in res["trades"]]
        self.assertEqual(filed, sorted(filed, reverse=True), "newest filing first")
        for t in res["trades"]:
            self.assertEqual(set(t), self.TRADE_KEYS)
            self.assertRegex(t["filed"], ISO_DATE)
            self.assertRegex(t["date"], ISO_DATE)
            self.assertRegex(t["code"], r"^[A-Z]$")
            self.assertTrue(isinstance(t["shares"], float) and t["shares"] >= 0)
            self.assertTrue(_number_or_none(t["price"]) and _number_or_none(t["owned_after"]))
            for k in ("acquired", "direct", "derivative", "planned", "amendment"):
                self.assertIsInstance(t[k], bool, k)
            self.assertTrue(t["url"].startswith("https://"))

    def test_insider_trades_unknown_symbol(self):
        res = self.needs("insider_trades").insider_trades("NOSUCHTICKER", 90)
        self.assertEqual((res["company"], res["trades"]), (None, []))

    def test_insider_trades_failure(self):
        self.needs("insider_trades")
        self.assertFailsCleanly(lambda: self.failing_connector().insider_trades(self.INSIDER_SYMBOL, 90))

    # -- news -----------------------------------------------------------------

    NEWS_SYMBOL = "ACME"   # a ticker the healthy fake has headlines for
    NEWS_KEYS = {"id", "published", "headline", "summary", "source", "url", "symbols"}
    TONES = ("positive", "neutral", "negative")

    def assertHeadlines(self, items):
        self.assertTrue(items, "a healthy fake should have headlines")
        times = [n["published"] for n in items]
        self.assertEqual(times, sorted(times, reverse=True), "newest first")
        for n in items:
            self.assertEqual(set(n) - {"sentiment"}, self.NEWS_KEYS)
            for t, rated in n.get("sentiment", {}).items():
                self.assertRegex(t, r"^[A-Z][A-Z0-9.]*$")
                self.assertEqual(set(rated), {"tone", "why"})
                self.assertIn(rated["tone"], self.TONES)
                self.assertIsInstance(rated["why"], str)
            self.assertTrue(isinstance(n["id"], str) and n["id"])
            self.assertTrue(isinstance(n["published"], int) and not isinstance(n["published"], bool))
            self.assertTrue(n["headline"])
            self.assertIsInstance(n["summary"], str)
            self.assertIsInstance(n["source"], str)
            self.assertRegex(n["url"], r"^https?://")
            for t in n["symbols"]:
                self.assertRegex(t, r"^[A-Z][A-Z0-9.]*$")

    def test_company_news_shape(self):
        self.assertHeadlines(self.needs("news").company_news(self.NEWS_SYMBOL, 7))

    def test_market_news_shape(self):
        c = self.needs("news")
        self.assertTrue(c.categories)
        for cid, label in c.categories:
            self.assertTrue(cid and label)
        self.assertHeadlines(c.market_news(c.categories[0][0]))

    def test_company_news_unknown_symbol(self):
        self.assertEqual(self.needs("news").company_news("NOSUCHTICKER", 7), [])

    def test_news_failure(self):
        self.needs("news")
        self.assertFailsCleanly(lambda: self.failing_connector().company_news(self.NEWS_SYMBOL, 7))
        self.assertFailsCleanly(lambda: self.failing_connector().market_news("general"))

    # -- earnings calendar ----------------------------------------------------

    REPORT_KEYS = {"symbol", "date", "hour", "quarter", "year", "eps_estimate", "eps_actual",
                   "revenue_estimate", "revenue_actual"}

    def test_earnings_shape(self):
        c = self.needs("earnings_calendar")
        start = date.today()
        rows = c.earnings(start, start + timedelta(days=13))
        self.assertTrue(rows, "a healthy fake should have reports")
        self.assertEqual([r["date"] for r in rows], sorted(r["date"] for r in rows), "soonest first")
        for r in rows:
            self.assertEqual(set(r), self.REPORT_KEYS)
            self.assertRegex(r["date"], ISO_DATE)
            self.assertTrue(start.isoformat() <= r["date"] <= (start + timedelta(days=13)).isoformat())
            self.assertIn(r["hour"], ("bmo", "amc", "dmh", ""))
            for k in ("eps_estimate", "eps_actual", "revenue_estimate", "revenue_actual"):
                self.assertTrue(_number_or_none(r[k]), k)
        one = c.earnings(start, start + timedelta(days=120), self.NEWS_SYMBOL)
        self.assertTrue(one and all(r["symbol"] == self.NEWS_SYMBOL for r in one))

    def test_earnings_history_shape(self):
        rows = self.needs("earnings_calendar").earnings_history(self.NEWS_SYMBOL)
        self.assertTrue(rows, "a healthy fake should have past quarters")
        self.assertEqual([r["period"] for r in rows], sorted((r["period"] for r in rows), reverse=True))
        for r in rows:
            self.assertEqual(set(r), {"period", "year", "quarter", "eps_estimate", "eps_actual", "surprise_pct"})
            self.assertRegex(r["period"], ISO_DATE)
            for k in ("eps_estimate", "eps_actual", "surprise_pct"):
                self.assertTrue(_number_or_none(r[k]), k)

    def test_earnings_of_an_index_or_future(self):
        c = self.needs("earnings_calendar")
        for s in ("SPX", "/ES"):
            self.assertEqual(c.earnings(date.today(), date.today() + timedelta(days=30), s), [])
            self.assertEqual(c.earnings_history(s), [])

    def test_earnings_failure(self):
        self.needs("earnings_calendar")
        self.assertFailsCleanly(lambda: self.failing_connector().earnings(date.today(), date.today()))
        self.assertFailsCleanly(lambda: self.failing_connector().earnings_history(self.NEWS_SYMBOL))

    # -- company profiles -----------------------------------------------------

    def test_company_profile_shape(self):
        p = self.needs("company_profiles").company_profile(self.NEWS_SYMBOL)
        self.assertIsNotNone(p, "a healthy fake should have a company under NEWS_SYMBOL")
        self.assertEqual(set(p), {"name", "industry", "market_cap", "currency"})
        self.assertTrue(p["name"] and isinstance(p["industry"], str) and isinstance(p["currency"], str))
        self.assertTrue(_number_or_none(p["market_cap"]))

    def test_company_profile_of_an_index_future_or_unknown(self):
        c = self.needs("company_profiles")
        for s in ("SPX", "/ES", "NOSUCHTICKER"):
            self.assertIsNone(c.company_profile(s), s)

    def test_company_profile_failure(self):
        self.needs("company_profiles")
        self.assertFailsCleanly(lambda: self.failing_connector().company_profile(self.NEWS_SYMBOL))
