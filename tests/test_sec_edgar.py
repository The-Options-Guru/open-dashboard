"""SEC EDGAR (connectors/sec_edgar.py) against a fake EDGAR with made-up
filings, plus its quirks: the XSL page in front of the XML, values that are
only a footnote, the 10b5-1 box and footnote, older submissions files, the
whole market's daily indexes and latest-filings feed, and the Insiders
tab's routes (modules/insiders/).

    python -m unittest discover -s tests -t .
"""

import json
import unittest
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

import requests
from starlette.requests import Request

from connectors import Connections, NotConnected
from connectors.base import ConnectorError
from connectors.sec_edgar import (ARCHIVES_URL, CURRENT_URL, DAILY_INDEX_URL, SUBMISSIONS_URL, TICKERS_URL,
                                  SecEdgarConnector, parse_form4)
from core.insiders import filing_rows
from server.modules import ModuleContext, _load_router, discover
from tests.contract import ConnectorContract

ROOT = Path(__file__).resolve().parent.parent
CIK = 1234567
TODAY = date.today()


def day(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


def form4(*transactions, owner="DOE JANE", relationship="<isOfficer>1</isOfficer><officerTitle>CEO</officerTitle>",
          plan="", footnotes="", derivative="", issuer=("Acme Widgets", "ACME")):
    return f"""<?xml version="1.0"?>
<ownershipDocument>
  <schemaVersion>X0508</schemaVersion>
  <documentType>4</documentType>
  {plan}
  <issuer><issuerCik>{CIK:010d}</issuerCik><issuerName>{issuer[0]}</issuerName>
    <issuerTradingSymbol>{issuer[1]}</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>0000000001</rptOwnerCik><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>{relationship}</reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>{"".join(transactions)}</nonDerivativeTable>
  <derivativeTable>{derivative}</derivativeTable>
  <footnotes>{footnotes}</footnotes>
</ownershipDocument>""".encode()


def trade(code, shares, price, ad="A", after=1000, when=None, own="D", footnote=""):
    price_el = (f"<transactionPricePerShare><footnoteId id=\"{footnote}\"/></transactionPricePerShare>"
                if price is None else f"<transactionPricePerShare><value>{price}</value></transactionPricePerShare>")
    return f"""<nonDerivativeTransaction>
  <securityTitle><value>Common Stock</value></securityTitle>
  <transactionDate><value>{when or day(3)}</value></transactionDate>
  <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>{code}</transactionCode>
    <equitySwapInvolved>0</equitySwapInvolved>{f'<footnoteId id="{footnote}"/>' if footnote else ''}</transactionCoding>
  <transactionAmounts><transactionShares><value>{shares}</value></transactionShares>{price_el}
    <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode></transactionAmounts>
  <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{after}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
  <ownershipNature><directOrIndirectOwnership><value>{own}</value></directOrIndirectOwnership></ownershipNature>
</nonDerivativeTransaction>"""


OPTION = """<derivativeTransaction>
  <securityTitle><value>Stock Option (right to buy)</value></securityTitle>
  <transactionDate><value>2030-01-02</value></transactionDate>
  <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
  <transactionAmounts><transactionShares><value>500</value></transactionShares>
    <transactionPricePerShare><value>0</value></transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
  <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
</derivativeTransaction>"""

FILINGS = {
    # accession: (filed, form, xml)
    "0000000001-30-000003": (day(2), "4", form4(trade("P", 2000, 10.0, after=7000))),
    "0000000001-30-000002": (day(10), "4", form4(
        trade("S", 1000, 12.5, ad="D", own="I"), trade("S", "1,500", None, ad="D", footnote="F1"),
        owner="ROE RICHARD", relationship="<isDirector>true</isDirector><isTenPercentOwner>1</isTenPercentOwner>",
        footnotes='<footnote id="F1">Weighted average price; sold under a Rule 10b5-1 plan adopted 2029-05-01.</footnote>',
        derivative=OPTION)),
    "0000000001-30-000001": (day(20), "4/A", form4(trade("S", 100, 11.0, ad="D"), plan="<aff10b5One>1</aff10b5One>")),
    "0000000001-29-000009": (day(200), "4", form4(trade("P", 50, 9.0))),   # in an older file
}


def weekday_before(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


YESTERDAY = weekday_before(TODAY)   # the last day with a daily index

# The whole market: (cik, filed, form, xml) by accession. The two from
# YESTERDAY are in its daily index; TODAY's are in the latest-filings feed.
MARKET = {
    "0000000009-30-000001": (2222222, YESTERDAY.isoformat(), "4", form4(
        trade("S", 1000, 50.0, ad="D", when=YESTERDAY.isoformat()),
        trade("S", 3000, 52.0, ad="D", after=500, when=YESTERDAY.isoformat()),
        owner="BIG SELLER", issuer=("Globex Corp", "GBX"))),
    "0000000009-30-000002": (3333333, YESTERDAY.isoformat(), "4/A", form4(
        trade("P", 100, 8.0), issuer=("Private Holdings LLC", "NONE"))),
    "0000000009-30-000003": (CIK, TODAY.isoformat(), "4", form4(
        trade("P", 20000, 10.0), trade("A", 5000, 0), plan="<aff10b5One>1</aff10b5One>")),
}


def daily_index():
    lines = ["Description:           Daily Index of EDGAR Dissemination Feed by Form Type", "",
             "Form Type   Company Name                                                  CIK         Date Filed  File Name",
             "-" * 140]
    for acc, (cik, filed, form, _) in MARKET.items():
        if filed == YESTERDAY.isoformat():
            for who in (cik, 9):   # under the issuer and the reporting owner
                lines.append(f"{form:<12}{'SOME FILER INC':<62}{who:<12}{filed.replace('-', '')}    "
                             f"edgar/data/{who}/{acc}.txt")
    lines.append(f"424B2       {'A BANK':<62}{'4444444':<12}{YESTERDAY.strftime('%Y%m%d')}    "
                 "edgar/data/4444444/0000004444-30-000001.txt")
    return "\n".join(lines).encode("latin-1")


def feed():
    entries = []
    for acc, (cik, filed, form, _) in MARKET.items():
        if filed == TODAY.isoformat():
            folder = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
            for role in ("Issuer", "Reporting"):
                entries.append(f"""<entry><title>{form} - ACME WIDGETS ({cik:010d}) ({role})</title>
  <link rel="alternate" type="text/html" href="{folder}{acc}-index.htm"/>
  <updated>{filed}T16:05:22-04:00</updated>
  <category scheme="https://www.sec.gov/" label="form type" term="{form}"/>
  <id>urn:tag:sec.gov,2008:accession-number={acc}</id></entry>""")
    entries.append(f"""<entry><title>424B2 - A BANK</title>
  <link href="https://www.sec.gov/Archives/edgar/data/4444444/000000444430000002/0000004444-30-000002-index.htm"/>
  <updated>{TODAY.isoformat()}T16:00:00-04:00</updated><category term="424B2"/>
  <id>urn:tag:sec.gov,2008:accession-number=0000004444-30-000002</id></entry>""")
    return ("<?xml version='1.0' encoding='ISO-8859-1' ?><feed xmlns='http://www.w3.org/2005/Atom'>"
            f"<title>Latest Filings</title>{''.join(entries)}</feed>").encode()


def full_text(acc, xml):
    return (f"<SEC-DOCUMENT>{acc}.txt\n<SEC-HEADER>ACCESSION NUMBER: {acc}\n</SEC-HEADER>\n<DOCUMENT>\n"
            "<TYPE>4\n<TEXT>\n<XML>\n").encode() + xml + b"\n</XML>\n</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>"


class Response:
    def __init__(self, status, body=b""):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()

    def json(self):
        return json.loads(self.content)


def columns(rows):
    return {"accessionNumber": [r[0] for r in rows], "filingDate": [r[1] for r in rows],
            "form": [r[2] for r in rows], "primaryDocument": [r[3] for r in rows]}


class FakeEdgar:
    """Stands in for requests.Session."""

    def __init__(self, fail=None):
        self.fail, self.headers, self.gets, self.unlisted = fail, {}, [], []

    def get(self, url, timeout=None):
        self.gets.append(url)
        if self.fail == "network":
            raise requests.ConnectionError("fake: unreachable")
        if self.fail == "403":
            return Response(403, b"<html>Your Request Originates from an Undeclared Automated Tool</html>")
        if url.startswith(DAILY_INDEX_URL):
            listed = f"{DAILY_INDEX_URL}{YESTERDAY.year}/QTR{(YESTERDAY.month - 1) // 3 + 1}/"
            if url == listed + "index.json":
                return Response(200, {"directory": {"name": "x", "item": [
                    {"name": f"form.{YESTERDAY.strftime('%Y%m%d')}.idx", "type": "file"},
                    {"name": "master.idx", "type": "file"}]}})
            if url == listed + f"form.{YESTERDAY.strftime('%Y%m%d')}.idx":
                return Response(200, daily_index())
            if url.endswith("index.json"):
                return Response(404, b"Not Found")
            # A day without an index (a holiday): the SEC answers 403, not 404.
            self.unlisted.append(url)
            return Response(403, b"<Error><Code>AccessDenied</Code></Error>")
        if url.startswith(CURRENT_URL):
            return Response(200, feed() if self.fail != "feed" else b"<html>down</html>")
        for acc, (cik, _, _, xml) in MARKET.items():
            if url in (f"{ARCHIVES_URL}{cik}/{acc}.txt", f"{ARCHIVES_URL}9/{acc}.txt"):
                return Response(200, full_text(acc, xml))
        if url == TICKERS_URL:
            return Response(200, {"0": {"cik_str": CIK, "ticker": "ACME", "title": "Acme Widgets Inc"},
                                  "1": {"cik_str": 7654321, "ticker": "BRK-B", "title": "Holding Co"},
                                  "2": {"cik_str": 1111111, "ticker": "AAPL", "title": "Fruit Co"}})
        if url == f"{SUBMISSIONS_URL}CIK{CIK:010d}.json":
            recent = [(a, f[0], f[1], f"xslF345X05/form4-{a}.xml")
                      for a, f in FILINGS.items() if f[0] >= day(100)]
            recent.insert(1, ("0000000002-30-000001", day(5), "8-K", "acme-8k.htm"))
            recent.append(("0000000002-30-000000", day(90), "10-Q", "acme-10q.htm"))
            return Response(200, {"cik": str(CIK), "filings": {
                "recent": columns(recent),
                "files": [{"name": "CIK0001234567-submissions-001.json", "filingFrom": day(400), "filingTo": day(91)}]}})
        if url == f"{SUBMISSIONS_URL}CIK0001234567-submissions-001.json":
            return Response(200, columns([(a, f[0], f[1], f"xslF345X05/form4-{a}.xml")
                                          for a, f in FILINGS.items() if f[0] < day(100)]))
        if url.startswith(f"{SUBMISSIONS_URL}CIK{1111111:010d}"):
            return Response(200, {"filings": {"recent": columns([]), "files": []}})
        for acc, (_, _, xml) in FILINGS.items():
            if url == f"{ARCHIVES_URL}{CIK}/{acc.replace('-', '')}/form4-{acc}.xml":
                return Response(200, xml)
        return Response(404, b"Not Found")


def connector(fail=None):
    c = SecEdgarConnector({"contact": "me@example.com"})
    c._http = FakeEdgar(fail)
    return c


class TestSecEdgarContract(ConnectorContract, unittest.TestCase):
    def connector(self):
        return connector()

    def failing_connector(self):
        return connector("network")


class TestSecEdgar(unittest.TestCase):
    def test_needs_a_contact_email(self):
        with self.assertRaises(ValueError):
            SecEdgarConnector({"contact": "  "})
        c = SecEdgarConnector({"contact": "me@example.com"})
        self.assertIn("me@example.com", c._http.headers["User-Agent"])

    def test_trades_newest_filing_first(self):
        res = connector().insider_trades("ACME", 90)
        self.assertEqual((res["company"], res["cik"], res["more"]), ("Acme Widgets Inc", CIK, 0))
        trades = res["trades"]
        self.assertEqual([t["code"] for t in trades], ["P", "S", "S", "M", "S"])
        buy = trades[0]
        self.assertEqual((buy["insider"], buy["role"], buy["shares"], buy["price"], buy["owned_after"]),
                         ("DOE JANE", "CEO", 2000.0, 10.0, 7000.0))
        self.assertTrue(buy["acquired"] and buy["direct"])
        self.assertFalse(buy["planned"] or buy["amendment"] or buy["derivative"])
        self.assertTrue(buy["url"].endswith("/xslF345X05/form4-0000000001-30-000003.xml"))

    def test_quirks(self):
        _, sale, footnoted, option, amended = connector().insider_trades("ACME", 90)["trades"]
        self.assertEqual(sale["role"], "Director, 10% owner")
        self.assertFalse(sale["direct"])
        self.assertFalse(sale["planned"])                      # the plan footnote is on the other line
        self.assertEqual((footnoted["shares"], footnoted["price"]), (1500.0, None))   # price only a footnote
        self.assertTrue(footnoted["planned"])
        self.assertTrue(option["derivative"])
        self.assertEqual(option["security"], "Stock Option (right to buy)")
        self.assertTrue(amended["amendment"] and amended["planned"])   # the 10b5-1 box

    def test_a_plan_named_in_the_remarks_or_spelled_otherwise(self):
        def planned(footnote="", **parts):
            root = ET.fromstring(form4(trade("S", 100, 10.0, ad="D", footnote=footnote), **parts))
            return parse_form4(root, day(1), False, "https://www.sec.gov/x")[0]["planned"]
        self.assertTrue(planned(plan="<remarks>Sales made under a Rule 10b5-1 trading plan.</remarks>"))
        self.assertTrue(planned("F1", footnotes='<footnote id="F1">Under a Rule 10b5–1 plan.</footnote>'))
        self.assertFalse(planned(plan="<aff10b5One>0</aff10b5One>"))
        self.assertFalse(planned(plan="<remarks>Exhibit 24: power of attorney.</remarks>"))

    def test_window_and_older_files(self):
        fake = connector()
        self.assertEqual(len(fake.insider_trades("ACME", 15)["trades"]), 4)
        self.assertFalse(any("submissions-001" in u for u in fake._http.gets))
        res = fake.insider_trades("ACME", 365)
        self.assertEqual(res["trades"][-1]["filed"], day(200))
        self.assertTrue(any("submissions-001" in u for u in fake._http.gets))

    def test_filings_are_read_once(self):
        c = connector()
        c.insider_trades("ACME", 90)
        before = len(c._http.gets)
        c.insider_trades("ACME", 90)
        self.assertEqual(len(c._http.gets), before)

    def test_unknown_ticker_and_class_shares(self):
        c = connector()
        self.assertEqual(c.insider_trades("SPX", 90), {"company": None, "cik": None, "more": 0, "trades": []})
        self.assertEqual(c._ticker_map().get("BRK-B")[0], 7654321)
        from connectors.sec_edgar import _ticker
        self.assertEqual((_ticker("brk.b"), _ticker("BRK/B")), ("BRK-B", "BRK-B"))

    def test_refusal_says_why(self):
        with self.assertRaises(ConnectorError) as e:
            connector("403").insider_trades("ACME", 90)
        self.assertIn("contact email", str(e.exception))

    def test_check(self):
        self.assertIn("3 tickers", connector().check())


def request(query):
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [],
                    "query_string": query.encode()})


