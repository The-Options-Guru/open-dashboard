"""What a connector is, and the capabilities one can provide.

A connector is the code for one vendor (Tradier, tastytrade, ...). A
connection is a connector plus the user's own settings and keys; there can be
several at once. core/ and the server ask the registry (connectors/__init__.py)
for a *capability*, never for a vendor, so they don't know who answered.

Each capability is a small mixin class below. A connector subclasses Connector
plus every capability it provides, and translates its vendor's format into the
plain dicts each method documents. New capabilities are added here as features
need them.

There is deliberately no capability for placing, changing or cancelling
orders, and there never will be (ROADMAP.md, boundary 3).
"""

import sys
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date


class ConnectorError(Exception):
    """The vendor failed or refused. The message goes to the local log only."""


class QuotesRefused(ConnectorError):
    """The vendor lists the contracts but won't price them for this account
    (an unfunded tastytrade account, 2026-12-21). `rows` is the chain
    without prices, open interest None, when the call was for a chain: what
    a recorder needs to subscribe. A tab that shows prices treats it as the
    error it is."""

    def __init__(self, message: str, rows: list | None = None):
        super().__init__(message)
        self.rows = rows


# The longest a connector pauses after a rate-limit answer, whatever it asks.
MAX_RATE_LIMIT_PAUSE_S = 300


def recorder_streams(settings: dict, default: int, most: int, title: str) -> int:
    """A connection's `recorder_streams` setting, 1 to `most`. Raises
    ValueError with a message for the member."""
    raw = str(settings.get("recorder_streams") or default).strip()
    try:
        n = int(raw)
    except ValueError:
        raise ValueError(f"{title} recorder streams must be a whole number, 1 to {most}") from None
    if not 1 <= n <= most:
        raise ValueError(f"{title} recorder streams must be 1 to {most}")
    return n


def retry_after(response, default: float) -> float:
    """Seconds to wait after a rate-limit answer (429): its Retry-After
    header when it sends a number of seconds, else `default`, at most
    MAX_RATE_LIMIT_PAUSE_S. A connector asks nothing until then: calling
    straight back into a limit is what gets a key cut off."""
    try:
        seconds = float((getattr(response, "headers", None) or {}).get("Retry-After"))
    except (TypeError, ValueError):
        return default
    return min(max(seconds, 1.0), MAX_RATE_LIMIT_PAUSE_S) if seconds == seconds else default


@dataclass(frozen=True)
class Field:
    """One setting a connector needs, e.g. an API token. Describes it so a
    settings screen can ask for it without knowing the vendor."""
    key: str
    label: str
    secret: bool = False      # never echoed back by the API or the UI
    default: str = ""
    env: str = ""             # environment variable that overrides it, if any
    login: bool = False       # filled by the connector's browser login (BrowserLogin),
                              # never typed; kept like a secret


