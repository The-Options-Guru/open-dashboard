# The walker (synthetic member)

Uses an installed Open Dashboard that stays open for days, the way a member
would, and writes down what looks wrong. Layer 1 (`walker.py`): the app's
HTTP API and /proc. Layer 2 (`walker_browser.py`): the page in a headless
Chromium. Not part of the app or the installer.

Read-only (GETs only, the page's own), never calls a broker itself, no AI
calls, never restarts the app. See the docstring in `walker.py`.

## What it checks

Every pass (5 min): the app and its processes (RSS, fds, threads, uptime,
restarts, version), modules and connections, the recorder jobs against the
hours they should be recording, GEX background readings (errors, age,
yesterday's expiration), each recorded symbol's newest Flow minute, tape and
log size, disk, and new warning/error lines in `server.log` and the
recorder's log. Every 15 min it visits one watched symbol in turn (GEX
refresh, Chain, Flow, Chart, News, Insiders). Hourly: market news,
earnings, chart settings and indicators. Every 3 h: the whole-market
insider scan.

Layer 2 keeps one page open for as long as it runs (like the app's window),
reads its JS heap, DOM nodes and listeners every 5 min, checks it still
polls and that its expiration list moved to the new day, and every 30 min
clicks through every tab and on to the next watched symbol. Every 30 min (15 min after
each cycle, so they never stack) a
fresh page tours every tab: console and page errors, failed requests,
"Couldn't load" messages, blank panels, and a screenshot of each. Every
request but GET/HEAD/OPTIONS is blocked in the browser, so the page can't
save anything or start an AI call.

## Output

`~/.local/share/OpenDashboard-walker/`: `samples-DAY.jsonl` (one line a
pass), `browser-DAY.jsonl` (layer 2), `report-DAY.md` (both layers, rebuilt
every pass), `latest.md` (today's), `state.json`, `screenshots/latest/` and
`screenshots/DAY/` (tabs that had a problem). Kept 30 days, screenshots 7.

## On the Mint test bed

    tar -c -C tools/walker . | ssh mint "mkdir -p ~/.local/opt/OpenDashboard-walker && tar -x -C ~/.local/opt/OpenDashboard-walker"
    ssh mint "cd ~/.local/opt/OpenDashboard-walker && python3 -m venv venv && venv/bin/pip install playwright && venv/bin/playwright install chromium-headless-shell"   # once, for layer 2
    ssh mint "cp ~/.local/opt/OpenDashboard-walker/*.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now opendashboard-walker opendashboard-walker-browser"
    ssh mint "systemctl --user restart opendashboard-walker opendashboard-walker-browser"   # after an update
    ssh mint cat .local/share/OpenDashboard-walker/latest.md          # today so far
    ssh mint "python3 ~/.local/opt/OpenDashboard-walker/walker.py once"   # one pass, printed
    ssh mint "cd ~/.local/opt/OpenDashboard-walker && venv/bin/python walker_browser.py tour"   # one tour, printed