def trades_route(conns, path="/trades"):
    m = next(m for m in discover(ROOT / "modules") if m.name == "insiders")
    router = _load_router(m, ModuleContext(conns, None, {}, {"default_symbol": "ACME"}))
    return next(r.endpoint for r in router.routes if r.path == path)


def body(res):
    return (res.status_code, json.loads(res.body)) if hasattr(res, "status_code") else (200, res)


class TestInsidersTab(unittest.TestCase):
    def test_module_toml(self):
        m = next(m for m in discover(ROOT / "modules") if m.name == "insiders")
        self.assertEqual((m.error, m.tier, m.requires), ("", "premium", ["insider_trades"]))

    def test_totals_open_market_only(self):
        route = trades_route(Connections({"sec": connector()}, {"insider_trades": "sec"}))
        status, res = body(route(request("symbol=acme&days=90")))
        self.assertEqual((status, res["symbol"], res["days"], res["source"]), (200, "ACME", 90, "sec"))
        buy, sell = res["totals"]["buy"], res["totals"]["sell"]
        self.assertEqual((buy["value"], buy["shares"], buy["insiders"], buy["planned"]), (20000.0, 2000.0, 1, 0))
        # 1000 x 12.5 + 100 x 11 valued; the 1500 with no price add shares only; the option isn't a sale
        self.assertEqual((sell["value"], sell["shares"], sell["insiders"], sell["planned"]),
                         (13600.0, 2600.0, 2, 1100.0))

    def test_odd_days_fall_back_and_replies_are_kept(self):
        c = connector()
        route = trades_route(Connections({"sec": c}, {"insider_trades": "sec"}))
        self.assertEqual(body(route(request("symbol=ACME&days=7")))[1]["days"], 90)
        before = len(c._http.gets)
        route(request("symbol=ACME&days=90"))
        self.assertEqual(len(c._http.gets), before)

    def test_failure_and_not_connected(self):
        route = trades_route(Connections({"sec": connector("network")}, {"insider_trades": "sec"}))
        status, res = body(route(request("symbol=ACME")))
        self.assertEqual(status, 502)
        self.assertNotIn("unreachable", res["error"])   # the reason stays in the log
        with self.assertRaises(NotConnected):
            trades_route(Connections({}, {}))(request("symbol=ACME"))