class Connector(ABC):
    name: str = ""            # registry key, as written in settings.toml
    title: str = ""           # shown to the user
    website: str = ""         # the vendor's site, linked on the Connections page for its terms
    notes: tuple[str, ...] = ()   # how its data differs from other vendors', shown on the Connections page
    fields: tuple[Field, ...] = ()
    # Capabilities a setting turns off, {capability: field key}: a value of 0
    # (the field's default when unset) means the connection doesn't offer it.
    switches: dict[str, str] = {}
    # Capabilities this connector serves only when no other connection offers
    # them, unless the user picks it for them: a partial version that mustn't
    # take a capability from a connection doing it whole just by being first.
    second_choice: tuple[str, ...] = ()
    # The systems it runs on, as sys.platform names them; empty for all. A
    # saved connection elsewhere (settings copied from another computer) is
    # kept but not built, and the Connections page says where it runs.
    platforms: tuple[str, ...] = ()
    platforms_label: str = ""   # "Windows only", for the page
    # Capabilities whose data covers futures ("/ES") and options on them.
    # A future asked of a connection that doesn't cover it goes to one that
    # does (Connections.get with a symbol), so a member who picked a stock
    # broker for quotes still sees the futures another connection records.
    futures_capabilities: frozenset[str] = frozenset()
    # For a source whose option chains are slow to read (each one a
    # subscription per contract, as IBKR's): the most expirations a GEX
    # refresh or the open interest keeper reads at once, and how many chains
    # a GEX refresh reads side by side. None: their own defaults (ten, five).
    max_expirations: int | None = None
    fetch_workers: int | None = None

    def __init__(self, settings: dict):
        """`settings` holds this connection's values for `fields`, already
        defaulted and overridden from the environment. Raise ValueError when
        something required is missing; the message is shown to the user."""

    @classmethod
    def runs_here(cls, platform: str | None = None) -> bool:
        return not cls.platforms or (platform or sys.platform) in cls.platforms

    @classmethod
    def capabilities(cls) -> list[str]:
        """The capabilities this connector provides, from the mixins it uses,
        STOCK_STREAM with any trade stream, and FUTURES_STREAM when that
        carries futures."""
        caps = {c.capability for c in cls.__mro__ if "capability" in vars(c)}
        if "trade_stream" in caps:
            caps.add(STOCK_STREAM)
            if getattr(cls, "streams_futures", False):
                caps.add(FUTURES_STREAM)
        return sorted(caps)

    @classmethod
    def offered(cls, values: dict) -> list[str]:
        """The capabilities a connection with these field values provides:
        capabilities() less any its `switches` turn off."""
        defaults = {f.key: f.default for f in cls.fields}

        def off(cap):
            key = cls.switches.get(cap)
            if key is None:
                return False
            value = str(values.get(key) or defaults.get(key) or "").strip()
            return value in ("", "0")
        return [c for c in cls.capabilities() if not off(c)
                and not (c in (FUTURES_STREAM, STOCK_STREAM) and off("trade_stream"))]

    def check(self) -> str:
        """One small call that proves the connection works (the Connections
        page's Test button), returning what it found, for the user. Raises
        ConnectorError when the vendor fails or refuses. This one uses the
        first capability it can; override it when the vendor has a cheaper
        call, or none of these."""
        if isinstance(self, Quotes):
            q = self.quote("SPY")
            return f"SPY last {q.get('last')}"
        if isinstance(self, OptionChains):
            return f"{len(self.expirations('SPY'))} SPY option expirations listed"
        if isinstance(self, Bars):
            return f"{len(self.bars('SPY', 5))} days of SPY bars"
        return "nothing to test: it provides no capability with a quick call"


class BrowserLogin:
    """Not a capability: how a connector gets its token when the vendor wants
    the user to log in through the browser (OAuth) rather than paste a key.

    The connector's `login=True` field holds what the login gives it (kept in
    the credential store like a key). The Connections page shows a Log in
    button instead of a box for it: the app opens login_url(), the user
    approves on the vendor's site, and pastes back the address the browser
    lands on, which finish_login() trades for the value to keep. A connector
    must still build without that value (so the rest of the list can be
    saved before logging in); its calls then raise ConnectorError saying to
    log in.
    """

    @abstractmethod
    def login_url(self, state: str) -> str:
        """The vendor's login page. `state` is a one-off value the vendor
        sends back on the address, to match it to this login."""

    @abstractmethod
    def finish_login(self, address: str, state: str) -> str:
        """Trade the address the browser landed on (pasted by the user) for
        the value to keep in the login field. Raises ValueError, with a
        message for the user, when the address isn't the right one, and
        ConnectorError when the vendor refuses."""

    @classmethod
    def login_expires(cls, value: str) -> float | None:
        """When a login kept as `value` stops working (epoch seconds), so
        the page can count down to it. None when unknown or not logged in."""
        return None


# -- capabilities --------------------------------------------------------------

class Quotes:
    capability = "quotes"

    @abstractmethod
    def quote(self, symbol: str) -> dict:
        """The latest quote:

            {"last": float|None, "close": float|None, "prevclose": float|None}
        """


class QuoteBoard:
    """Hundreds of stocks' prices at once, for a view of the whole market
    (the Map tab). Only for a vendor that answers for many symbols in one
    call: not one that counts each symbol against a limit of open lines
    (IBKR, TOS RTD), nor one that needs a call a symbol (Cboe, measured
    2026-11-14: it refuses after about 65 quote files, even one a second)."""
    capability = "quote_board"
    # How often it's worth asking again, in seconds: the app keeps a reply
    # this long.
    board_refresh_s = 60
    board_delayed = False     # prices about 15 minutes old

    @abstractmethod
    def quote_board(self, symbols: list[str]) -> dict[str, dict]:
        """The latest price of each of `symbols`, plain stock tickers with a
        dot for a share class ("BRK.B"), keyed as given:

            {"AAPL": {"last": float, "prevclose": float}, ...}

        A symbol the vendor has no price or no previous close for is left
        out, not an error. A vendor that has it adds "market_cap" (float,
        whole dollars). Raises ConnectorError when the vendor fails or
        refuses, or answers for almost none of them.
        """


