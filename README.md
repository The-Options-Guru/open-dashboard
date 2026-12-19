# Open Dashboard

A local options dashboard that works with the data sources you already use:
gamma exposure, levels, heatmaps, aggressor flow, order flow, an option chain
and an AI assistant that explains them, from your broker, free delayed data,
or several sources at once. A trading platform without the trading.

Free and open source (GNU GPL v3). It runs on your machine and uses your own
accounts. Data goes only to the services you connect: your data provider, and
your AI provider if you use the AI tab. Nothing about your data, keys or use
comes to us. It looks for a newer version on this project's GitHub releases,
and the only calls to us are, for members of our Discord server, signing in with Discord (which checks your role
and stores nothing) and the **Chat** tab, which passes the messages you choose
to send on to our Discord server.

> Open Dashboard is a hobby project, provided as is. It gives no financial
> advice and never places trades. See the [terms](LICENSE.md).
>
> Open Dashboard is an independent project. It is not affiliated with, endorsed by or sponsored by any broker, data provider, exchange or AI provider it connects to. Their names and trademarks belong to their owners and are used only to say which services it works with.

![Exposure: levels, walls and the price chart](docs/images/gex-overview-tsla.png)

| | |
|---|---|
| ![Large orders and aggressor flow](docs/images/flow-large-orders-and-aggressor-flow-spx.png) **Flow:** large orders and aggressor flow from the recorded tape | ![Order flow and cumulative delta](docs/images/order-flow-nvda-cumulative-delta.png) **Order flow:** who's buying, cumulative delta |
| ![/ES order book heatmap](docs/images/order-book-es-2-min.png) **Order book:** resting orders and trades | ![Chart with anchored VWAP and Fibonacci](docs/images/chart-es-fibonacci-and-trend-line.png) **Chart:** anchored VWAP, Fibonacci, trend lines |
| ![Ask AI on the Flow tab](docs/images/ask-ai-on-flow-nvda.png) **AI:** ask about what's on screen, with your own AI | ![S&P 500 market map](docs/images/market-map-dark.png) **Market map:** the S&P 500 by sector |

More in [the screenshots](docs/screenshots.md).

## Works with the data sources you already have

Open Dashboard isn't tied to one broker or data vendor. Connect whichever
accounts you have, as many as you like, and mix them: quotes from one,
option chains from another, the live tape from a third. Each tab asks for a
*kind* of data (option chains, quotes, a trade stream), never a vendor, so
everything works with any source that provides it. On the **Connections**
tab, *Who provides what* lets you pick the source for each kind when more
than one can.

No account at all? Start with the free, delayed sources (Cboe, Yahoo) and
add a broker later.

| Source | What it provides | Account |
|---|---|---|
| **tastytrade** | Quotes, price history, option chains, live time & sales (options, stocks and futures) | Brokerage account |
| **Tradier** | Quotes, price history, option chains, live time & sales (options and stocks) | Brokerage account |
| **Interactive Brokers** (IB Gateway) | Quotes, price history, option chains, live time & sales, futures, the order book | Brokerage account |
| **Schwab** | Quotes, price history, option chains | Brokerage account + developer app |
| **thinkorswim** (TOS RTD, Windows) | Quotes and option chains, from your running thinkorswim | Schwab account |
| **Cboe** | Quotes, price history, option chains, delayed | Free, no key |
| **Yahoo Finance** | Quotes, price history, option chains, delayed | Free, no key |
| **Finnhub** | News, earnings calendar, company profiles | Free key |
| **Massive** | News with sentiment | Free key |
| **SEC EDGAR** | Insider filings (Form 4) | Free, your email |
| **FRED** | Economic calendar | Free key |
| **Polymarket** | Prediction-market odds | Free, no key |
| **OpenRouter**, **Ollama**, **Google AI Studio**, **Anthropic**, **OpenAI** | The AI that answers your questions (Ollama can run on your own computer) | Your own key, or free tiers |

Your keys go into your computer's own key store, and the app talks to each
service directly: your data stays between you and your provider, under your
own agreement with them.

**Adding a source** is one file in `connectors/`: say which kinds of data it
provides, and every tab that uses them works with it. See
[docs/writing-a-connector.md](docs/writing-a-connector.md). New tabs are just
as self-contained: [docs/writing-a-module.md](docs/writing-a-module.md).

## Install

Two ways: the **one-click installer** for your system, or **run it from
source** if you want to read, change or build it yourself.

