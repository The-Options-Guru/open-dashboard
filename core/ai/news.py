"""The news and earnings parts: headlines from the News tab's sources, and earnings dates and results."""

from datetime import datetime

from core.sessions import ET
from .common import Detail, EARNINGS_AHEAD_DAYS, FULL, STANDARD, _money, _num, _plain


_HOURS = {"bmo": "before the open", "amc": "after the close", "dmh": "during market hours"}


def _published(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, ET).strftime("%b %d %H:%M ET")


def _cut(text: str, limit: int) -> str:
    """_plain, with "..." when it was cut."""
    whole = _plain(text, 100_000)
    return whole if len(whole) <= limit else whole[:limit].rstrip() + "..."


def context_from_news(items: list[dict] | None, symbol: str, days: int, why_not: str = "",
                      detail: Detail = STANDARD, rated: str | None = None) -> str:
    """The symbol's headlines (News.company_news), newest first, as the News
    tab lists them: when, who, the headline and the start of its summary,
    and, from a source that rates them, the tone about `rated` (the ticker
    the symbol's ratings are under, News.rated_as) with a count of tones.
    None, with `why_not`, when they couldn't be had."""
    if items is None:
        return f"News: {why_not or 'the news source did not answer just now.'}"
    head = (f"News (from the News tab: headlines about {symbol} published in the last {days} days, "
            "newest first; written by news outlets, not checked by the app; summaries cut short).")
    if not items:
        return f"{head}\nNo headlines in this period."
    rated = rated or symbol
    tones = [_tone(n, rated).get("tone") for n in items]
    shown = items[:detail.news_items]
    lines = [head]
    if any(tones):
        counts = ", ".join(f"{tones.count(t)} {t}" for t in ("positive", "neutral", "negative"))
        lines.append(f"Sentiment about {rated} across these {len(items)} headlines (rated by the news source's "
                     f"own model, one rating per headline, not by the app): {counts}"
                     + (f", {tones.count(None)} not rated" if None in tones else "") + ".")
    lines.append(f"The {len(shown)} latest" + (f" of {len(items)}" if len(items) > len(shown) else "") + ":")
    for n in shown:
        headline = _cut(n["headline"], detail.news_headline_chars)
        summary = _cut(n["summary"], detail.news_summary_chars)
        source = _plain(n["source"], 40)
        line = (f"- {_published(n['published'])}" + (f", {source}" if source else "") + f": {headline}"
                + (f" | {summary}" if summary and summary != headline else ""))
        tone = _tone(n, rated)
        if tone.get("tone"):
            # The reasons only in full detail: each is a few sentences.
            why = _cut(tone.get("why") or "", detail.news_summary_chars) if detail is FULL else ""
            line += f" [{rated}: {tone['tone']}" + (f", because: {why}" if why else "") + "]"
        lines.append(line)
    return "\n".join(lines)


def rated_as(news, symbol: str) -> str:
    """News.rated_as(symbol), or the symbol for a source without it."""
    rated = getattr(news, "rated_as", None)
    return rated(symbol) if callable(rated) else (symbol or "").strip().upper()


def _tone(n: dict, ticker: str) -> dict:
    """A headline's rating of `ticker` ({"tone", "why"}), or {}."""
    rating = (n.get("sentiment") or {}).get(ticker)
    return rating if isinstance(rating, dict) else {}


def _quarter(r: dict) -> str:
    return f"Q{r['quarter']} {r['year']}" if r.get("quarter") and r.get("year") else ""


def context_from_earnings(upcoming: list[dict] | None, history: list[dict] | None, symbol: str,
                          why_not: str = "", detail: Detail = STANDARD) -> str:
    """The symbol's next earnings report (EarningsCalendar.earnings) and its
    last quarters against the estimate (earnings_history). None for either,
    with `why_not`, when they couldn't be had."""
    if upcoming is None or history is None:
        return f"Earnings: {why_not or 'the earnings source did not answer just now.'}"
    if not upcoming and not history:
        return (f"Earnings (from the News tab): nothing for {symbol}. Indices, futures and most funds "
                "don't report earnings, and the source may not cover every company.")
    lines = [f"Earnings (from the News tab: the source's earnings calendar) for {symbol}."]
    if upcoming:
        r = upcoming[0]
        when = ", ".join(x for x in (_HOURS.get(r["hour"], "time not given"), _quarter(r)) if x)
        estimates = [f"{label} {fmt(r[key])}" for label, key, fmt in
                     (("EPS estimate", "eps_estimate", _num), ("revenue estimate", "revenue_estimate", _money))
                     if r[key] is not None]
        lines.append(f"Next report: {r['date']}, {when}; "
                     + (", ".join(estimates) if estimates else "no estimate given") + ".")
    else:
        lines.append(f"Next report: none scheduled in the next {EARNINGS_AHEAD_DAYS} days.")
    if history:
        rows = []
        for h in history[:detail.earnings_quarters]:
            surprise = f", surprise {h['surprise_pct']:+.1f}%" if h["surprise_pct"] is not None else ""
            rows.append(f"{_quarter(h) or h['period']} (quarter ended {h['period']}): estimate "
                        f"{_num(h['eps_estimate'])}, reported {_num(h['eps_actual'])}{surprise}")
        lines.append("Last quarters, earnings per share, newest first: " + "; ".join(rows) + ".")
    return "\n".join(lines)
