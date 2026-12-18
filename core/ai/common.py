"""What every part shares: how much of each goes with a question (Detail),
the number formats, and the selection line."""

from dataclasses import dataclass
from datetime import date, datetime

from core.sessions import (AFTER_HOURS_END_MINUTE, ET, PREMARKET_MINUTE, SESSION_OPEN_MINUTE, is_future,
                           is_market_hours, now_et)


# Strikes listed for GEX and the chain: the ones nearest spot.
CONTEXT_STRIKES = 15
# Flow: the busiest strikes, the largest orders, and how far back "recent" goes.
FLOW_STRIKES = 10
FLOW_ORDERS = 10
FLOW_RECENT_MINUTES = 30
# Flow by expiration: the busiest strikes listed under each expiration (this
# many by contracts, and as many again by premium when they differ), and
# how many of the most bullish and most bearish expirations are named.
FLOW_EXP_STRIKES = 2
FLOW_EXP_LEADERS = 3
# Flow: the earlier recorded sessions set beside today's, each up to the
# same time of day, so the model can say whether today is unusual.
FLOW_SESSIONS = 3
# Open interest change: the nearest expirations listed, and the contracts
# whose open interest moved most.
OI_EXPIRATIONS = 12
OI_CONTRACTS = 15
# Under this share of contracts changed, the later snapshot was likely taken
# before the overnight figures came out.
OI_STALE_SHARE = 0.02
# Insiders: the filing window, and the open-market trades listed one by one.
INSIDER_DAYS = 90
INSIDER_TRADES = 25   # orders, each one's fills put together
# The whole market: the largest each side, and the companies where more than
# one insider bought or sold.
MARKET_TRADES = 25
MARKET_COMPANIES = 10
# News: the window, how many headlines, and how much of each one goes.
NEWS_DAYS = 7
NEWS_ITEMS = 30
NEWS_HEADLINE_CHARS = 200
NEWS_SUMMARY_CHARS = 150
# Earnings: how far ahead the next report is looked for, and quarters back.
EARNINGS_AHEAD_DAYS = 120
EARNINGS_QUARTERS = 4
# Event odds: the busiest events of each group (Fed, economy, Treasuries,
# oil, ...), so a busy group can't crowd out the rest, and the outcomes listed
# under each (the likeliest, kept in the market's order).
ODDS_EVENTS = 3
ODDS_OUTCOMES = 8
# Economic calendar: from this week's Monday to this many days ahead.
ECONOMIC_DAYS = 7



@dataclass(frozen=True)
class Detail:
    """How much of each part goes with a question: the AI tab's Data switch.
    `strikes` None means every strike with open interest or volume."""
    strikes: int | None
    flow_strikes: int
    flow_orders: int
    flow_blocks: int | None      # minutes in each block of the session listed, None for none
    flow_exp_strikes: int        # busiest strikes listed under each expiration
    oi_expirations: int | None   # nearest expirations listed for the OI change, None for all
    oi_contracts: int            # contracts whose open interest moved most
    insider_trades: int
    market_trades: int
    market_companies: int
    news_items: int
    news_headline_chars: int
    news_summary_chars: int
    earnings_quarters: int
    odds_events: int = ODDS_EVENTS        # per group
    odds_outcomes: int = ODDS_OUTCOMES
    economic_days: int = ECONOMIC_DAYS
    flow_sessions: int = FLOW_SESSIONS    # earlier sessions beside today's flow


# Fits any model: a few thousand tokens. The default.
STANDARD = Detail(strikes=CONTEXT_STRIKES, flow_strikes=FLOW_STRIKES, flow_orders=FLOW_ORDERS,
                  flow_blocks=None, flow_exp_strikes=FLOW_EXP_STRIKES,
                  oi_expirations=OI_EXPIRATIONS, oi_contracts=OI_CONTRACTS, insider_trades=INSIDER_TRADES, market_trades=MARKET_TRADES,
                  market_companies=MARKET_COMPANIES, news_items=NEWS_ITEMS,
                  news_headline_chars=NEWS_HEADLINE_CHARS, news_summary_chars=NEWS_SUMMARY_CHARS,
                  earnings_quarters=EARNINGS_QUARTERS)
# For models that read long contexts (cloud ones read 200k tokens and more):
# tens of thousands of tokens for a busy index's 0DTE. Strikes with no open
# interest and no volume are still left out: nothing to read in them.
FULL = Detail(strikes=None, flow_strikes=30, flow_orders=30, flow_blocks=30, flow_exp_strikes=6,
              oi_expirations=None, oi_contracts=50,
              insider_trades=100,
              market_trades=50, market_companies=25, news_items=100, news_headline_chars=300,
              news_summary_chars=2_000, earnings_quarters=8, odds_events=10, odds_outcomes=30,
              economic_days=14, flow_sessions=5)
DETAILS = {"standard": STANDARD, "full": FULL}


def detail(name) -> Detail:
    """The Detail a request names; STANDARD for anything else."""
    return DETAILS.get(str(name or "").strip().lower(), STANDARD)


