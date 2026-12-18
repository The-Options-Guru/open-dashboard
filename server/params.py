"""Query parameters the routes share: symbol, root, expiration, session.

Junk in a query falls back to a sane default rather than an error, so a bad
URL renders the default view.
"""

import re

from fastapi import Request

from core.sessions import is_future, now_et, session_date_of
from core.snapshot import ALL_EXPIRATIONS

_SYMBOL_RE = re.compile(r"[^A-Z0-9./]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def symbol(raw: str | None, fallback: str) -> str:
    """Letters, digits and dots; a future starts with a slash ("/ES"), and
    has no other. Never a colon: snapshot keys are split on it, so an
    exchange written after one ("/ES:XCME") is dropped."""
    cleaned = _SYMBOL_RE.sub("", (raw or "").split(":")[0].strip().upper())
    cleaned = ("/" if cleaned.startswith("/") else "") + cleaned.replace("/", "")
    return cleaned if cleaned.strip("/") else fallback


def combo(request: Request, default_symbol: str, default_root: str) -> dict:
    """symbol/root/expiration. The root defaults to `default_root` for the
    default symbol and to the symbol itself otherwise; the expiration to
    today (ET), or ALL."""
    q = request.query_params
    sym = symbol(q.get("symbol"), default_symbol)
    root = symbol(q.get("root"), default_root if sym == default_symbol else sym)
    exp = (q.get("expiration") or "").strip()
    if exp.upper() == ALL_EXPIRATIONS:
        exp = ALL_EXPIRATIONS
    elif not DATE_RE.match(exp):
        exp = now_et().date().isoformat()
    return {"symbol": sym, "root": root, "expiration": exp}


def upcoming(symbol: str, listed: list[str], now=None) -> list[str]:
    """A symbol's listed expirations, sorted, without a future's that are
    over: tastytrade goes on listing /ES's and /NQ's expired one from the
    18:00 ET start of the next session until about 05:30 the next morning,
    and the selection bar offered it first all evening (2026-11-11). A
    stock's are left as listed: its day rolls at the 09:30 open, and
    yesterday's stays readable overnight by design."""
    listed = sorted(listed)
    if not is_future(symbol):
        return listed
    day = session_date_of(now or now_et(), True)
    return [e for e in listed if e >= day]


def session(request: Request, symbol: str = "") -> str:
    """The session asked for, else the current one (a future's, for one)."""
    s = request.query_params.get("session") or ""
    return s if DATE_RE.match(s) else session_date_of(now_et(), is_future(symbol))


def positive_int(request: Request, name: str) -> int:
    try:
        n = int(float(request.query_params.get(name) or 0))
    except (ValueError, OverflowError):  # "abc", "nan"; "inf"
        return 0
    return n if n > 0 else 0
