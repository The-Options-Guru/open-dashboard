"""Massive (connectors/massive.py) against a fake news endpoint with made-up
headlines, plus its quirks: index and futures symbols as their ETF, VIX
with no news, dropped and repeated stories, and its refusals.

    python -m unittest discover -s tests -t .
"""

import json
import time
import unittest
from datetime import datetime, timezone

import requests

from connectors.base import ConnectorError
from connectors.massive import BASE_URL, MARKET_LIMIT, MassiveConnector, _ticker
from tests.contract import ConnectorContract

NOW = int(time.time())


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def story(i, tickers=(), **kw):
    return {"id": f"made-up-{i}", "publisher": {"name": "Example Wire", "homepage_url": "https://news.example"},
            "title": f"Made-up headline {i}", "author": "A. Writer", "published_utc": iso(NOW - i * 3600),
            "article_url": f"https://news.example/{i}", "tickers": list(tickers),
            "image_url": "https://img.example/x.png", "description": f"Made-up summary {i}.",
            "keywords": ["made-up"],
            "insights": [{"ticker": t, "sentiment": "neutral", "sentiment_reasoning": "Made up."} for t in tickers],
            **kw}


COMPANY = {
    "ACME": [story(2, ["ACME"]), story(1, ["ACME", "WIDG", "^BAD"]), story(5, ["ACME"]),
             story(1, ["ACME", "WIDG"]),                                # the same story twice
             story(3, ["ACME"], article_url="javascript:alert(1)"),     # not a web link: dropped
             story(4, ["ACME"], title=""),                              # no headline: dropped
             story(6, ["ACME"], published_utc="not a time")],           # no time: dropped
    "SPY": [story(1, ["SPY"])],
    "BRK.B": [story(1, ["BRK.B"])],
}
MARKET = [story(1), story(2, ["WIDG"])]


class Response:
    def __init__(self, status, body, headers=None):
        self.status_code, self.headers = status, headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakeMassive:
    """Stands in for requests.Session."""

    def __init__(self, fail=None):
        self.fail, self.headers, self.asked = fail, {}, []

    def get(self, url, params=None, timeout=None):
        assert url == BASE_URL + "/v2/reference/news", url
        self.asked.append(dict(params))
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail in ("401", "403", "429", "500"):
            return Response(int(self.fail), {"status": "ERROR", "error": "made-up refusal"}, {"Retry-After": "30"})
        if self.fail == "html":
            return Response(200, "<html>maintenance</html>")
        ticker = params.get("ticker")
        results = COMPANY.get(ticker, []) if ticker else MARKET
        return Response(200, {"results": results, "status": "OK", "request_id": "made-up", "count": len(results)})


def connector(fail=None):
    c = MassiveConnector({"api_key": "made-up-key"})
    fake = FakeMassive(fail)
    fake.headers = c._http.headers
    c._http = fake
    return c


class TestMassiveContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector("network")


class TestMassive(unittest.TestCase):
    def test_needs_a_key_and_sends_it_in_a_header(self):
        with self.assertRaises(ValueError):
            MassiveConnector({"api_key": " "})
        c = connector()
        self.assertEqual(c._http.headers["Authorization"], "Bearer made-up-key")
        c.company_news("ACME", 7)
        self.assertNotIn("apiKey", c._http.asked[0], "the key never goes in the address")

    def test_offers_news_only(self):
        self.assertEqual(MassiveConnector.capabilities(), ["news"])

    def test_company_news(self):
        c = connector()
        items = c.company_news("acme", 3)
        self.assertEqual([n["id"] for n in items], ["made-up-1", "made-up-2", "made-up-5"])
        self.assertEqual(items[0]["symbols"], ["ACME", "WIDG"])
        self.assertEqual(items[0]["source"], "Example Wire")
        self.assertEqual(items[0]["summary"], "Made-up summary 1.")
        asked = c._http.asked[0]
        self.assertEqual((asked["ticker"], asked["order"], asked["sort"]), ("ACME", "desc", "published_utc"))
        since = datetime.strptime(asked["published_utc.gte"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertAlmostEqual(since.timestamp(), time.time() - 3 * 86400, delta=60)

    def test_symbols(self):
        for symbol, ticker in (("SPX", "SPY"), ("/ES", "SPY"), ("NDX", "QQQ"), ("/RTY", "IWM"),
                               ("BRK/B", "BRK.B"), ("brk-b", "BRK.B"), ("AAPL", "AAPL"),
                               ("VIX", None), ("/CL", None), ("", None)):
            self.assertEqual(_ticker(symbol), ticker, symbol)
        c = connector()
        self.assertEqual(len(c.company_news("SPX", 7)), 1)
        self.assertEqual(c.company_news("VIX", 7), [])
        self.assertEqual(len(c._http.asked), 1, "nothing asked for a symbol with no news")

    def test_sentiment(self):
        odd = story(7, ["ACME", "WIDG", "GADG"], insights=[
            {"ticker": "ACME", "sentiment": "Positive", "sentiment_reasoning": "  Made-up good news. "},
            {"ticker": "ACME", "sentiment": "negative", "sentiment_reasoning": "a second rating: ignored"},
            {"ticker": "WIDG", "sentiment": "bullish"},                  # not a tone: left out
            {"ticker": "^BAD", "sentiment": "neutral"}, "not a dict",
            {"ticker": "GADG", "sentiment": "negative", "sentiment_reasoning": "x" * 2000}])
        plain = story(8, ["ACME"], insights=None)
        COMPANY["ODD"] = [odd, plain]
        try:
            rated, unrated = connector().company_news("ODD", 30)
        finally:
            del COMPANY["ODD"]
        self.assertEqual(set(rated["sentiment"]), {"ACME", "GADG"})
        self.assertEqual(rated["sentiment"]["ACME"], {"tone": "positive", "why": "Made-up good news."})
        self.assertEqual(len(rated["sentiment"]["GADG"]["why"]), 600)
        self.assertNotIn("sentiment", unrated, "nothing rated: no sentiment at all")

    def test_rated_as(self):
        c = connector()
        self.assertEqual([c.rated_as(s) for s in ("SPX", "/NQ", "aapl", "VIX")], ["SPY", "QQQ", "AAPL", "VIX"])

    def test_market_news(self):
        c = connector()
        self.assertEqual([n["headline"] for n in c.market_news("anything")],
                         ["Made-up headline 1", "Made-up headline 2"])
        self.assertNotIn("ticker", c._http.asked[0])
        self.assertEqual(c._http.asked[0]["limit"], MARKET_LIMIT)
        self.assertEqual(c.check(), "2 latest headlines, newest from Example Wire")

    def test_refusals(self):
        for fail, expect in (("401", "refused the API key"), ("403", "not included in this key's plan"),
                             ("500", "answered 500"), ("html", "not JSON"), ("network", "unreachable")):
            with self.assertRaisesRegex(ConnectorError, expect):
                connector(fail).company_news("ACME", 7)

    def test_rate_limit_pauses_asking(self):
        c = connector("429")
        with self.assertRaisesRegex(ConnectorError, r"5 calls a minute; pausing for (29|30)s"):
            c.company_news("ACME", 7)
        c._http.fail = None
        with self.assertRaisesRegex(ConnectorError, "skipped: over the rate limit"):
            c.market_news("general")
        self.assertEqual(len(c._http.asked), 1, "nothing asked while paused")


if __name__ == "__main__":
    unittest.main()