def board_symbols(symbols: list[str], separator: str) -> dict[str, str]:
    """{the vendor's spelling: the symbol as asked}, for a vendor that writes
    a share class with `separator` ("BRK/B", "BRK-B")."""
    return {s.replace(".", separator): s for s in symbols}


def board_row(last, prevclose) -> dict | None:
    """One quote_board row from a vendor's two numbers, or None when either
    is missing or not a positive price."""
    ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v > 0
             for v in (last, prevclose))
    return {"last": float(last), "prevclose": float(prevclose)} if ok else None


def board_checked(rows: dict, symbols: list[str], title: str) -> dict:
    """`rows`, unless they cover fewer than half of `symbols`: then the
    vendor's answer isn't a board (ConnectorError)."""
    if len(rows) * 2 < len(symbols):
        raise ConnectorError(f"{title} had prices for only {len(rows)} of {len(symbols)} symbols")
    return rows


# Bar sizes a connector can be asked for. The chart builds the rest (3
# minutes, 2 hours, weekly) from these (core/bars.py).
BAR_INTERVALS = ("1min", "5min", "15min", "30min", "daily")


class Bars:
    capability = "bars"
    # The BAR_INTERVALS this vendor sends.
    intervals: tuple[str, ...] = ("5min",)

    @abstractmethod
    def bars(self, symbol: str, days: int, interval: str = "5min",
             extended: bool = False) -> list[dict]:
        """Regular-session bars of `interval` (one of `intervals`) covering
        the last `days` calendar days, or as many as the vendor keeps when
        that's fewer, oldest first. With `extended`, intraday bars outside
        09:30-16:00 too: pre-market and after hours (04:00-20:00 for most
        stocks) and, where the vendor has them, a stock's overnight session
        (20:00-04:00, core/sessions.py in_extended_session; the chart trims
        it off unless asked), a future's overnight session; daily bars are
        the same either way:

            {"t": "2026-10-07T09:30:00", "o": .., "h": .., "l": .., "c": .., "v": ..}

        `t` is the bar's start in Eastern wall-clock time; a daily bar's is
        its session date at midnight ("2026-10-07T00:00:00"). Volume is 0
        for cash indices. An interval not in `intervals` raises ValueError.
        """

    def check_interval(self, interval: str) -> None:
        if interval not in self.intervals:
            raise ValueError(f"{getattr(self, 'title', '') or 'this connection'} has no {interval} bars")


class OptionChains:
    capability = "option_chains"

    @abstractmethod
    def option_roots(self, symbol: str) -> list[str]:
        """Option roots listed on an underlying, e.g. SPX -> ["SPXW", "SPX"]."""

    @abstractmethod
    def expirations(self, symbol: str) -> list[str]:
        """Listed expirations across all roots, ISO dates (YYYY-MM-DD)."""

    @abstractmethod
    def chain(self, symbol: str, expiration: str) -> list[dict]:
        """Every contract for one expiration, all roots:

            {"symbol": "SPXW261009C06500000", "root": "SPXW",
             "expiration": "2026-10-09", "strike": 6500.0, "right": "call"|"put",
             "bid": float, "ask": float, "last": float|None,
             "volume": int, "open_interest": int,
             "vendor_gamma": float|None, "vendor_iv": float|None}

        An expiration with nothing listed gives [], not an error. `symbol` is
        the contract's OCC symbol in compact form: root, YYMMDD, C or P, and
        the strike x 1000 in 8 digits, no spaces. Options on a future have no
        OCC symbol; they get one in the same form, from their root.
        """

    def root_expirations(self, symbol: str) -> dict[str, list[str]]:
        """Which expirations each root lists, {root: [ISO dates]}, every
        root of option_roots() included. SPX's dailies are SPXW's only; the
        monthly on the third Friday is both SPXW's and SPX's. This default
        says every root lists every expiration; a connector that can tell
        them apart overrides it.
        """
        listed = self.expirations(symbol)
        return {root: list(listed) for root in self.option_roots(symbol)}

    def option_terms(self, symbol: str) -> dict:
        """How one contract of `symbol`'s options is sized and priced:

            {"multiplier": float, "futures": bool}

        `multiplier` is the units of the underlying per contract (100 shares;
        50 for an E-mini S&P option). `futures` is true when the underlying
        is a future, so the options are priced off it (Black-76) rather than
        off a stock or index. This default is a stock's or an index's.
        """
        return {"multiplier": 100.0, "futures": False}


