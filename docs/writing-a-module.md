# Writing a module

A module is one tab (or feature) in its own folder under `modules/`. The app
finds it at startup, draws a tab for it and serves its files; nothing outside
the folder names it. `modules/chain/` is the example: a small option-chain
table written to be copied.

## The rules first

These come from the project's boundaries (ROADMAP.md). A module that breaks
them is not accepted, however good it is.

1. **Show and explain; never advise.** A module displays data and
   conditions the user chose. It never tells anyone what to buy, sell or
   size, in text, labels or colours.
2. **No trading.** Modules reach vendors only through capabilities, and no
   capability can act on an account. Don't work around that (no vendor
   HTTP calls of your own, no keys read from settings).
3. **Nothing leaves the machine.** No calls to outside services except
   through a connection the user configured; no sharing or publishing of
   what a provider sent.
4. **No real data in the repo.** Tests use made-up numbers (see
   `tests/README.md`).

## The folder

    modules/<name>/          lowercase letters, digits and _
      module.toml            what the tab is called and what it needs
      api.py                 optional: backend routes, at /api/m/<name>/
      web/
        panel.html           the tab's content
        <name>.js            scripts and styles, listed in module.toml
        <name>.css

Start by copying `modules/chain/` and renaming it.

## module.toml

```toml
title = "Chain"                 # the tab's label
order = 30                      # tab position, lowest first
tier = "free"                   # "free" or "premium" (the default)
requires = ["option_chains"]    # capabilities it can't work without
optional = ["quotes"]           # ones it uses when connected
scripts = ["chain.js"]          # web/ files, run in this order
styles = ["chain.css"]
```

A premium tab is locked on a free copy: the page says so instead of loading
it, and its routes answer 402 (`server/license.py`). Only the GEX and
Chain tabs are free. Leaving `tier` out makes a tab premium, so a new one is never free by
accident. Your tab's scripts may call a free tab's routes, not the other way
round: a free tab reaching into a premium one would break on a free copy.

The capabilities are the names in `connectors/base.py` (`quotes`, `bars`,
`option_chains`, `trade_stream`, `llm`, `insider_trades`, `news`,
`earnings_calendar`). A module that talks to an AI model
uses `core/ai/prompt.py`'s system prompt and shows the user what it sends; see
`modules/ai/`. When a required one isn't connected, the
tab shows "connect a provider for X" instead of loading, so your code can
assume it's there. A broken `module.toml` or `api.py` leaves only your tab
out, with the reason shown in it; the app still starts.

## api.py: the backend

Define `make_router(ctx)` and return a FastAPI `APIRouter`. Its routes are
served under `/api/m/<name>/`.

```python
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from connectors import ConnectorError, NotConnected
from server import params

def make_router(ctx):
    router = APIRouter()

    @router.get("/chain")
    def chain(request: Request):
        p = params.combo(request, "SPX", "SPXW")      # symbol, root, expiration
        try:
            rows = ctx.connections.get("option_chains").chain(p["symbol"], p["expiration"])
        except ConnectorError:
            return JSONResponse({"error": "data provider unavailable"}, 502)
        return {**p, "contracts": rows}

    return router
```

What `ctx` gives you (`server/modules.py`, `ModuleContext`):

| | |
|---|---|
| `ctx.connections` | `.get(capability)` returns whoever serves it (raises `NotConnected`); `.serving(capability)` gives that connection's id, or None. Ask for a capability, never a vendor. |
| `ctx.store` | The app's database (`server/store.py`). Everything stored is labelled with the connection id it came from. |
| `ctx.settings` | Your own table, `[modules.<name>]` in settings.toml. |
| `ctx.dashboard` | The shared `[dashboard]` defaults (`default_symbol`, ...). |
| `ctx.recording` | What the recorder records. |
| `ctx.jobs` | Background jobs by name: the app's (`"recorder"`) and every tab's own (below). |
| `ctx.ai_parts` | What the tabs offer the AI (below), in the order their text goes. |
| `ctx.premium()` | Whether this copy is premium now. Ask when you need it, not once: signing in changes it. |

### Background jobs and tables of your own

Both live in your folder; nothing in `server/` changes for either.

**A job** is anything your tab keeps running, or keeps one copy of, for as
long as the app is open. Define `make_jobs(ctx)` beside `make_router` and
return `{name: job}`:

```python
def make_jobs(ctx):
    return {"mine_watch": Watch(ctx.connections, ctx.store)}

def make_router(ctx):
    watch = ctx.jobs.get("mine_watch")
    ...
```

- The app calls `job.start()` when it starts and `job.stop()` when it
  stops, for each job that has them. Run your loop on a daemon thread, and
  catch everything inside it: a job never takes the app down.
- Every tab's jobs are made before any tab's routes, in tab order, and all
  of them are in `ctx.jobs`. So another tab can share your job by name (the
  AI tab reads the Insiders tab's `insiders_market`), and a job can be
  built from an earlier tab's (the Chain tab's open interest follows the
  GEX tab's `gex_watch`).
- Always `ctx.jobs.get(name)`, and work without it when it's None: the tab
  that makes it may have been left out, and a test gives you none.
- A job name can be used once. Prefix yours with your module's name.
- Respect the provider's rate limit: a background job spends the calls the
  tabs need. `server/gex_watch.py` shows the sums.

**What the AI may read**: define `make_ai_parts(ctx)` and return a list of
`core.ai.Part`, one for each thing the user can tick to send with a
question. The AI tab lists whatever the tabs offer; it names none of them.

```python
from core import ai

def make_ai_parts(ctx):
    def notes(ask):                       # ask.symbol, .root, .expiration, .detail, .full
        source = ctx.connections.serving("option_chains")
        if source is None:
            return "Notes: no connection provides option chains."
        return "Notes for " + ask.symbol + ": ..."

    return [ai.Part("mine_notes", "Notes", notes, title="What is sent, in a sentence.")]
```

- **Text, and only market data.** The user is shown exactly this text
  before it goes to their AI provider. Never settings, keys, paths or
  anything about the user or their machine.
- **Say what's missing, don't raise.** No connection, nothing recorded, the
  provider failing: each is a line of text ("Notes: nothing yet"). A part
  that raises is replaced by "couldn't be read" and the question still goes.
- **Read it the way your tab reads it**, from the same connection, so the
  model and the screen agree. Keep the answer a little while with
  `ai.Kept()`: the page reads the text to show it, then the question reads
  it again.
- **Other people's text is cut short and kept on one line** (headlines,
  names from filings): it could carry instructions of its own.
