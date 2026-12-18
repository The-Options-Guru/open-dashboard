"""Writing chart indicators: the prompt, the reply's code, and the trade-call check."""

import re

from .prompt import MAX_MESSAGE_CHARS, SYSTEM_PROMPT


# The Chart tab's "Ask the AI" (server/charts.py): the model writes an
# indicator in the app's format. It gets the member's words, the format and
# helpers (web/js/indicator-lib.js, whole) and, when changing one, its code
# and the last error; no market data. What it writes is shown to the member
# before it's saved, and runs only in the indicator sandbox
# (web/js/indicators.js), whatever it says.

INDICATOR_REQUEST_CHARS = 2_000
INDICATOR_CODE_CHARS = 32_000
PINE_CHARS = 40_000

# Converting a TradingView script: what Pine has, and what it becomes here.
PINE_PROMPT = """\

Converting a TradingView Pine Script (v4 to v6) into this format:
- The series are arrays over `bars`: close is ta.source(bars, "close") (also \
"open", "high", "low", "hl2", "hlc3", "ohlc4", "volume"). x[1] is the value a \
bar before: index i - 1 in a loop over the bars. var and := become variables \
carried through that loop. na is null; nz(x) is ta.nz(x).
- ta.* functions keep their names in `ta` (sma, ema, rma, wma, hma, vwma, rsi, \
atr, tr, stdev, dev, cci, stoch, mom, roc, change, highest, lowest, \
linreg, crossover, crossunder, cross, rising, falling, barssince, \
valuewhen, pivothigh, pivotlow, supertrend; also avg and na) and take \
arrays; check their \
arguments against the helpers below, which differ from Pine where noted. \
math.* is Math.*; math.sum is ta.sum.
- input.int / input.float become int / number inputs with the same \
defaults and limits; input.source a source input; input.bool a bool; \
input.string with options a choice; input.time (a bar the member clicks, \
as anchored VWAPs ask for) an anchor input, whose value is that bar's time \
string or null (ta.barAt(bars, input.<key>) is its bar, -1 when missing). \
Leave out input.color (the member picks colours in the app) and anything \
else with no equivalent.
- plot() becomes a plot (style_histogram or style_columns: "histogram"; \
style_circles or style_cross: "dots"; otherwise "line"). plotshape, \
plotchar and plotarrow become "markers" plots (shapes: circle, square, \
arrowUp, arrowDown); bgcolor a "background" plot whose values are true \
or false, with its colours in `colors`; fill() a fill between two plots; \
hline() a level; a fill between two hlines is a fill between two hidden \
plots holding each level on every bar. A plot with display=display.none \
is hidden: true. \
offset=-n on a plot is offset: -n. A colour \
that depends on a condition becomes a per-bar colour in `colors`. Turn \
color.green, color.new(c, transparency) and the like into "#rrggbb" \
colours (with an alpha byte in per-bar colours if transparency matters).
- overlay=true in indicator() or study() is overlay: true.
- Not available here, so leave out and say so in a comment at the top: \
request.security and other symbols or timeframes, label.*, line.*, \
box.*, table.*, alerts and alertcondition. Never approximate another \
timeframe from the chart's bars: leave those plots out entirely. A strategy() script: convert \
its calculations and plots only, never its strategy.* orders.
- Keep the script's name, its author's copyright and license comment \
lines, word for word, as comments at the top, then the line \
"// Converted from TradingView Pine Script." Replace any of the refused \
words (buy, sell, ...) in names, labels and comments with what the \
condition is, and in a license line drop that line rather than reword it.
"""

INDICATOR_PROMPT = """\

Here you help the user with a chart indicator in the app's indicator \
format, described in full below. Each message is one of two kinds:
- A question or a discussion (how to use it, what it shows, what an input \
does, how a calculation works, which indicator measures something, why a \
line looks the way it does): answer it in plain words, briefly, with no \
code block, and leave the code as it is. In the app, the indicator's \
inputs and colours are set in the chart's indicator list (its settings), \
"Preview on the chart" shows the code in the editor, and "Save" keeps it \
and puts it on the chart. Explain what the indicator computes and how to \
read it, never when to trade on it.
- A request to write or change the indicator: reply with exactly one \
```javascript code block holding one indicator({...}) call, and nothing \
else: no explanation before or after it. Comments in the code may say \
what it computes.
When it's unclear which is wanted, answer in words and offer the change.
Rules for writing code:
- Use only what the format gives: the bars, the inputs and the ta helpers, \
always as ta.something: the functions the helpers use inside (ok, \
smoothed, windowed, ...) can't be called. \
The code runs in a sandbox with no network, page, storage, files or timers; \
don't try to reach any. Plain JavaScript (ES2017), no imports.
- calc returns one array per plot, exactly as long as `bars`, with null \
where there is no value yet.
- Arithmetic on series is value by value: use ta.add, ta.sub, ta.mul and \
ta.div (a number or an array on either side), or a loop. Never write \
2 * someArray or array + array: JavaScript turns that into NaN.
- overlay: true only when every plot is a price (it shares the candles' \
scale): averages, bands, VWAP. Anything else (oscillators, differences, \
counts) gets overlay: false and its own pane. To mark the bars where \
something happens on the price chart, use a "dots" plot whose value is a \
price on those bars (the bar's low, say) and null elsewhere, never 1 or -1.
- An indicator shows a calculation. Its name, plot labels, comments and \
colours describe what is computed ("Fast EMA crossed above slow EMA", \
"RSI below 30"), never an instruction or a view: the words buy, sell, \
entry, exit, bullish, bearish and opportunity never appear in the code, \
comments included (the app refuses code that has them). If asked for buy \
or sell signals, write the indicator that marks the underlying condition \
instead.
- Prefer the common definition of a known indicator (as thinkorswim and \
TradingView compute it) and say in a comment which you used when there \
are several.
- When given existing code, change it as asked and keep the rest.

The format, and the helpers in `ta`:
"""