class LLM:
    """A language model the user reaches with their own key (an AI provider).
    Text in, text out: no tools, nothing it can call or act with. What goes
    in is decided by the app (core/ai/), and the page shows it first."""
    capability = "llm"
    model: str = ""   # the model replies come from, shown to the user
    # The connection's models in the order to try them: `model` first, then
    # backups for when it fails (the AI tab's fallback, modules/ai/api.py).
    models: tuple[str, ...] = ()

    @abstractmethod
    def chat(self, messages: list[dict], model: str | None = None) -> Iterator[str]:
        """The model's reply to a conversation, as it is written:

            messages: [{"role": "system"|"user"|"assistant", "content": str}, ...]
            model:    which of the provider's models answers; None for `model`

        Yields pieces of the reply's text (never empty strings); joined, they
        are the whole reply. The model's hidden reasoning, if it has any, is
        not part of it. Raises ConnectorError when the provider fails or
        refuses, before the first piece or part way through.
        """

    def model_catalog(self) -> list[dict]:
        """The provider's models for the AI tab's picker; none for a
        provider that can't list them:

            [{"id": str, "name": str, "free": bool,
              "prompt": float, "completion": float}, ...]   # USD per million tokens

        A model may also carry "group": the heading it's listed under, for a
        provider whose models don't divide into free and paid (Ollama's
        local and cloud ones). Grouped models have no price shown.
        """
        return []


class InsiderTrades:
    """What a company's insiders (officers, directors, 10% owners) report
    buying and selling of its stock, from their SEC Form 4 filings."""
    capability = "insider_trades"

    @abstractmethod
    def insider_trades(self, symbol: str, days: int) -> dict:
        """The transactions reported in Form 4s (and amendments) filed in the
        last `days` calendar days, newest filing first:

            {"company": str|None, "cik": int|None, "more": int,
             "trades": [{"filed": "2026-10-01", "date": "2026-09-29",
                         "insider": str, "role": "CEO, Director",
                         "code": "P", "acquired": bool,
                         "shares": float, "price": float|None,
                         "owned_after": float|None, "direct": bool,
                         "derivative": bool, "security": str,
                         "planned": bool, "amendment": bool, "url": str}]}

        `company` is None when no filer has that ticker (an index, say).
        `code` is the SEC's transaction code: P an open-market buy, S a
        sale, A a grant, M an option exercise, F shares withheld for tax...
        `planned` is a sale or buy under a 10b5-1 trading plan. `url` is the
        filing on sec.gov. `more` counts filings in the window left unread,
        when there were too many to read at once.
        """

    # Where filings already read are kept between runs, set by the app
    # (server/store.py InsiderKeep): get(kind, accession) -> trades or None,
    # put(kind, accession, filed, trades), kind "company" or "market". A
    # filing never changes once filed, so one kept is never read again.
    keep = None

    # Every company's filings at once, for the Insiders tab's whole-market
    # view. Optional: a source without them raises ConnectorError.

    def market_filings(self, since: date) -> list[dict]:
        """Every Form 4 (and amendment) filed on or after `since`, by any
        company, newest first: [{"accession": str, "cik": int,
        "filed": "2026-10-01", "form": "4"}]. Listing only; each is read
        with market_filing_trades."""
        raise ConnectorError(f"{type(self).__name__} doesn't list every company's filings")

    def market_filing_trades(self, filing: dict) -> list[dict]:
        """One filing from market_filings, as insider_trades' trades with
        the company added: "symbol" (its ticker as filed, maybe "" or
        "NONE") and "company"."""
        raise ConnectorError(f"{type(self).__name__} doesn't list every company's filings")