- `default=False` leaves the box unticked (anything slow, or about the
  wider market and not the symbol). `order=` moves the text; without it,
  it sits where your tab does. Return `(text, True)` while the data is
  still being read in the background, and the page asks again.
- `ask=True` puts an **Ask AI** box on your own tab, which sends your
  `ask` parts and nothing else. `starters=(("Describe it", "Describe
  {symbol}'s ..."), ...)` are the questions it offers as buttons:
  `{symbol}` is the selection's. They ask what the data shows or what a
  term means, never what to do about it (rule 1). If your tab shows one
  thing or another, say which parts are on screen: listen for
  `ai:ask-parts` on `document` and set `detail.parts` when `detail.tab` is
  yours, and fire `ai:ask-refresh` when that changes
  (`modules/insiders/web/insiders.js`).
- Keep it short at Standard detail (a few hundred tokens) and send more
  only when `ask.full`.

**A table**: call `ctx.store.ensure(schema)` from `make_jobs` or
`make_router`, with your `CREATE TABLE IF NOT EXISTS` (and index)
statements. It runs every start and runs nothing else, so it can't change
what is already stored: add a column with a new table, or ask. Name tables
after your module, give each a `source` column, and read and write them
with `ctx.store.query()` and `ctx.store.transaction()`.

Habits worth keeping, all in `modules/chain/api.py`:

- **Turn provider failures into an answer.** Catch `ConnectorError` and
  return a 502 with a short message; the details go to the log. Let
  `NotConnected` through: the app answers it with a 503 naming the missing
  capability.
- **Optional capabilities degrade, they don't fail.** Check
  `connections.serving("quotes")` and work without it.
- **Cache briefly when the page polls.** Several windows on the same tab
  each poll; a few seconds of cache makes that one provider call. Key the
  cache by the connection id, so switching connections never serves the
  old one's data.
- **Label anything you store** with `connections.serving(capability)`, and
  read back only that connection's rows.
- **Query parameters:** `server/params.py` cleans symbol, root, expiration
  and session, falling back to defaults on junk.

Modules can only import what the app ships with (`requirements.txt`). An
extra package means changing the app, not just the module; say so if you
need one.

## web/: the page

`panel.html` is put into the tab's panel, then your scripts run in the order
`module.toml` lists them. Plain JavaScript, no build step. Give every id a
prefix of your own (`chainRows`, not `rows`): all tabs share one page.

What a script does, as `modules/chain/web/chain.js` shows:

- **Find your elements**, and return quietly if they aren't there.
- **Follow the shared selection.** The header's symbol, root and
  expiration belong to every tab. Read it once with
  `OpenDashboard.selection()` (null until ready), then follow the
  `od:selection` event on `document`, whose `detail` is
  `{symbol, root, expiration}`. Both are needed: the first selection may be
  announced before or after your script runs.
- **Poll only while on screen.** Every module loads at startup, hidden or
  not. The shell fires `od:tab-shown` (`detail.name`) when a tab comes up;
  your panel's `hidden` says whether it still is; `visibilitychange` says
  when the browser window comes back. Charts drawn while hidden have no
  width, so the shell also fires a window `resize` on every tab switch.
- **Ignore stale replies.** Number each request and drop a reply that
  isn't the latest, or a slow answer for the old symbol overwrites the new
  one.
- **Keep the last good view on an error**, with a note, rather than
  blanking it.
- **Use the shared helpers** rather than writing your own:
  `OpenDashboard.util` (`web/js/util.js`) has `el` (an element with a class
  and text), `svgEl`, `getJSON` (a route's JSON, or an Error with its
  message), `fmtCompact` ("1.23M"), `etClock` and `etDate` (a moment in
  Eastern time) and `sessionLabel` ("Tue 11/10"). Alias what you use at
  the top of your script: `var el = OpenDashboard.util.el;`.

Styles: use the colour tokens from `web/css/app.css` (`--text-secondary`,
`--border`, `--pos`, `--neg`, ...) so the tab works in light and dark
mode, and prefix your classes. Shared pieces you can use as they are:
`section-title`, `filter-row`, `chart-card`, `table-wrap`, `chart-note`,
`stat-row`.

Tabs talk to each other through DOM events on `document`. The shell's are
prefixed `od:`; prefix yours with your module name (`recorder:symbols-changed`).

## Testing it

Add `tests/test_<name>.py`. Load your router against fake connections with
made-up data and call the routes directly; `tests/test_chain_module.py` is
the pattern:

```python
from connectors import Connections
from server.modules import ModuleContext, _load_router, discover

m = next(m for m in discover(ROOT / "modules") if m.name == "chain")
router = _load_router(m, ModuleContext(Connections({"a": fake}, {"option_chains": "a"}), None, {}))
```

Test the failure paths too: the provider failing, an optional capability
missing. Then run the app and look at the tab in a browser: a symbol change,
a tab switch, and a reload.

Run everything with `python -m unittest discover -s tests -t .`.