### One-click installers

Download yours from the
[latest release](https://github.com/The-Options-Guru/open-dashboard/releases/latest):

| System | File | Install |
|---|---|---|
| Windows 10/11 | `OpenDashboard-<version>-Windows-Setup.exe` | Double-click it. It installs for your user only, no administrator needed, and adds a Start menu shortcut. |
| Mac (Apple Silicon) | `OpenDashboard-<version>-Mac-Apple-Silicon.dmg` | Open it and drag **Open Dashboard** onto **Applications**. |
| Linux: Ubuntu 24.04+, Mint 22+ and the like | `OpenDashboard-<version>-Linux-Ubuntu-Mint.deb` | Double-click it and choose **Install**. It brings what it needs and adds a menu entry. |
| Other Linux | `OpenDashboard-<version>-Linux-Other.tar.gz` | Unpack it to `~/.local/opt` and run `~/.local/opt/OpenDashboard/OpenDashboard`. Needs WebKitGTK 4.1. |

The installers aren't code-signed yet, so the first run gets a warning:

- **Windows:** SmartScreen says "Windows protected your PC". Choose *More info*,
  then *Run anyway*.
- **Mac:** right-click the app in Applications, choose *Open*, then *Open*
  again (or allow it under System Settings > Privacy & Security).

Installing a newer version over an older one keeps your connections, keys
and data, and the app can update itself from its About tab.

### Run from source

For anyone who wants to tinker: everything the installers ship is in this
repository. You need Python 3.11 or newer (3.12 on Linux) and Git.

```
git clone https://github.com/The-Options-Guru/open-dashboard.git
cd open-dashboard
python -m venv .venv
```

Then, with the lock file for your system:

| System | Install the packages | Start it |
|---|---|---|
| Windows | `.venv\Scripts\pip install --no-deps -r requirements-lock.txt` | `.venv\Scripts\python -m server` |
| Mac | `.venv/bin/pip install --no-deps -r requirements-lock-mac.txt` | `.venv/bin/python -m server` |
| Linux | `sudo apt install libgirepository-2.0-dev libcairo2-dev python3-dev gir1.2-webkit2-4.1`, then `.venv/bin/pip install --no-deps -r requirements-lock-linux.txt` | `.venv/bin/python -m server` |

The tests: `pip install pytest httpx`, then `python -m pytest` (Node runs the
page's JavaScript tests when it's installed). Your own installer:
`python packaging/build.py --installer`, on the system it's for. Adding a tab
or a data source: [docs/writing-a-module.md](docs/writing-a-module.md) and
[docs/writing-a-connector.md](docs/writing-a-connector.md).

### First run

Either way the dashboard opens in its own window; closing it stops the app.
Agree to the terms, then add your accounts on the **Connections** tab. It's
also at http://127.0.0.1:8787/ in your browser while it runs, and with
`window = false` under `[server]` in settings.toml it uses the browser instead.

## Free, and how to support it

Everything is free: every tab, the recorder, watching from your phone and
recording on another computer. If it helps you, please support it on
[Patreon](https://www.patreon.com/cw/Options_Guru), and come say hello in our
[Discord](https://discord.gg/r7a6vawX8c).

One tab needs a sign-in: **Chat**, our Discord server's members' channel
inside the app. Members choose *Sign in with Discord* there; the sign-in
service checks the member role and remembers this PC, rechecking about once a
week. How it works: `server/license.py`.

## Your keys

Add each account on the **Connections** tab: pick the provider, enter your
key, **Test**, **Save**. That's the normal way, for everyone.

- Keys go into Windows Credential Manager (or your OS's own key store),
  encrypted under your login, never into a file. The page never shows a key
  again; it only says whether one is set.
- Removing a connection removes its key. Uninstalling the Windows app asks
  whether to remove your keys and data too.
- The app uses one list of connections at a time: the Connections tab's,
  once you've saved there.

For developers and testing, connections can also be written into
`config/settings.toml` (see `config/settings.example.toml`), or keys set in
environment variables (`TRADIER_TOKEN`, `OPENROUTER_API_KEY`, ...), which win
over the file. Keys in that file are plain text. It is read only until you
first save on the Connections tab, which copies its connections and keys into
the key store and leaves the file untouched: delete the keys from it
yourself afterwards.

Each tab's price chart takes its bars from the connection set for bars;
for a symbol that one can't chart (Tradier has no futures), from another
connection that has bars, such as tastytrade.

**TOS RTD** needs no key. It reads quotes and option chains from
thinkorswim running on the same Windows PC, through the RTD server
thinkorswim installs for Excel, so thinkorswim must be open and logged in.
Its license is for non-professional use. It provides no 5-minute bars and
no time & sales for the recorder, so pair it with another connection for
those. The first time a chain is opened takes a few seconds while
thinkorswim is asked which strikes exist; after that it is live. It
watches the 100 listed strikes nearest the price per expiration (a setting
on the Connections tab), and only their bid, ask, last, volume and open
interest: the IV the Chain tab shows is solved from the bid and ask. It also
reads futures (type `/ES`, `/NQ`, `/CL`, `/ZB`, ...) and the options on the
equity-index futures: `/ES`, `/NQ`, `/RTY`, `/MES`, `/MNQ`, for GEX and the
chain, priced off the future at its own multiplier (50 per point for `/ES`).
As with SPX and SPXW, root `ESW` (`NQW`, ...) is the afternoon-settled
weeklies and month-ends, `ES` (`NQ`, ...) the morning-settled quarterlies.
A future's day runs 18:00 to 17:00 ET, so from Sunday evening the Exposure tab
shows Monday's session and Monday's options as 0DTE, and refreshes while
futures trade.

**IBKR** needs no key either. It reads quotes, option chains and bars from
IB Gateway (or Trader Workstation) open and logged in on the same PC, through
the TWS API, so you log in to IBKR there, never in this app. In IB Gateway's
API settings keep "Read-Only API" ticked and 127.0.0.1 a trusted IP (in TWS,
also tick "Enable ActiveX and Socket Clients"), and on the Connections tab
pick its port: IB Gateway 4001 live, 4002 paper; TWS 7496 live, 7497 paper.
Turning on IB Gateway's auto restart means logging in once a week rather
than every day. Prices come from your own IBKR market data subscriptions
(OPRA for US options, the CBOE index data for SPX); without them they are 15
minutes late, or missing. IBKR streams only about 100 contracts at once, so
chains are read in batches (the strikes and lines settings): a big view such
as GEX on "All" refreshes more slowly than with other sources. It also reads
futures and the options on `/ES`, `/NQ`, `/RTY`, `/MES` and `/MNQ`. Its time &
sales for the recorder is partial: the recorder holds its contracts' lines all
day, so it records only the strikes nearest the money (80 lines, the default,
is about 39 strikes on one chain), and while it records GEX reads chains in
smaller batches. You split your lines between the two on the Connections tab
(0 time & sales lines turns it off), and another connection with time & sales
is used first unless you pick IBKR for it. The recorder connects to IB Gateway
with the next two client IDs. IBKR is also the source for the Flow tab's
order book, from your IBKR depth-of-market subscriptions.

**Yahoo Finance** needs no account or key, for when you have no brokerage
connection yet. It is off until you add it on the Connections tab. It is
unofficial: Yahoo has no API, its terms are for personal use, and it can
stop working whenever Yahoo changes its site. Quotes, option chains and
5-minute bars are delayed (options about 15 minutes) and come without
greeks, so IV and gamma are solved from the bid and ask. No futures, and no
time & sales for the recorder.

## The AI tab

Ask about the data on screen and get an explanation, through your own AI
provider account. Five providers: [OpenRouter](https://openrouter.ai),
one key for many models; add it on the Connections tab and choose a model
(the default, `nvidia/nemotron-3.5-super-vl:free`, costs nothing; if a free
model is busy, pick another on the Connections tab).
[Google AI Studio](https://aistudio.google.com): Google's Gemini models with
your AI Studio key (free with limits, or billed).
[Anthropic](https://console.anthropic.com) (Claude) or
[OpenAI](https://platform.openai.com) (the GPT models behind ChatGPT), each
with your own API key, billed by the token. Or
[Ollama](https://ollama.com): models running on your own computer, with no
key and nothing leaving it, or Ollama's cloud models through the same app
(signed in) or an Ollama API key.

- It explains; it never advises. One set of instructions, the same for
  every question, keeps the model to explaining the data and declining any
  question about what to buy, sell or size. Every reply is marked
  "Analysis, not advice".
- You see what is sent. Tick boxes choose what goes with your questions,
  for the symbol and expiration selected: the **Exposure** tab's levels and
  strikes, the **Flow** tab's recorded buying and selling, order flow and
  largest orders, the **Chain** tab's prices and open interest, and the news,
  insider trades, earnings, economic calendar and odds. The *What is sent*
  box shows the exact text first. Each tab also has an **Ask AI** box for
  questions about that tab alone.
- Only market data goes. Never your keys, settings, files or anything else
  from your computer. The model has no tools: it can't fetch, change or
  trade anything.
- Whether your data provider's terms let you pass its data to an AI service
  is yours to check (see the terms). Free models' providers may keep
  what is sent to them. Nothing is saved in the app; a reload starts a new
  chat.

## Settings (optional)

Most people never need a settings file. The few things with no screen in
the app (the port, recording hours, the starting symbol, the risk-free rate
used in the GEX math) go in `settings.toml`: from source
`config/settings.toml`, installed `%LOCALAPPDATA%\OpenDashboard\config\settings.toml`.
Start from `config/settings.example.toml`, which explains each one. The
About tab shows where your settings, connections and data are. Run from
source, your settings and data stay in this folder (`config/`, `data/`,
`recorder/data/`); set `OPEN_DASHBOARD_HOME` to keep them somewhere else
(`core/paths.py`).

## Recording the tape (optional)

The Flow tab's aggressor-flow chart and large orders come from a recorder that
streams every print with the bid/ask at that moment. The dashboard runs it
for you while it's open, on weekdays, over the hours you set on the
**Recorder** tab (regular, extended or overnight), from the connection that
provides `trade_stream`, for the symbols you add there (nothing until you do).
That tab shows what it's doing, lets you change the symbols and hours, and
keeps the stored tape in check. To record on a computer that stays on and
watch on another, pair them on the About tab (Help: *Recording on another
computer*). See also `recorder/README.md`.

Everything stored is labelled with the connection it came from, so two data
accounts recording the same symbols are kept apart and can be compared; the
Flow tab offers a Source choice when there is more than one.

## Building the installers yourself

On the system you're building for (none can build another's), from a
copy of the source:

    python packaging/build.py --installer

It runs the tests, freezes the app with its own Python, checks that it
starts, and makes the installer in `build/installer/`:

| System | Makes | Also needs |
|---|---|---|
| Windows | `OpenDashboard-<version>-Windows-Setup.exe` | Python 3.11, [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`) |
| Mac | `OpenDashboard-<version>-Mac-Apple-Silicon.dmg` | Python 3.11 from python.org ([docs/mac-build.md](docs/mac-build.md)) |
| Linux | `OpenDashboard-<version>-Linux-Ubuntu-Mint.deb` and `-Linux-Other.tar.gz` | Python 3.12 and the system libraries in [docs/linux-build.md](docs/linux-build.md) |

GitHub Actions builds all three on every version tag
(`.github/workflows/build.yml`); how a release goes out is in
[docs/releasing.md](docs/releasing.md). The version is in `core/version.py`.
Installed, the app keeps your settings and data in your own folder
(`%LOCALAPPDATA%\OpenDashboard` on Windows), not beside the program;
uninstalling asks whether to remove them and your keys too.

## Layout

    core/        the math (GEX, levels, ...), vendor-neutral
    connectors/  one file per data vendor; base.py defines the capabilities they provide
    modules/     one folder per tab (module.toml, optional api.py, web/); see docs/writing-a-module.md
    server/      local web server: the shell, the modules and the /api/* routes they call
    recorder/    optional time & sales recorder, from any connection with a trade stream
    tests/       python -m pytest
    web/         the shell: header and tab bar (plain HTML/CSS/JS, no build step)
    config/      settings.example.toml -> copy to settings.toml (optional)
    packaging/   the builds: build.py, the PyInstaller spec, the app's entry point, the Windows installer
                 script, and release.py, which signs a GitHub release for the apps' updates
    docs/        writing-a-connector.md, writing-a-module.md, releasing.md, the Mac and Linux builds,
                 screenshots.md; tape-notes.md (why the recorder works the way it does)
    .github/     the GitHub Actions workflows: tests on each push, installers on each version tag

## License

What it sends, and how to turn each off: [PRIVACY.md](PRIVACY.md).

Open source under the GNU General Public License v3.0 ([LICENSE](LICENSE)). Using the app
is also under the [terms](LICENSE.md), agreed to on first run.
The open-source components bundled in the app are listed in
`THIRD-PARTY-NOTICES.txt` (built by `packaging/notices.py`).