class News:
    """Headlines: one company's, or the market's. What a news source wrote,
    linked back to it; the app shows them, it doesn't keep or pass them on."""
    capability = "news"
    # The market feeds market_news offers, (id, label), the first the default.
    categories: tuple[tuple[str, str], ...] = (("general", "Top headlines"),)

    @abstractmethod
    def company_news(self, symbol: str, days: int) -> list[dict]:
        """Headlines about `symbol` published in the last `days` calendar
        days, newest first:

            {"id": str, "published": int, "headline": str, "summary": str,
             "source": str, "url": str, "symbols": ["AAPL", ...]}

        `published` is epoch seconds. `url` is the article (http or https).
        `symbols` are the plain tickers it's tagged with, maybe none. A
        source that rates the story for each ticker adds

             "sentiment": {"AAPL": {"tone": "positive"|"neutral"|"negative",
                                    "why": str}, ...}

        for the tickers it rated (a source that doesn't leaves it out). An
        index (SPX) gets the index's news where the source has it; a symbol
        it has nothing for gives [], not an error.
        """

    @abstractmethod
    def market_news(self, category: str) -> list[dict]:
        """The latest headlines in one of `categories`, newest first, shaped
        like company_news'. An unknown category gives the first one's."""

    def rated_as(self, symbol: str) -> str:
        """The ticker company_news(symbol)'s sentiment about the symbol
        itself is under: the symbol, unless the source looks it up as
        another (an index as its ETF)."""
        return (symbol or "").strip().upper()


class EarningsCalendar:
    """When companies report, and what they reported against the estimate."""
    capability = "earnings_calendar"

    @abstractmethod
    def earnings(self, start: date, end: date, symbol: str | None = None) -> list[dict]:
        """Reports scheduled from `start` to `end` (both included), every
        company's or one symbol's, soonest first:

            {"symbol": str, "date": "2026-11-02", "hour": "bmo"|"amc"|"dmh"|"",
             "quarter": int|None, "year": int|None,
             "eps_estimate": float|None, "eps_actual": float|None,
             "revenue_estimate": float|None, "revenue_actual": float|None}

        `hour` is before the open, after the close, during market hours, or
        not said. An index or a future gives [], not an error.
        """

    @abstractmethod
    def earnings_history(self, symbol: str) -> list[dict]:
        """The last few quarters' earnings per share against the estimate,
        newest first:

            {"period": "2026-06-30", "year": int, "quarter": int,
             "eps_estimate": float|None, "eps_actual": float|None,
             "surprise_pct": float|None}

        `period` is the quarter's end. [] for a symbol with none.
        """


class CompanyProfiles:
    """What a company is: its name, industry and market value. One symbol a
    call, so the app reads them in the background and keeps them
    (server/company_profiles.py)."""
    capability = "company_profiles"
    # Calls a minute the background reading may make, leaving room in the
    # vendor's limit for everything else the connection serves.
    profiles_per_minute = 30

    @abstractmethod
    def company_profile(self, symbol: str) -> dict | None:
        """{"name": str, "industry": str, "market_cap": float|None,
        "currency": str}, `market_cap` in whole units of `currency` (not
        millions). None when the source has no company under the symbol (an
        index, a future, an unknown ticker), not an error.
        """


class EconomicCalendar:
    """When the economic reports that move markets come out (CPI, jobs,
    GDP...), and what the latest ones said. What the agencies published,
    passed through the source; the app shows it, it doesn't keep it."""
    capability = "economic_calendar"
    # The notice the source's terms want shown wherever its numbers are.
    notice = ""

    @abstractmethod
    def economic_events(self, start: date, end: date) -> list[dict]:
        """The reports due from `start` to `end` (both included), soonest
        first:

            {"id": str, "name": str, "date": "2026-11-10", "time": "08:30"|"",
             "impact": "high"|"medium", "status": "out"|"late"|"due",
             "readings": [{"label": str, "value": float|None,
                           "previous": float|None, "unit": "%"|"K"|"",
                           "period": "2026-10-01"}, ...]}

        `time` is New York's. `status`: out (the numbers below are this
        release's), late (its time has passed but the source doesn't have
        them yet: the readings are the release before), due (still to come:
        the readings are the last release's). `period` is the month, quarter
        or week a reading is for. A reading the source can't give is left
        out, not an error.
        """