class TestWholeMarket(unittest.TestCase):
    def test_filings_listed_once_newest_first(self):
        c = connector()
        listed = c.market_filings(YESTERDAY)
        self.assertEqual([f["accession"] for f in listed],
                         ["0000000009-30-000003", "0000000009-30-000002", "0000000009-30-000001"])
        self.assertEqual(listed[0], {"accession": "0000000009-30-000003", "cik": CIK, "form": "4",
                                     "filed": TODAY.isoformat()})
        self.assertEqual(listed[1]["form"], "4/A")
        self.assertFalse(any("form." + TODAY.strftime("%Y%m%d") in u for u in c._http.gets),
                         "today's index isn't published until night")
        # A shorter window from the same lists
        self.assertEqual(len(c.market_filings(TODAY)), 1)

    def test_a_holiday_is_skipped_not_refused(self):
        # A window reaching a week back: the days before YESTERDAY have no
        # index in the fake (as for a holiday), and aren't asked for.
        c = connector()
        listed = c.market_filings(TODAY - timedelta(days=9))
        self.assertEqual(len(listed), 3)
        self.assertEqual(c._http.unlisted, [])
        before = len(c._http.gets)
        c.market_filings(TODAY - timedelta(days=9))
        self.assertEqual(len(c._http.gets) - before, 0, "listings and indexes are kept")

    def test_daily_indexes_without_the_feed(self):
        listed = connector("feed").market_filings(YESTERDAY)
        self.assertEqual(len(listed), 2)

    def test_filing_read_whole(self):
        c = connector()
        f = next(f for f in c.market_filings(YESTERDAY) if f["accession"] == "0000000009-30-000001")
        trades = c.market_filing_trades(f)
        self.assertEqual([(t["symbol"], t["company"], t["shares"]) for t in trades],
                         [("GBX", "Globex Corp", 1000.0), ("GBX", "Globex Corp", 3000.0)])
        self.assertTrue(trades[0]["url"].endswith("/000000000930000001/0000000009-30-000001-index.htm"))

    def test_one_row_per_filing_and_side(self):
        c = connector()
        f = next(f for f in c.market_filings(YESTERDAY) if f["accession"] == "0000000009-30-000001")
        (row,) = filing_rows(c.market_filing_trades(f))
        self.assertEqual((row["code"], row["shares"], row["value"], row["owned_after"], row["insider"]),
                         ("S", 4000.0, 206000.0, 500.0, "BIG SELLER"))
        self.assertAlmostEqual(row["price"], 51.5)
        self.assertEqual(filing_rows([]), [])

    def test_business_days_back(self):
        from server.insiders_market import business_days_back
        sat = date(2026, 10, 17)
        self.assertEqual(business_days_back(2, sat), date(2026, 10, 15))
        self.assertEqual(business_days_back(2, date(2026, 10, 19)), date(2026, 10, 16))   # Monday
        self.assertEqual(business_days_back(5, date(2026, 10, 16)), date(2026, 10, 12))

    def test_route_reads_in_the_background(self):
        import time
        route = trades_route(Connections({"sec": connector()}, {"insider_trades": "sec"}), "/market")
        deadline = time.time() + 10
        while True:
            status, res = body(route(request("days=5")))
            if not res["scanning"] or time.time() > deadline:
                break
            time.sleep(0.05)
        self.assertEqual((status, res["days"], res["listed"], res["read"], res["error"]), (200, 5, 3, 3, ""))
        self.assertEqual([(r["symbol"], r["value"]) for r in res["buys"]], [("ACME", 200000.0), ("NONE", 800.0)])
        self.assertEqual([(r["symbol"], r["value"]) for r in res["sells"]], [("GBX", 206000.0)])
        no_plans = body(route(request("days=5&plans=0")))[1]
        self.assertEqual([r["symbol"] for r in no_plans["buys"]], ["NONE"])
        self.assertEqual(body(route(request("days=9")))[1]["days"], 2)
        with self.assertRaises(NotConnected):
            trades_route(Connections({}, {}), "/market")(request("days=2"))


