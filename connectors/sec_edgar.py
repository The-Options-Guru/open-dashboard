"""SEC EDGAR: insiders' Form 4 filings, straight from the SEC (sec.gov).
No account and no key. Provides insider_trades only.

EDGAR is US government data in the public domain, so there's no data
agreement behind it; the SEC's only rules are its fair-access policy
(https://www.sec.gov/os/accessing-edgar-data):
  - Every request says who is asking: a User-Agent with a contact email.
    Without one the SEC answers 403. The user's own email goes there.
  - At most 10 requests a second, from all of this app's calls together.
    Calls are spaced here to stay under it; over it, the SEC blocks the
    address for a while (403 again, or 429).

Quirks worth knowing before editing:
  - Tickers map to CIKs (the SEC's company numbers) through one file,
    company_tickers.json. It writes class shares with a dash (BRK-B).
  - A company's submissions file lists its own filings and those filed
    about it, Form 4s included, newest first. "recent" holds the last
    thousand or so; older ones are in further files named under "files".
  - primaryDocument is the XSL-rendered page (xslF345X05/form4.xml); the
    raw XML is the same file name without that folder. Both are served
    under the issuer's CIK as well as the insider's.
  - A Form 4 value is <x><value>...</value></x>, and may be only a
    footnote reference (a price "see footnote 2"), so every value is
    optional. Booleans come as 1/0 or true/false.
  - The 10b5-1 box (aff10b5One) exists only since April 2023; before
    that, a plan was mentioned in a footnote or the filing's remarks,
    which are read as well (some filers still name it only there).
  - A 4/A amends an earlier Form 4, often restating all of it. It is
    marked, not merged: telling which lines it replaces isn't reliable.
  - Every company's filings (the whole-market view): a day's are listed in
    its daily form index, published that night. A day without one (a
    holiday, or last night's not out yet) answers 403, like a refusal, not
    404, so only the indexes named in the quarter's folder listing
    (index.json) are asked for. The day's so far are in
    the "latest filings" feed (getcurrent), whose type=4 also matches 424B
    and 40-F, and which lists a Form 4 twice (issuer and reporting owner).
    Such a filing is read whole (the .txt under any filer's CIK), the
    Form 4 XML between its <XML> tags.
"""

import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

from .base import Connector, ConnectorError, Field, InsiderTrades

log = logging.getLogger("open-dashboard")

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/"
ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data/"
DAILY_INDEX_URL = "https://www.sec.gov/Archives/edgar/daily-index/"
CURRENT_URL = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb="
               "&owner=include&count=100&output=atom&start=")
CURRENT_PAGES = 60          # 100 a page; a busy day is a few thousand
PUBLISHED_TTL_S = 30 * 60   # a quarter's list of daily indexes, read again after this
CURRENT_TTL_S = 5 * 60
ATOM = "{http://www.w3.org/2005/Atom}"
# A daily form index line: form, company, CIK, YYYYMMDD, edgar/data/CIK/ACCESSION.txt
INDEX_LINE = re.compile(r"^(4|4/A)\s+.*?\s(\d+)\s+(\d{8})\s+edgar/data/\d+/(\d{10}-\d{2}-\d{6})\.txt\s*$")
ACCESSION = re.compile(r"(\d{10}-\d{2}-\d{6})")
FORMS = ("4", "4/A")
TIMEOUT_S = 20
# Under the SEC's 10 a second, with room for its clock and ours.
MIN_GAP_S = 0.125
WORKERS = 4
# Filings read for one call at most: a busy company files hundreds a year,
# and each is a request. The rest are counted in "more".
MAX_FILINGS = 120
TICKERS_TTL_S = 24 * 3600
SUBMISSIONS_TTL_S = 10 * 60
MAX_CACHED_FILINGS = 20000
PLAN = re.compile(r"10b\s*-?\s*5\s*[-\u2010\u2011\u2013\u2014]\s*1", re.I)   # 10b5-1, 10b-5-1, en dash...


