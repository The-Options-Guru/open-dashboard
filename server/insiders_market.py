"""Every company's open-market insider buys and sells, read in the
background: the Insiders tab's whole-market lists, and what the AI tab
sends when "Insiders, whole market" is ticked. One copy for the app, so
both see the same filings and the SEC is asked once.

The whole market is a thousand or more filings a day, each one request,
and the SEC allows ten a second: reading a day's takes a few minutes. So
it is read newest first, only while someone is looking (a page asks every
few seconds, and reading stops when nobody has for a while), and each look
gets what has been read so far. A filing read is kept in the app's database
(server/store.py InsiderKeep), so a longer window, coming back later, or a
restart reads only what's new.

The filings come from the insider_trades capability (InsiderTrades.
market_filings and market_filing_trades), summed one row per filing and
side (core/insiders.py filing_rows). The largest rows' prices are checked
against the stock's price now (check_prices), and a row whose price looks
misfiled is set aside: one filer's typo would otherwise top the list.
"""

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from connectors import ConnectorError
from core.insiders import filing_rows, misfiled

log = logging.getLogger("open-dashboard")

DAYS = (2, 5)               # business days
LIST_EVERY_S = 5 * 60       # how often the list of filings is read again, for new ones
IDLE_S = 90                 # reading stops when no one has asked for this long
RETRY_S = 5 * 60            # after the SEC failed or refused
BATCH = 20
MAX_KEPT = 50000            # filings held in memory, before starting over (the database keeps them)
REFUSED = "the SEC failed or refused (the reason is in the log); trying again in a few minutes"
CHECKED = 100               # the largest rows a side whose prices are checked
# A ticker a quote can be asked for: Form 4s of companies with no listed
# stock say NONE, N/A or nothing.
_TICKER = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")


def business_days_back(days: int, today: date | None = None) -> date:
    """The first of the last `days` weekdays, today included when it is one."""
    d, n = today or date.today(), 0
    while True:
        if d.weekday() < 5:
            n += 1
            if n >= days:
                return d
        d -= timedelta(days=1)


def ranked(rows: list[dict], plans: bool = True) -> tuple[list[dict], list[dict]]:
    """(buys, sells), each largest value first; without 10b5-1 plan
    trades when `plans` is false."""
    rows = sorted((r for r in rows if plans or not r["planned"]), key=lambda r: r["value"], reverse=True)
    return [r for r in rows if r["code"] == "P"], [r for r in rows if r["code"] == "S"]


def ticker(row: dict) -> str | None:
    t = (row.get("symbol") or "").strip().upper()
    return t if _TICKER.fullmatch(t) and t not in ("NONE", "NA") else None


def check_prices(rows: list[dict], price_now, top: int = CHECKED) -> tuple[list[dict], list[dict], int]:
    """(rows, misfiled, unchecked): `rows` without those whose price looks
    misfiled against the stock's price now (core/insiders.py), those set
    aside with the price as `now`, and how many of the largest `top` a side
    are still to be checked. price_now(symbols) gives the prices it has, in
    the order asked (server/price_check.py PriceCheck.lookup), or None
    when there's no quotes connection: nothing is checked, unchecked 0."""
    largest, side = [], {"P": 0, "S": 0}
    for r in sorted(rows, key=lambda r: r["value"], reverse=True):
        if side.get(r["code"], top) < top:
            side[r["code"]] += 1
            largest.append(r)
    symbols = list(dict.fromkeys(t for t in map(ticker, largest) if t))
    prices = price_now(symbols) if symbols else {}
    if prices is None:
        return rows, [], 0
    kept, aside = [], []
    for r in rows:
        now = prices.get(ticker(r))
        if misfiled(r["price"], now):
            aside.append(r | {"now": now})
        else:
            kept.append(r)
    return kept, aside, sum(1 for s in symbols if s not in prices)


class MarketScan:
    """Reads every company's Form 4s in the background while asked for."""

    def __init__(self):
        self.lock = threading.Lock()
        self.source = None
        self.connector = None
        self.days = DAYS[0]                # the window last asked for
        self.since: date | None = None
        self.listing: list[dict] = []     # the window's filings, newest first
        self.listed_at = 0.0
        self.rows: dict[str, list[dict]] = {}   # accession -> filing_rows; [] when unreadable
        self.asked_at = 0.0
        self.error = ""
        self.failed_at = 0.0
        self.thread: threading.Thread | None = None

    def look(self, source: str, connector, days: int | None = None) -> dict:
        """What has been read of the last `days` business days (the window
        last asked for when None), starting or keeping the reading going:
        {days, since, listed, read, error, scanning, rows}."""
        with self.lock:
            days = days if days in DAYS else self.days
            since = business_days_back(days)
            self.days = days
            if source != self.source or connector is not self.connector:
                self.source, self.connector = source, connector
                self.rows, self.listing, self.listed_at, self.error = {}, [], 0.0, ""
            if since != self.since:
                self.since, self.listed_at = since, 0.0
            self.asked_at = time.time()
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="insiders-market", daemon=True)
                self.thread.start()
            listing = [f for f in self.listing if f["filed"] >= since.isoformat()]
            read = [self.rows[f["accession"]] for f in listing if f["accession"] in self.rows]
            return {"days": days, "since": since.isoformat(), "listed": len(listing), "read": len(read),
                    "error": self.error, "scanning": self.listed_at == 0.0 or len(read) < len(listing),
                    "rows": [r for rows in read for r in rows]}

    def _run(self):
        with ThreadPoolExecutor(4) as pool:
            while self._step(pool):
                pass

    def _step(self, pool) -> bool:
        """One round: list the filings again when due, else read a batch.
        False when no one is looking any more."""
        with self.lock:
            now = time.time()
            if now - self.asked_at > IDLE_S:
                self.thread = None
                return False
            connector, since = self.connector, self.since
            waiting = self.error and now - self.failed_at < RETRY_S
            relist = now - self.listed_at > LIST_EVERY_S
            todo = [f for f in self.listing if f["accession"] not in self.rows][:BATCH]
        if waiting or (not relist and not todo):
            time.sleep(2)
            return True
        try:
            if relist:
                listing = connector.market_filings(since)
                with self.lock:
                    if since == self.since:
                        self.listing, self.listed_at, self.error = listing, time.time(), ""
                    if len(self.rows) > MAX_KEPT:
                        self.rows = {}
                return True
            results = list(pool.map(lambda f: _read(connector, f), todo))
        except ConnectorError as e:
            log.warning("insiders, whole market: %s", e)
            with self.lock:
                self.error, self.failed_at = REFUSED, time.time()
            return True
        with self.lock:
            for f, rows in zip(todo, results):
                self.rows[f["accession"]] = rows or []
            # A filing or two may be odd; most of a batch failing is the SEC.
            if sum(r is None for r in results) > len(todo) // 2:
                self.error, self.failed_at = REFUSED, time.time()
        return True


def _read(connector, filing: dict) -> list[dict] | None:
    try:
        return filing_rows(connector.market_filing_trades(filing))
    except ConnectorError as e:
        log.warning("insiders, filing %s: %s", filing["accession"], e)
        return None