class KeptBetweenRuns(unittest.TestCase):
    """Filings read are kept in the store (server/store.py InsiderKeep): a
    new connector, as after a restart, reads none of them again."""

    def setUp(self):
        import tempfile
        from server.store import InsiderKeep, Store
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "test.db")
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(self.store.close)
        self.keep = InsiderKeep(self.store, "sec")

    def fresh(self):
        c = connector()
        c.keep = self.keep
        return c

    def filing_gets(self, c):
        return [u for u in c._http.gets if u.endswith(".txt") or u.endswith(".xml")]

    def test_company_filings(self):
        first = self.fresh()
        res = first.insider_trades("ACME", 90)
        self.assertEqual(len(self.filing_gets(first)), 3)
        again = self.fresh()
        self.assertEqual(again.insider_trades("ACME", 90), res)
        self.assertEqual(self.filing_gets(again), [], "kept filings aren't read again")

    def test_market_filings(self):
        first = self.fresh()
        listed = first.market_filings(YESTERDAY)
        trades = [first.market_filing_trades(f) for f in listed]
        self.assertEqual(len(self.filing_gets(first)), 3)
        again = self.fresh()
        self.assertEqual([again.market_filing_trades(f) for f in again.market_filings(YESTERDAY)], trades)
        self.assertEqual(self.filing_gets(again), [])

    def test_labelled_by_connection_and_kind(self):
        from server.store import InsiderKeep
        self.fresh().insider_trades("ACME", 90)
        other = connector()
        other.keep = InsiderKeep(self.store, "another_sec")
        other.insider_trades("ACME", 90)
        self.assertEqual(len(self.filing_gets(other)), 3, "another connection's filings are its own")
        self.assertIsNone(self.keep.get("market", "0000000001-30-000003"))

    def test_old_filings_are_dropped(self):
        from datetime import datetime
        now = datetime(2030, 6, 1, 12)
        self.store.keep_insider_filing("sec", "market", "a-old", "2030-05-01", [], now)   # pruned now
        self.assertIsNone(self.keep.get("market", "a-old"))
        self.store._insiders_pruned = 0.0
        self.store.keep_insider_filing("sec", "market", "a-new", "2030-05-25", [], now)
        self.store.keep_insider_filing("sec", "company", "c-old", "2029-01-01", [], now)
        self.store.keep_insider_filing("sec", "company", "c-year", "2029-08-01", [], now)
        self.store._insiders_pruned = 0.0
        self.store.keep_insider_filing("sec", "market", "x", "2030-06-01", [], now)
        self.assertEqual([self.keep.get(k, a) is not None for k, a in
                          (("market", "a-new"), ("company", "c-old"), ("company", "c-year"))],
                         [True, False, True])


    def test_storage_and_clear(self):
        import asyncio
        self.assertEqual(self.store.insider_storage(),
                         {"market": {"filings": 0, "bytes": 0, "days": 14},
                          "company": {"filings": 0, "bytes": 0, "days": 400}})
        c = self.fresh()
        c.insider_trades("ACME", 90)
        for f in c.market_filings(YESTERDAY):
            c.market_filing_trades(f)
        seen = self.store.insider_storage()
        self.assertEqual((seen["market"]["filings"], seen["company"]["filings"]), (3, 3))
        self.assertGreater(seen["market"]["bytes"], 1000)
        # The Insiders tab's routes
        m = next(m for m in discover(ROOT / "modules") if m.name == "insiders")
        router = _load_router(m, ModuleContext(Connections({"sec": c}, {"insider_trades": "sec"}), self.store,
                                               {}, {"default_symbol": "ACME"}))
        r = {route.path: route.endpoint for route in router.routes}
        self.assertEqual(r["/saved"](), seen)
        cleared = asyncio.run(r["/saved/clear"]())
        self.assertEqual((cleared["deleted"], cleared["market"]["filings"], cleared["company"]["filings"]), (6, 0, 0))
        again = self.fresh()
        again.insider_trades("ACME", 90)
        self.assertEqual(len(self.filing_gets(again)), 3, "cleared filings are read from the SEC again")

    def test_routes_without_a_database(self):
        import asyncio
        m = next(m for m in discover(ROOT / "modules") if m.name == "insiders")
        router = _load_router(m, ModuleContext(Connections({}, {}), None, {}, {}))
        r = {route.path: route.endpoint for route in router.routes}
        self.assertEqual(r["/saved"]().status_code, 404)
        self.assertEqual(asyncio.run(r["/saved/clear"]()).status_code, 404)


if __name__ == "__main__":
    unittest.main()
