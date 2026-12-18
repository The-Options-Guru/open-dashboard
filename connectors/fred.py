"""FRED (the St. Louis Fed's economic data): when the market-moving US
reports come out, and what the latest ones said, with the user's own free
API key. Provides the economic calendar only.

Checked against a free key (November 2026):
  - FRED lists 150+ releases (county incomes, state claims...); only the
    handful in RELEASES are asked for, each by its release id.
  - release/dates gives a release's official dates, scheduled ones too
    (include_release_dates_with_no_data), but never a time: the times in
    RELEASES are the agencies' fixed ones, New York's.
  - FRED marks "FOMC Press Release" on every day, so the Fed's meetings
    don't come from here (core/fomc.py has them).
  - series/observations with units=pch (% change), pc1 (% from a year
    ago) or chg (change) does the arithmetic. Each observation's
    realtime_start is the day FRED took that value in: the newest one's
    says whether the latest release has reached FRED yet. It lags the
    release by up to an hour (CPI at 8:30 was in at 9:12).
  - The key goes in the api_key parameter (FRED takes no header), so it
    is scrubbed from every error message. A bad key answers 400; over the
    limit (FRED doesn't publish it), 429.
  - Every series here is a US agency's (BLS, BEA, Census, Labor, the Fed),
    free of third-party copyright. FRED's terms want NOTICE shown wherever
    its numbers are, and no use of its name or logo beyond that.
"""

import time
from datetime import date, datetime, timedelta

import requests

from core.sessions import ET
from .base import Connector, ConnectorError, EconomicCalendar, Field, retry_after

BASE_URL = "https://api.stlouisfed.org/fred"
TIMEOUT_S = 20
RATE_LIMIT_BLOCK_S = 60     # after a 429, ask nothing for this long (or its Retry-After, up to 5 min)
SCHEDULE_S = 6 * 3600       # a release's dates are asked for again after this long
NOTICE = "This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."

# (id, FRED release id, name, New York time, impact,
#  readings: (label, series, units, unit shown, divided by))
RELEASES = (
    ("cpi", 10, "CPI (consumer prices)", "08:30", "high",
     (("CPI m/m", "CPIAUCSL", "pch", "%", 1), ("CPI y/y", "CPIAUCSL", "pc1", "%", 1),
      ("Core m/m", "CPILFESL", "pch", "%", 1), ("Core y/y", "CPILFESL", "pc1", "%", 1))),
    ("jobs", 50, "Jobs report (employment situation)", "08:30", "high",
     (("Payrolls", "PAYEMS", "chg", "K", 1), ("Unemployment", "UNRATE", "lin", "%", 1))),
    ("gdp", 53, "GDP", "08:30", "high",
     (("Real GDP, annualized", "A191RL1Q225SBEA", "lin", "%", 1),)),
    ("pce", 54, "PCE prices (personal income and outlays)", "08:30", "high",
     (("PCE m/m", "PCEPI", "pch", "%", 1), ("Core PCE m/m", "PCEPILFE", "pch", "%", 1),
      ("Core PCE y/y", "PCEPILFE", "pc1", "%", 1))),
    ("retail", 9, "Retail sales", "08:30", "high",
     (("Retail sales m/m", "RSAFS", "pch", "%", 1),)),
    ("ppi", 46, "PPI (producer prices)", "08:30", "medium",
     (("PPI m/m", "PPIFIS", "pch", "%", 1), ("PPI y/y", "PPIFIS", "pc1", "%", 1))),
    ("claims", 180, "Jobless claims", "08:30", "medium",
     (("Initial claims", "ICSA", "lin", "K", 1000),)),
    ("durables", 95, "Durable goods orders", "08:30", "medium",
     (("Durable orders m/m", "DGORDER", "pch", "%", 1),)),
    ("starts", 27, "Housing starts", "08:30", "medium",
     (("Starts, annual rate", "HOUST", "lin", "K", 1),)),
    ("industrial", 13, "Industrial production", "09:15", "medium",
     (("Industrial production m/m", "INDPRO", "pch", "%", 1),)),
    ("jolts", 192, "Job openings (JOLTS)", "10:00", "medium",
     (("Job openings", "JTSJOL", "lin", "K", 1),)),
    ("home_sales", 97, "New home sales", "10:00", "medium",
     (("New home sales, annual rate", "HSN1F", "lin", "K", 1),)),
)