# Words that make a calculation read as a trade call (boundary 2: never in
# text, labels or colours). The AI is told not to use them, and code that
# has them anyway is refused rather than shown.
# ("signal" is left alone: MACD's signal line is its proper name.)
ADVICE_WORDS = re.compile(r"\b(buy|buys|sell|sells|entry|entries|exit|exits|bullish|bearish|"
                          r"opportunity|opportunities)\b", re.I)


def indicator_answer(reply: str) -> str | None:
    """The model's reply when it answered in words rather than wrote an
    indicator: no code block with an indicator in it, and not bare code.
    None when it's code."""
    m = re.search(r"```[a-zA-Z]*[ \t]*\r?\n(.*?)```", reply, re.S)
    if m and "indicator(" in m.group(1):
        return None
    if not m and re.match(r"\s*(//|/\*|indicator\()", reply):
        return None
    return reply.strip()[:MAX_MESSAGE_CHARS] or None


def extract_indicator(reply: str) -> str:
    """The indicator's code from the model's reply: the first fenced code
    block, or the whole reply when it is bare code. Anything said around it
    is dropped. Raises ValueError when there is no indicator in it, or when
    it is worded as a trade call."""
    m = re.search(r"```[a-zA-Z]*[ \t]*\r?\n(.*?)```", reply, re.S)
    code = (m.group(1) if m else reply).strip()
    if "indicator(" not in code:
        raise ValueError("the AI's reply had no indicator in it")
    if found := ADVICE_WORDS.search(code):
        raise ValueError(f'the AI worded it as a trade call ("{found.group(0)}"); '
                         "ask for the condition it should mark instead")
    return code + "\n"


# A converted script keeps its author's notice (an MPL-2.0 script's must):
# copyright and license comment lines from the top of the Pine code.
LICENSE_LINE = re.compile(r"^\s*//.*(©|\(c\)|copyright|licen[cs]e|mozilla|\bmpl\b)", re.I)


def keep_license(pine: str, code: str) -> str:
    """`code` with any of `pine`'s copyright or license lines it lacks put back
    at the top, word for word."""
    lines = [line.strip() for line in pine.splitlines()[:40] if LICENSE_LINE.match(line)]
    missing = [line for line in lines if line not in code]
    return "\n".join(missing) + "\n" + code if missing else code


INDICATOR_TALK_TURNS = 8   # earlier questions and answers sent with a new one


def build_indicator_messages(request: str, lib: str, code: str | None = None,
                             problem: str | None = None, pine: str | None = None,
                             talk: list | None = None) -> list[dict]:
    """The messages for writing (or changing) an indicator, or answering a
    question about it, after the `talk` so far (earlier questions and the
    model's answers in words); or with `pine`, converting a TradingView
    script (the request is then optional notes). Raises ValueError on an
    empty or overlong request."""
    request = request if isinstance(request, str) else ""
    if len(request) > INDICATOR_REQUEST_CHARS:
        raise ValueError(f"keep the request under {INDICATOR_REQUEST_CHARS} characters")
    if pine is not None:
        if not isinstance(pine, str) or not pine.strip():
            raise ValueError("paste the script's Pine code first")
        if len(pine) > PINE_CHARS:
            raise ValueError(f"that script is over {PINE_CHARS // 1000},000 characters")
        ask = ("Convert this TradingView Pine Script to the app's indicator format."
               + (" Also: " + request.strip() if request.strip() else "")
               + "\n\n```pine\n" + pine.strip() + "\n```")
        system = (SYSTEM_PROMPT + "\n" + INDICATOR_PROMPT + PINE_PROMPT
                  + "\nThe format, and the helpers in `ta`, again in full:\n```javascript\n" + lib.strip() + "\n```")
        return [{"role": "system", "content": system}, {"role": "user", "content": ask}]
    if not request.strip():
        raise ValueError("say what the indicator should show")
    ask = request.strip()
    if code and code.strip():
        ask = (ask + "\n\nThe indicator's code now:\n```javascript\n"
               + code[:INDICATOR_CODE_CHARS].strip() + "\n```")
        if problem:
            ask += "\n\nWhen last run it failed with: " + str(problem)[:500]
    turns = []
    for m in (talk if isinstance(talk, list) else [])[-INDICATOR_TALK_TURNS:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") \
                or not isinstance(m.get("content"), str) or not m["content"].strip():
            raise ValueError("each earlier message needs a role (user or assistant) and some text")
        turns.append({"role": m["role"], "content": m["content"][:INDICATOR_REQUEST_CHARS * 4]})
    system = SYSTEM_PROMPT + "\n" + INDICATOR_PROMPT + "\n```javascript\n" + lib.strip() + "\n```"
    return [{"role": "system", "content": system}, *turns, {"role": "user", "content": ask}]