class EventOdds:
    """Prediction-market odds on coming events (a Fed decision, a CPI print,
    oil's price): what traders there are paying, as a chance. What the
    market says, linked back to it; the app shows it, it doesn't keep or
    pass it on."""
    capability = "event_odds"
    # The groups of events offered, (id, label), the first the default.
    categories: tuple[tuple[str, str], ...] = ()
    # Those the AI tab sends when asked, by id, each under its own heading.
    context_categories: tuple[str, ...] = ()

    @abstractmethod
    def events(self, category: str) -> list[dict]:
        """The open events in one of `categories`, busiest first:

            {"id": str, "title": str, "url": str, "ends": int|None,
             "volume_24h": float, "volume": float,
             "outcomes": [{"id": str, "label": str, "chance": float,
                           "day_change": float|None, "week_change": float|None}, ...]}

        `chance` is 0 to 1; the changes are in the same units, since a day
        and a week ago. `ends` is epoch seconds. `id` of an outcome is what
        odds_history takes. Outcomes come in the market's own order (a
        ladder of rate moves stays a ladder). An unknown category gives the
        first one's.
        """

    @abstractmethod
    def odds_history(self, outcome_id: str, days: int) -> list[dict]:
        """One outcome's chance over the last `days`, oldest first:
        [{"t": epoch seconds, "chance": float}, ...]. [] when there's none."""


# The futures recorder's connection (server/app.py futures_source): a choice
# of its own, so stocks can record from one connection and futures from
# another (Mint, 2026-12-10: NVDA from IBKR, /ES and its options from
# tastytrade). Offered by every connection whose TradeStream streams_futures;
# unless chosen, it follows trade_stream (connectors/__init__.py _routes).
FUTURES_STREAM = "futures_stream"
# The stocks' own prints (footprint, delta, range bars, large prints) from
# another connection than their options' (user, 2026-12-10: options from
# tastytrade or Tradier, a stock's share tape from IBKR, the complete one).
# Unless chosen it follows trade_stream, and one run records both; chosen
# otherwise, a run of its own records only the stocks (record.py
# --stock-trades-only). trade_stream then records the options.
STOCK_STREAM = "stock_stream"


class TradeStream:
    """Live time & sales: every print as it happens, with the quote at the
    moment of the print. What the recorder is built on (recorder/)."""
    capability = "trade_stream"
    # Whether the stream carries futures ("/ES") and their options too: the
    # future's own prints as `stock` events, its options as `option` events
    # under the OCC symbols the connection's chain() gave them.
    streams_futures = False
    # Whether a futures run records the futures' options too. False: only
    # the futures' own prints (IBKR: its few time & sales lines go to the
    # stocks' options, and each future takes one line and a tick-by-tick slot).
    streams_futures_options = True
    # How many streams the recorder may hold open at once on this connection,
    # each a subscription that passes stream_fits (recorder/subscription.py
    # shares the list over them). A member setting where the vendor allows
    # more than one.
    recorder_streams = 1

    @abstractmethod
    def stream_fits(self, symbols: list[str]) -> bool:
        """Whether one subscription can carry all of `symbols` (options and
        underlyings together). Vendors cap a subscription's size; the
        recorder drops the strikes furthest from spot until this is true."""

    @abstractmethod
    async def open_stream(self) -> "StreamSession":
        """Connect. Raises ConnectorError if the vendor refuses."""


class StreamSession(ABC):
    """One open stream connection, from TradeStream.open_stream().

    Events are plain dicts:

        {"kind": "option", "symbol": OCC symbol (as in OptionChains.chain),
         "ts_ms": int, "price": float, "size": int,
         "bid": float|None, "ask": float|None, "exch": str|None,
         "cond": str|None (optional)}
            one option print, with the quote stamped on it at print time;
            `cond` its sale conditions, raw as the vendor sent them, only
            when it sends any (the recorder keeps a share print's)
        {"kind": "stock", same fields}
            one print of an underlying's own shares (SPY, QQQ), same shape
        {"kind": "tick", "symbol": str, "ts_ms": int, "price": float}
            an underlying's price; indices (SPX) arrive only as ticks
        {"kind": "other"}
            a message that is none of these, counted but not used

    `ts_ms` is the exchange time of the print, epoch milliseconds. Sizes are
    positive, prices finite and positive. A vendor's placeholders and
    duplicate copies of one print are the connector's to drop. Prints the
    vendor replays on subscribe are delivered like any other; the caller
    tells them apart by `ts_ms`.
    """

    @abstractmethod
    async def subscribe(self, options: list[str], underlyings: list[str]) -> None:
        """Subscribe to these option contracts and underlyings, replacing any
        earlier subscription on this connection."""

    @abstractmethod
    async def recv(self) -> list[dict]:
        """Wait for the next message and return its events (possibly none).
        Raises ConnectorError when the connection is lost."""

    @abstractmethod
    async def close(self) -> None:
        """Close the connection. Safe to call more than once."""