class FredConnector(Connector, EconomicCalendar):
    name = "fred"
    title = "FRED (economic calendar)"
    website = "https://fred.stlouisfed.org/docs/api/terms_of_use.html"
    notes = ("The economic calendar on the News tab: CPI, jobs, GDP and the other big US reports, when "
             "they're due and what the latest said. A free key from fred.stlouisfed.org (My Account, API "
             "Keys).", NOTICE)
    notice = NOTICE
    fields = (
        Field("api_key", "API key", secret=True, env="FRED_API_KEY"),
    )

    def __init__(self, settings: dict):
        key = (settings.get("api_key") or "").strip()
        if not key:
            raise ValueError("FRED API key is empty")
        self._key = key
        self._http = requests.Session()
        self._blocked_until = 0.0   # epoch s: after a 429, nothing is asked until then
        self._dates: dict[tuple, tuple[float, list[str]]] = {}   # (release, start, end) -> (asked at, dates)

    def check(self) -> str:
        today = datetime.now(ET).date()
        events = self.economic_events(today, today + timedelta(days=13))
        return f"{len(events)} reports in the next 14 days" + (f", next: {events[0]['name']} on {events[0]['date']}"
                                                              if events else "")

    def economic_events(self, start: date, end: date) -> list[dict]:
        now = datetime.now(ET)
        out = []
        for rid, release, name, at, impact, readings in RELEASES:
            dates = self._release_dates(release, start, end)
            if not dates:
                continue
            values = [r for r in (self._reading(*spec) for spec in readings) if r is not None]
            took_in = max((r.pop("took_in") for r in values), default="")
            done = [d for d in dates if _passed(d, at, now)]
            # The numbers go on one row: the newest release that's happened,
            # or, when none in the range has, the next one ("last time").
            on = done[-1] if done else dates[0]
            for d in dates:
                status = "due" if d not in done else "out" if took_in >= d else "late"
                shown = d == on
                out.append({"id": f"{rid}:{d}", "name": name, "date": d, "time": at, "impact": impact,
                            "status": status, "readings": [dict(r) for r in values] if shown else []})
        out.sort(key=lambda e: (e["date"], e["time"], e["impact"] != "high"))
        return out

    # -- FRED ------------------------------------------------------------------------

    def _release_dates(self, release: int, start: date, end: date) -> list[str]:
        key = (release, start, end)
        hit = self._dates.get(key)
        if hit and time.time() - hit[0] < SCHEDULE_S:
            return hit[1]
        body = self._get("release/dates", {
            "release_id": release, "realtime_start": start.isoformat(), "realtime_end": end.isoformat(),
            "include_release_dates_with_no_data": "true", "sort_order": "asc", "limit": 1000})
        rows = body.get("release_dates") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ConnectorError("FRED release/dates: no release_dates list")
        dates = sorted({str(r.get("date")) for r in rows if isinstance(r, dict)
                        and start.isoformat() <= str(r.get("date")) <= end.isoformat()})
        if len(self._dates) > 200:
            self._dates.clear()
        self._dates[key] = (time.time(), dates)
        return dates

    def _reading(self, label: str, series: str, units: str, unit: str, scale: float) -> dict | None:
        """The newest value and the one before, and the day FRED took the
        newest in; None when the series gives nothing usable."""
        body = self._get("series/observations", {"series_id": series, "units": units,
                                                 "sort_order": "desc", "limit": 2})
        rows = body.get("observations") if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        value = _number(rows[0].get("value"))
        if value is None:
            return None
        previous = _number(rows[1].get("value")) if len(rows) > 1 and isinstance(rows[1], dict) else None
        return {"label": label, "value": round(value / scale, 4),
                "previous": None if previous is None else round(previous / scale, 4), "unit": unit,
                "period": str(rows[0].get("date") or ""), "took_in": str(rows[0].get("realtime_start") or "")}

    def _get(self, path: str, params: dict):
        wait = self._blocked_until - time.time()
        if wait > 0:
            raise ConnectorError(f"FRED {path} skipped: over its rate limit, asking again in {wait:.0f}s")
        try:
            res = self._http.get(f"{BASE_URL}/{path}", params={**params, "api_key": self._key, "file_type": "json"},
                                 timeout=TIMEOUT_S)
        except requests.RequestException as e:
            raise ConnectorError(f"FRED unreachable: {self._scrub(str(e))}") from None
        if res.status_code == 429:
            self._blocked_until = time.time() + retry_after(res, RATE_LIMIT_BLOCK_S)
            raise ConnectorError(f"FRED rate limit reached (429); pausing for {self._blocked_until - time.time():.0f}s")
        if res.status_code in (400, 401, 403):
            why = ""
            try:
                why = str(res.json().get("error_message") or "")
            except ValueError:
                pass
            if "api_key" in why:
                raise ConnectorError("FRED refused the API key: check it on the Connections tab")
            raise ConnectorError(f"FRED {path} answered {res.status_code}: {self._scrub(why)[:200]}")
        if res.status_code != 200:
            raise ConnectorError(f"FRED {path} answered {res.status_code}")
        try:
            return res.json()
        except ValueError:
            raise ConnectorError(f"FRED {path}: not JSON") from None

    def _scrub(self, text: str) -> str:
        return text.replace(self._key, "***")


def _number(v) -> float | None:
    """FRED writes a missing value as "."."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _passed(day: str, at: str, now: datetime) -> bool:
    """Whether a release on `day` at `at` (New York's; "" for no time) has
    happened by `now`."""
    today = now.date().isoformat()
    if day != today:
        return day < today
    return not at or now.strftime("%H:%M") >= at
