"""Options on equity-index futures (/ES, /NQ, /RTY, /MES, /MNQ): which
series might expire on a date, and how their contracts are named.

Neither thinkorswim's RTD nor Schwab's API lists these: there is no chain to
ask for, only contracts to quote. So the connectors that offer them
(tos_rtd, schwab) work out the symbols that might exist from CME's naming,
ask for them, and keep the ones that answer. Both name them the same way,
"./E2AV26C7875" (TOS adds the exchange, ":XCME"); a series here is the
(prefix, suffix) its contracts' symbols are built from.

Also the app-side helpers both use: the compact OCC symbol a contract is
reported under, and the dates and strikes worth asking about.
"""

import math
from datetime import date, timedelta

MONTH_CODES = "FGHJKMNQUVXZ"


class IndexFutureOptions:
    """How one equity-index future's options are named, in TOS and Schwab
    alike, for the series that might expire on a date. CME's codes number each weekday's
    series by its occurrence in the month (E2A: the 2nd Monday), then add
    the expiration's month code and year (E2AV26: the 2nd Monday of Oct
    2026). Found by asking TOS for every code pattern, 2026-10-11:

        /ES   Mon-Thu E{n}A-D, Fri EW{n}, month-end EW, quarterly ES   x50
        /NQ   Mon-Thu Q{n}A-D, Fri QN{n}, month-end QNE, quarterly NQ  x20
        /RTY  Mon R{n}A, Tue R{n}U, Wed-Thu R{n}C-D, Fri R{n}E,
              month-end RTM, quarterly RTO                             x50
        /MES  Mon-Fri MS{n}A-E, Fri also EX{n}, quarterly MES           x5
        /MNQ  Mon-Fri MN{n}A-E, quarterly MNQ                           x2

    The quarterly (third Friday of Mar/Jun/Sep/Dec) is settled in the
    morning and is root `product` here; every other series is settled in
    the afternoon and is root `product`+"W", as SPX's are SPX and SPXW. The
    micros' month-end series weren't found. A day with two afternoon series
    of one future (an end of month on a Friday; /MES's two Fridays) keeps
    the first that is listed, in the order below.

    A Friday holiday moves that Friday's series to the Thursday, keeping the
    Friday's code: 18 June 2027 is Juneteenth, and the June 2027 quarterly
    expires on the 17th. So a Thursday is also asked for the next day's
    Friday codes; the description's own date settles which are real.
    """

    def __init__(self, product, days, multiplier, month_end=None, quarterly=None,
                 exchange="XCME", step=5.0):
        self.product, self.days, self.multiplier = product, days, multiplier
        self.month_end, self.quarterly = month_end, quarterly
        self.exchange, self.step = exchange, step
        self.roots = (f"{product}W", product) if quarterly else (f"{product}W",)

    def series(self, d: date) -> list[tuple[str, str]]:
        """[(root, code)] that might expire on `d`, e.g. ("ESW", "E2AV26")."""
        if d.weekday() > 4:
            return []
        n = (d.day - 1) // 7 + 1
        month = f"{MONTH_CODES[d.month - 1]}{d.year % 100:02d}"
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        last = nxt - timedelta(days=1)
        while last.weekday() > 4:
            last -= timedelta(days=1)
        pm = f"{self.product}W"
        out = []
        if d == last and self.month_end:
            out.append((pm, f"{self.month_end}{month}"))
        out += [(pm, f"{code.format(n=n)}{month}") for code in self.days[d.weekday()]]
        if self.quarterly and d.weekday() == 4 and n == 3 and d.month in (3, 6, 9, 12):
            out.append((self.product, f"{self.quarterly}{month}"))
        if d.weekday() == 3:   # Friday's series, moved here by a holiday
            out += [s for s in self.series(d + timedelta(days=1)) if s not in out]
        return out


# Futures whose options are known here, by the app's symbol.
FUTURES_OPTIONS = {
    "/ES": IndexFutureOptions("ES", (("E{n}A",), ("E{n}B",), ("E{n}C",), ("E{n}D",), ("EW{n}",)),
                              50.0, month_end="EW", quarterly="ES"),
    "/NQ": IndexFutureOptions("NQ", (("Q{n}A",), ("Q{n}B",), ("Q{n}C",), ("Q{n}D",), ("QN{n}",)),
                              20.0, month_end="QNE", quarterly="NQ"),
    "/RTY": IndexFutureOptions("RTY", (("R{n}A",), ("R{n}U",), ("R{n}C",), ("R{n}D",), ("R{n}E",)),
                               50.0, month_end="RTM", quarterly="RTO"),
    "/MES": IndexFutureOptions("MES", (("MS{n}A",), ("MS{n}B",), ("MS{n}C",), ("MS{n}D",),
                                       ("EX{n}", "MS{n}E")), 5.0, quarterly="MES"),
    "/MNQ": IndexFutureOptions("MNQ", (("MN{n}A",), ("MN{n}B",), ("MN{n}C",), ("MN{n}D",),
                                       ("MN{n}E",)), 2.0, quarterly="MNQ"),
}


def series_option(series: tuple[str, str], right: str, strike: float) -> str:
    """A contract's TOS symbol from its series (prefix, suffix):
    ('.SPXW261012', '') -> '.SPXW261012C7810';
    ('./E2AV26', ':XCME') -> './E2AV26P7875:XCME'."""
    return f"{series[0]}{right}{strike_text(strike)}{series[1]}"


def strike_text(strike: float) -> str:
    """6700.0 -> '6700'; 670.5 -> '670.5'."""
    return f"{strike:.3f}".rstrip("0").rstrip(".")


def occ(root: str, expiration: str, right: str, strike: float) -> str:
    """('SPXW', '2026-10-12', 'C', 7810.0) -> 'SPXW261012C07810000'."""
    return f"{root}{expiration[2:4]}{expiration[5:7]}{expiration[8:10]}{right}{round(strike * 1000):08d}"


def candidate_expirations(today: date) -> list[str]:
    """Every date an expiration might fall on, from today: each weekday for
    ten weeks, each Friday for a year and a bit, and for three years each
    month's third Friday (and the Thursday before, for holidays) and last
    weekday (the quarterlies and end-of-month)."""
    out = set()
    for i in range(71):
        d = today + timedelta(days=i)
        if d.weekday() < 5:
            out.add(d)
    for i in range(400):
        d = today + timedelta(days=i)
        if d.weekday() == 4:
            out.add(d)
    y, m = today.year, today.month
    for _ in range(37):
        first = date(y, m, 1)
        third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        last = nxt - timedelta(days=1)
        while last.weekday() > 4:
            last -= timedelta(days=1)
        out.update({third_friday, third_friday - timedelta(days=1), last})
        y, m = nxt.year, nxt.month
    return sorted(d.isoformat() for d in out if d >= today)


def probe_strikes(spot: float) -> list[float]:
    """A few round strikes near spot, one of which every expiration lists.
    The coarse ones are for far quarterlies: /NQ's of Dec 2026 lists 31000
    but not 31200."""
    out = {round(spot / m) * m for m in (1000, 500, 250, 100, 50, 25, 10, 5, 2.5, 1)}
    return sorted(k for k in out if k > 0)


def strike_grid(spot: float, range_pct: float) -> list[float]:
    """Every strike that might be listed within range_pct% of spot."""
    step = 0.5 if spot < 1000 else 5.0
    lo = math.floor(spot * (1 - range_pct / 100) / step) * step
    hi = math.ceil(spot * (1 + range_pct / 100) / step) * step
    n = int(round((hi - lo) / step))
    return [round(lo + i * step, 3) for i in range(n + 1) if lo + i * step > 0]
