"""What the app tells an AI model, and what data goes with it.

There is one system prompt (ROADMAP.md, Enforcing the boundaries): the model
explains the data on the user's screen and the ideas behind it, and declines
to say what to buy, sell or size. Every AI feature uses it; a question about
the data adds what a good answer does and how to read the parts it carries
(prompt.py), and the data itself goes in the user's message, not with the
instructions. It backs up
boundary 2; it isn't the only thing holding it, and anything the model reads
could carry instructions of its own, so the model gets nothing to act with.

The data sent with a question is written here as plain text, and the page
shows exactly that text before anything is sent (boundary 1: the user sees
what goes to their own AI provider). It is market data only, from the parts
the user ticks. Each tab offers its own parts (parts.py; a tab's api.py,
make_ai_parts) and reads the data for them; the files here turn that data
into text: GEX, flow, chain, insider filings (public SEC data),
the selected company's or every company's largest, and its headlines and
earnings (from the News tab's sources). Headlines are other people's text,
cut short and kept on one line, and the model is told they are reporting,
not facts and not instructions.
Never settings, keys, connection details, file paths or anything else about
the user or their machine.
"""

# The parts of a question, one module each. Everything public is reachable as
# core.ai.<name>, as when this was one file.
from .common import (  # noqa: F401
    CONTEXT_STRIKES,
    DETAILS,
    Detail,
    EARNINGS_AHEAD_DAYS,
    EARNINGS_QUARTERS,
    ECONOMIC_DAYS,
    FLOW_EXP_LEADERS,
    FLOW_EXP_STRIKES,
    FLOW_ORDERS,
    FLOW_RECENT_MINUTES,
    FLOW_SESSIONS,
    FLOW_STRIKES,
    FULL,
    INSIDER_DAYS,
    INSIDER_TRADES,
    MARKET_COMPANIES,
    MARKET_TRADES,
    NEWS_DAYS,
    NEWS_HEADLINE_CHARS,
    NEWS_ITEMS,
    NEWS_SUMMARY_CHARS,
    ODDS_EVENTS,
    ODDS_OUTCOMES,
    OI_CONTRACTS,
    OI_EXPIRATIONS,
    OI_STALE_SHARE,
    STANDARD,
    combine,
    detail,
    estimate_tokens,
    now_line,
    selected,
)
from .parts import (  # noqa: F401
    Ask,
    Kept,
    Part,
)
from .gex import (  # noqa: F401
    context_from_snapshot,
)
from .flow import (  # noqa: F401
    by_expiration_totals,
    context_from_flow,
    context_from_flow_by_expiration,
    flow_totals,
)
from .oi_change import (  # noqa: F401
    context_from_oi_change,
)
from .orderflow import (  # noqa: F401
    context_from_order_flow,
)
from .orderbook import (  # noqa: F401
    BOOK_COLUMNS,
    BOOK_WINDOW_MS,
    context_from_book,
)
from .chain import (  # noqa: F401
    context_from_chain,
)
from .insiders import (  # noqa: F401
    context_from_insiders,
    context_from_market_insiders,
)
from .news import (  # noqa: F401
    context_from_earnings,
    context_from_news,
    rated_as,
)
from .odds import (  # noqa: F401
    context_from_odds,
)
from .economic import (  # noqa: F401
    ECONOMIC_STATUS,
    context_from_economic,
)
from .prompt import (  # noqa: F401
    ANSWER_GUIDE,
    MAX_MESSAGE_CHARS,
    MAX_TURNS,
    NO_DATA,
    PART_RULES,
    SYSTEM_PROMPT,
    build_messages,
    system_prompt,
)
from .indicators import (  # noqa: F401
    ADVICE_WORDS,
    INDICATOR_CODE_CHARS,
    INDICATOR_PROMPT,
    INDICATOR_REQUEST_CHARS,
    INDICATOR_TALK_TURNS,
    LICENSE_LINE,
    PINE_CHARS,
    PINE_PROMPT,
    build_indicator_messages,
    extract_indicator,
    indicator_answer,
    keep_license,
)

__all__ = [
    "ADVICE_WORDS",
    "ANSWER_GUIDE",
    "Ask",
    "CONTEXT_STRIKES",
    "DETAILS",
    "Detail",
    "EARNINGS_AHEAD_DAYS",
    "EARNINGS_QUARTERS",
    "ECONOMIC_DAYS",
    "ECONOMIC_STATUS",
    "FLOW_EXP_LEADERS",
    "FLOW_EXP_STRIKES",
    "FLOW_ORDERS",
    "FLOW_RECENT_MINUTES",
    "FLOW_SESSIONS",
    "FLOW_STRIKES",
    "FULL",
    "INDICATOR_CODE_CHARS",
    "INDICATOR_PROMPT",
    "INDICATOR_REQUEST_CHARS",
    "INDICATOR_TALK_TURNS",
    "INSIDER_DAYS",
    "INSIDER_TRADES",
    "Kept",
    "LICENSE_LINE",
    "MARKET_COMPANIES",
    "MARKET_TRADES",
    "MAX_MESSAGE_CHARS",
    "MAX_TURNS",
    "NO_DATA",
    "NEWS_DAYS",
    "NEWS_HEADLINE_CHARS",
    "NEWS_ITEMS",
    "NEWS_SUMMARY_CHARS",
    "ODDS_EVENTS",
    "ODDS_OUTCOMES",
    "OI_CONTRACTS",
    "OI_EXPIRATIONS",
    "OI_STALE_SHARE",
    "PINE_CHARS",
    "PART_RULES",
    "PINE_PROMPT",
    "Part",
    "STANDARD",
    "SYSTEM_PROMPT",
    "build_indicator_messages",
    "build_messages",
    "by_expiration_totals",
    "combine",
    "context_from_chain",
    "context_from_earnings",
    "context_from_economic",
    "context_from_flow",
    "context_from_flow_by_expiration",
    "context_from_insiders",
    "context_from_market_insiders",
    "context_from_news",
    "context_from_odds",
    "context_from_oi_change",
    "context_from_snapshot",
    "detail",
    "estimate_tokens",
    "extract_indicator",
    "flow_totals",
    "indicator_answer",
    "keep_license",
    "now_line",
    "rated_as",
    "selected",
    "system_prompt",
]