class SecEdgarConnector(Connector, InsiderTrades):
    name = "sec_edgar"
    title = "SEC EDGAR (insider filings)"
    website = "https://www.sec.gov/os/accessing-edgar-data"
    notes = ("Free and keyless: the SEC only asks for a contact email, sent with every request, "
             "and no more than 10 requests a second: this asks 8 at most.",
             "Form 4s are due two business days after a trade, so this lags the market.")
    fields = (
        Field("contact", "Your email (the SEC asks every app for one)", env="SEC_EDGAR_CONTACT"),
    )

    def __init__(self, settings: dict):
        contact = (settings.get("contact") or "").strip()
        if not contact:
            raise ValueError("SEC EDGAR needs a contact email: the SEC refuses requests without one")
        self._http = requests.Session()
        self._http.headers.update({"User-Agent": f"OpenDashboard {contact}",
                                   "Accept-Encoding": "gzip, deflate"})
        self._gap_lock = threading.Lock()
        self._next_at = 0.0
        self._cache_lock = threading.Lock()
        self._tickers: tuple[float, dict] | None = None
        # cik -> (when, (its Form 4s, filed since)): read again for a longer window
        self._submissions: dict[int, tuple[float, tuple[list[dict], date]]] = {}
        self._filings: dict[str, list[dict]] = {}   # accession -> its trades; filings never change
        self._daily: dict[str, list[dict]] = {}   # YYYYMMDD -> its Form 4s; a published index never changes
        self._published: dict[tuple[int, int], tuple[float, set[str]]] = {}   # (year, quarter) -> index names
        self._current: tuple[float, date, list[dict]] | None = None   # (when, back to, Form 4s)

    def check(self) -> str:
        found = self._ticker_map().get("AAPL")
        if not found:
            raise ConnectorError("the SEC's ticker list came back without AAPL")
        recent = self._filing_list(found[0], date.today() - timedelta(days=30))
        return f"{len(self._ticker_map())} tickers listed; {len(recent)} AAPL Form 4s in 30 days"

    def insider_trades(self, symbol: str, days: int) -> dict:
        found = self._ticker_map().get(_ticker(symbol))
        if not found:
            return {"company": None, "cik": None, "more": 0, "trades": []}
        cik, company = found
        filings = self._filing_list(cik, date.today() - timedelta(days=max(1, days)))
        read, more = filings[:MAX_FILINGS], max(0, len(filings) - MAX_FILINGS)
        with ThreadPoolExecutor(WORKERS) as pool:
            parsed = list(pool.map(lambda f: self._filing_trades(cik, f), read))
        return {"company": company, "cik": cik, "more": more,
                "trades": [t for trades in parsed for t in trades]}

    def market_filings(self, since: date) -> list[dict]:
        found: dict[str, dict] = {}
        day, today = since, date.today()
        while day < today:   # today's index comes out at night; the feed has today
            if day.weekday() < 5 and f"form.{day:%Y%m%d}.idx" in self._published_indexes(day):
                for f in self._daily_index(day):
                    found.setdefault(f["accession"], f)
            day += timedelta(days=1)
        try:
            for f in self._latest(since):
                found.setdefault(f["accession"], f)
        except ConnectorError as e:
            # The daily indexes still answer for the days before today.
            log.warning("SEC latest filings: %s", e)
        return sorted((f for f in found.values() if f["filed"] >= since.isoformat()),
                      key=lambda f: (f["filed"], f["accession"]), reverse=True)

    def market_filing_trades(self, filing: dict) -> list[dict]:
        acc = filing["accession"]
        kept = self.keep.get("market", acc) if self.keep else None
        if kept is not None:
            return kept
        res = self._get(f"{ARCHIVES_URL}{filing['cik']}/{acc}.txt")
        text = res.content
        start, end = text.find(b"<XML>"), text.find(b"</XML>")
        if start < 0 or end < start:
            raise ConnectorError(f"SEC filing {acc}: no Form 4 XML in it")
        try:
            root = ET.fromstring(text[start + 5:end].strip())
        except ET.ParseError:
            raise ConnectorError(f"SEC filing {acc}: not XML") from None
        folder = f"{ARCHIVES_URL}{filing['cik']}/{acc.replace('-', '')}/"
        trades = parse_form4(root, filed=filing["filed"], amendment=filing["form"].endswith("/A"),
                             url=f"{folder}{acc}-index.htm")
        symbol = (_text(root, "issuer/issuerTradingSymbol") or "").upper()
        company = _text(root, "issuer/issuerName") or ""
        for t in trades:
            t["symbol"], t["company"] = symbol, company
        if self.keep:
            self.keep.put("market", acc, filing["filed"], trades)
        return trades

    # -- EDGAR --------------------------------------------------------------

    def _published_indexes(self, day: date) -> set[str]:
        """The daily form indexes published so far in `day`'s quarter, by
        file name (form.20261016.idx)."""
        key = (day.year, (day.month - 1) // 3 + 1)
        with self._cache_lock:
            hit = self._published.get(key)
        if hit and time.time() - hit[0] < PUBLISHED_TTL_S:
            return hit[1]
        try:
            body = self._json(f"{DAILY_INDEX_URL}{key[0]}/QTR{key[1]}/index.json")
        except ConnectorError as e:
            if "has nothing at" not in str(e):
                raise
            body = {"directory": {"item": []}}   # a quarter not yet begun
        try:
            names = {str(item.get("name")) for item in body["directory"]["item"]}
        except (KeyError, TypeError, AttributeError):
            raise ConnectorError("SEC daily index listing: not in the expected shape") from None
        with self._cache_lock:
            self._published[key] = (time.time(), names)
        return names

    def _daily_index(self, day: date) -> list[dict]:
        """One past day's Form 4s from its daily form index, which must be
        published (_published_indexes)."""
        key = day.strftime("%Y%m%d")
        with self._cache_lock:
            if key in self._daily:
                return self._daily[key]
        url = f"{DAILY_INDEX_URL}{day.year}/QTR{(day.month - 1) // 3 + 1}/form.{key}.idx"
        text = self._get(url).content.decode("latin-1")
        out = []
        for line in text.splitlines():
            m = INDEX_LINE.match(line)
            if m:
                form, cik, filed, acc = m.groups()
                out.append({"accession": acc, "cik": int(cik), "form": form,
                            "filed": f"{filed[:4]}-{filed[4:6]}-{filed[6:]}"})
        with self._cache_lock:
            self._daily[key] = out
        return out

    def _latest(self, since: date) -> list[dict]:
        """The Form 4s in the SEC's latest-filings feed back to `since`."""
        with self._cache_lock:
            hit = self._current
        if hit and time.time() - hit[0] < CURRENT_TTL_S and hit[1] <= since:
            return hit[2]
        out: list[dict] = []
        for page in range(CURRENT_PAGES):
            body = self._get(CURRENT_URL + str(page * 100)).content
            try:
                entries = ET.fromstring(body).findall(f"{ATOM}entry")
            except ET.ParseError:
                raise ConnectorError("SEC latest filings: not the expected feed") from None
            oldest = None
            for e in entries:
                category = e.find(f"{ATOM}category")
                form = category.get("term", "") if category is not None else ""
                updated = (e.findtext(f"{ATOM}updated") or "")[:10]
                link = e.find(f"{ATOM}link")
                href = link.get("href", "") if link is not None else ""
                acc = ACCESSION.search(e.findtext(f"{ATOM}id") or "") or ACCESSION.search(href)
                cik = re.search(r"/edgar/data/(\d+)/", href)
                oldest = updated or oldest
                if form in FORMS and acc and cik and updated:
                    out.append({"accession": acc.group(1), "cik": int(cik.group(1)), "form": form,
                                "filed": updated})
            if len(entries) < 100 or (oldest and oldest < since.isoformat()):
                break
        with self._cache_lock:
            self._current = (time.time(), since, out)
        return out

    def _ticker_map(self) -> dict[str, tuple[int, str]]:
        """ticker -> (cik, company name)."""
        with self._cache_lock:
            if self._tickers and time.time() - self._tickers[0] < TICKERS_TTL_S:
                return self._tickers[1]
        raw = self._json(TICKERS_URL)
        try:
            rows = raw.values() if isinstance(raw, dict) else raw
            tickers = {str(r["ticker"]).upper(): (int(r["cik_str"]), str(r.get("title") or ""))
                       for r in rows}
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ConnectorError("SEC ticker list: not in the expected shape") from None
        with self._cache_lock:
            self._tickers = (time.time(), tickers)
        return tickers

    def _filing_list(self, cik: int, since: date) -> list[dict]:
        """The company's Form 4s filed on or after `since`, newest first:
        {accession, filed, form, document}."""
        with self._cache_lock:
            hit = self._submissions.get(cik)
        if hit and time.time() - hit[0] < SUBMISSIONS_TTL_S and hit[1][1] <= since:
            listed = hit[1][0]
        else:
            listed = self._read_submissions(cik, since)
            with self._cache_lock:
                self._submissions[cik] = (time.time(), (listed, since))
        return [f for f in listed if f["filed"] >= since.isoformat()]

    def _read_submissions(self, cik: int, since: date) -> list[dict]:
        body = self._json(f"{SUBMISSIONS_URL}CIK{cik:010d}.json")
        filings = body.get("filings") if isinstance(body, dict) else None
        if not isinstance(filings, dict):
            raise ConnectorError(f"SEC submissions for CIK {cik}: not in the expected shape")
        recent = filings.get("recent") or {}
        out = _columns(recent)
        # Older filings, when the window reaches past "recent" (whose dates,
        # every form's, are the newest).
        dates = recent.get("filingDate") or []
        if dates and min(dates) > since.isoformat():
            for extra in filings.get("files") or []:
                if str(extra.get("filingTo") or "") >= since.isoformat():
                    out += _columns(self._json(SUBMISSIONS_URL + str(extra.get("name"))))
        return sorted(out, key=lambda f: f["filed"], reverse=True)

    def _filing_trades(self, cik: int, filing: dict) -> list[dict]:
        acc = filing["accession"]
        with self._cache_lock:
            if acc in self._filings:
                return self._filings[acc]
        trades = self.keep.get("company", acc) if self.keep else None
        if trades is not None:
            with self._cache_lock:
                self._filings[acc] = trades
            return trades
        folder = f"{ARCHIVES_URL}{cik}/{acc.replace('-', '')}/"
        document = filing["document"]
        raw = document.rsplit("/", 1)[-1]   # the XML behind the XSL page
        res = self._get(folder + raw)
        try:
            root = ET.fromstring(res.content)
        except ET.ParseError:
            raise ConnectorError(f"SEC filing {acc}: not XML") from None
        trades = parse_form4(root, filed=filing["filed"], amendment=filing["form"].endswith("/A"),
                             url=folder + document)
        if self.keep:
            self.keep.put("company", acc, filing["filed"], trades)
        with self._cache_lock:
            if len(self._filings) >= MAX_CACHED_FILINGS:
                self._filings.clear()
            self._filings[acc] = trades
        return trades

    # -- plumbing -----------------------------------------------------------

    def _wait_turn(self) -> None:
        with self._gap_lock:
            now = time.monotonic()
            at = max(now, self._next_at)
            self._next_at = at + MIN_GAP_S
        if at > now:
            time.sleep(at - now)

    def _get(self, url: str):
        self._wait_turn()
        try:
            res = self._http.get(url, timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"SEC EDGAR unreachable: {e}") from None
        if res.status_code == 404:
            raise ConnectorError(f"SEC EDGAR has nothing at {url}")
        if res.status_code in (403, 429):
            raise ConnectorError(f"SEC EDGAR refused ({res.status_code}): check the contact email, "
                                 "or wait a few minutes if it was asked too often")
        if res.status_code != 200:
            raise ConnectorError(f"SEC EDGAR answered {res.status_code} for {url}")
        return res

    def _json(self, url: str):
        try:
            return self._get(url).json()
        except ValueError:
            raise ConnectorError(f"SEC EDGAR {url}: not JSON") from None


def _ticker(symbol: str) -> str:
    """The SEC's spelling of a ticker: BRK.B and BRK/B are BRK-B."""
    return symbol.strip().upper().replace(".", "-").replace("/", "-")


def _columns(block: dict) -> list[dict]:
    """A submissions block (one list per field) as Form 4 rows."""
    try:
        rows = zip(block["accessionNumber"], block["filingDate"], block["form"], block["primaryDocument"])
        return [{"accession": a, "filed": d, "form": f, "document": doc}
                for a, d, f, doc in rows if f in FORMS and doc]
    except (KeyError, TypeError):
        raise ConnectorError("SEC submissions: not in the expected shape") from None


# -- Form 4 --------------------------------------------------------------------

def _text(el, path: str) -> str | None:
    """A Form 4 value: path/value, or path's own text. None when absent or
    only a footnote."""
    if el is None:
        return None
    found = el.find(path)
    if found is None:
        return None
    inner = found.find("value")
    text = (inner if inner is not None else found).text
    return text.strip() if text and text.strip() else None


def _number(el, path: str) -> float | None:
    text = _text(el, path)
    try:
        return float(text.replace(",", "")) if text is not None else None
    except ValueError:
        return None


def _true(el, path: str) -> bool:
    return (_text(el, path) or "").lower() in ("1", "true")


def _role(rel) -> str:
    roles = []
    if _true(rel, "isOfficer"):
        roles.append(_text(rel, "officerTitle") or "Officer")
    if _true(rel, "isDirector"):
        roles.append("Director")
    if _true(rel, "isTenPercentOwner"):
        roles.append("10% owner")
    if _true(rel, "isOther"):
        roles.append(_text(rel, "otherText") or "Other")
    return ", ".join(roles)


def parse_form4(root, filed: str, amendment: bool, url: str) -> list[dict]:
    """Every transaction in one Form 4's XML (its ownershipDocument), in
    the shape InsiderTrades.insider_trades gives. Holdings reported without
    a transaction are left out."""
    owners = root.findall("reportingOwner")
    insider = "; ".join(n for n in (_text(o, "reportingOwnerId/rptOwnerName") for o in owners) if n)
    role = "; ".join(dict.fromkeys(r for r in (_role(o.find("reportingOwnerRelationship")) for o in owners) if r))
    plan_box = _true(root, "aff10b5One") or bool(PLAN.search(_text(root, "remarks") or ""))
    footnotes = {f.get("id"): (f.text or "") for f in root.iter("footnote")}

    out = []
    for derivative, table, row in (("0", "nonDerivativeTable", "nonDerivativeTransaction"),
                                   ("1", "derivativeTable", "derivativeTransaction")):
        for t in root.findall(f"{table}/{row}"):
            code = _text(t, "transactionCoding/transactionCode")
            shares = _number(t, "transactionAmounts/transactionShares")
            if not code or shares is None:
                continue
            noted = " ".join(footnotes.get(f.get("id"), "") for f in t.iter("footnoteId"))
            out.append({
                "filed": filed,
                "date": (_text(t, "transactionDate") or filed)[:10],
                "insider": insider,
                "role": role,
                "code": code.upper(),
                "acquired": _text(t, "transactionAmounts/transactionAcquiredDisposedCode") == "A",
                "shares": shares,
                "price": _number(t, "transactionAmounts/transactionPricePerShare"),
                "owned_after": _number(t, "postTransactionAmounts/sharesOwnedFollowingTransaction"),
                "direct": _text(t, "ownershipNature/directOrIndirectOwnership") != "I",
                "derivative": derivative == "1",
                "security": _text(t, "securityTitle") or "",
                "planned": plan_box or bool(PLAN.search(noted)),
                "amendment": amendment,
                "url": url,
            })
    return out