def estimate_tokens(text: str) -> int:
    """Roughly how many tokens `text` is, at about 4 characters a token:
    near enough to see what a question costs, not exact for any model."""
    return (len(text) + 3) // 4


def _num(x, digits=2) -> str:
    return "n/a" if x is None else f"{x:,.{digits}f}"


def _money(x) -> str:
    """Dollars, short: $1.2B, $35.0M, $800K."""
    if x is None:
        return "n/a"
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= div:
            return f"{'-' if x < 0 else ''}${abs(x) / div:.1f}{unit}"
    return f"{'-' if x < 0 else ''}${abs(x):.0f}"


def _strike(k) -> str:
    return _num(k, 0 if float(k).is_integer() else 2)


def _count(n) -> str:
    return f"{int(n):,}"


def _et(ms: int, seconds: bool = False) -> str:
    return datetime.fromtimestamp(ms / 1000, ET).strftime("%H:%M:%S" if seconds else "%H:%M")


def selected(symbol: str, root: str, expiration: str) -> str:
    which = "all (combined)" if expiration == "ALL" else expiration
    return f"Selected in the app: {symbol} options ({root}), expiration {which}."


# When the regular options session ends (index options a little later).
SESSION_CLOSE_MINUTE = 16 * 60


def now_line(symbol: str, expiration: str, now: datetime | None = None) -> str:
    """When the question is asked, for the model: the Eastern date and time,
    where the trading day stands for this symbol, and how far off the
    selected expiration is. Without it the model can't tell how fresh "the
    last 30 minutes" is, or a 0DTE from next month's. Holidays aren't known
    to the app (core/sessions.py), and the line says so."""
    et = (now or now_et()).astimezone(ET)
    minute = et.hour * 60 + et.minute
    if is_future(symbol):
        market = ("The futures session is open (18:00 ET the evening before to 17:00 ET)."
                  if is_market_hours(et, futures=True) else
                  "The futures session is closed (it runs 18:00 ET the evening before to 17:00 ET, "
                  "Sunday evening to Friday).")
    elif et.weekday() > 4:
        market = "It is the weekend: the stock and options markets are closed."
    elif minute < PREMARKET_MINUTE:
        market = "Overnight: the regular options session opens at 09:30 ET."
    elif minute < SESSION_OPEN_MINUTE:
        market = "Pre-market: the regular options session opens at 09:30 ET."
    elif minute < SESSION_CLOSE_MINUTE:
        market = "The regular options session is open (09:30 to 16:00 ET)."
    elif minute < AFTER_HOURS_END_MINUTE:
        market = "After hours: the regular options session closed at 16:00 ET."
    else:
        market = "Evening: the regular options session closed at 16:00 ET and opens again at 09:30 ET."
    line = f"Now: {et:%A %Y-%m-%d, %H:%M} ET. {market} Market holidays aren't known to the app."
    try:
        days = (date.fromisoformat(expiration) - et.date()).days
    except ValueError:
        return line                      # every expiration combined
    if days == 0:
        return line + " The selected expiration is today's (0DTE)."
    if days > 0:
        return line + f" The selected expiration is {days} calendar day{'s' if days != 1 else ''} away."
    return line + f" The selected expiration was {-days} calendar day{'s' if days != -1 else ''} ago."


def combine(head: str, texts: list[str]) -> str:
    """The text sent: the selection, then each part the user ticked, in the
    parts' order (core/ai/parts.py)."""
    return "\n\n".join([head, *texts])


def _outright(rows, legs) -> dict:
    """{strike: [six sides]} from strike rows, spread legs (rows of the same
    shape) taken out."""
    out = {}
    for row in rows:
        acc = out.setdefault(row[0], [0] * 6)
        for i, v in enumerate(_split(row)):
            acc[i] += v
    for row in legs:
        if row[0] in out:
            out[row[0]] = [max(0, a - b) for a, b in zip(out[row[0]], _split(row))]
    return out


def _sides(t) -> str:
    return (f"calls bought {_count(t[0])}, sold {_count(t[1])}, mid or unquoted {_count(t[2])}; "
            f"puts bought {_count(t[3])}, sold {_count(t[4])}, mid or unquoted {_count(t[5])}")


# Positions in a flow row (server/tape.py FLOW_COLUMNS): the strike, then
# contracts by where each print landed, calls then puts.
_SIDES = ("ask", "near_ask", "mid", "near_bid", "bid", "none")


def _split(row: list) -> tuple:
    """(calls bought, sold, unclassified, puts bought, sold, unclassified),
    by the Flow tab's rule: bought = at or near the ask, sold = at or near
    the bid, mid and no-quote prints are their own share, never split."""
    def side(offset):
        v = dict(zip(_SIDES, row[offset:offset + len(_SIDES)]))
        return v["ask"] + v["near_ask"], v["bid"] + v["near_bid"], v["mid"] + v["none"]
    return (*side(1), *side(1 + len(_SIDES)))


def _plain(text: str, limit: int = 80) -> str:
    """A name or title from a filing, on one line and short: it's someone
    else's text going into the prompt."""
    return " ".join(str(text or "").split())[:limit]
