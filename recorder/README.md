# 0DTE tape recorder (the symbols you choose)

Records every 0DTE print of the configured symbols from a live trade stream, with the
bid/ask at the moment of the print and the side it implies, into
`data/tape-<connection>.sqlite`, and uploads each root as its own combo to the
dashboard. The stream, the chains and the quotes come through the dashboard's
connections (`connectors/`): any connection that provides `trade_stream` works:
Tradier or tastytrade. The measurements below are Tradier's.

**Which connection.** The one serving `trade_stream` (`[capabilities]` in
`config/settings.toml`), or `--connection ID` for one run. Everything it uploads is
labelled with that connection's id, and the dashboard keeps each source's tape
apart: two recorders on two connections can run side by side (one with
`--connection tastytrade`) and nothing is overwritten or mixed. The Flow tab shows
a Source picker when more than one has recorded a symbol.

On tastytrade the options tape is the same tape (checked side by side 2026-10-08:
every fill matched, to the millisecond and the exchange) and NDX gets a spot price,
but there are **no SPY/QQQ share prints**: tastytrade's share time & sales is a
partial, single-venue tape, so the connector doesn't report it rather than pass it
off as complete. Keep `trade_stream` on Tradier if you want the stocks' own flow. Background and measurements: docs/tape-notes.md
6.10–6.11.

All roots share **one** stream connection. The list is `[recorder] combos` in
`config/settings.toml`, or the Recorder tab's saved list (nothing by default since
2026-10-16; e.g. `SPX:SPXW, SPY, QQQ, NDX:NDXP`; a bare symbol is its
own root), which the dashboard reads too, so the Flow tab follows it; `--combos`
overrides it for one run. SPY was added 2026-09-23. Each session row records which roots it was
subscribed to (`sessions.roots`), because the upload treats a connected minute
with no prints as "nothing traded" — rows from before that column existed are
read as SPXW only, so earlier days never upload as empty SPY sessions.

The same connection also carries each combo's underlying (SPX, SPY) for spot,
stored per second in the `spot` table and uploaded with each minute and each
large order (docs/tape-notes.md 6.16). The stats line prints it each minute; `spot SPX
none` all session means the feed isn't sending it. The stocks' own
share prints (SPY, QQQ -- every underlying that sends a `timesale`) are kept
too, with side, in `stock_prints`, and uploaded per minute and cent level to
`/api/tape/stock` (docs/tape-notes.md 6.18). The stats line prints a `shares` row per stock. NDX
is always `none`: the stream doesn't carry it, so its spot is implied from the
NDXP quotes by put-call parity at upload time (docs/tape-notes.md 6.17).

**Every expiration can be recorded** (since 2026-10-17; it replaced the SPXW
1DTE recorded from 2026-10-01, docs/tape-notes.md 8): the Recorder tab's
"All expirations", `[recorder] all_combos`, or `--all-combos` for one run
(default none: the front expiration only). A list saved with the older
`next_combos` is read as `all_combos`. Every later listed expiration of the
root goes on the same connection. Since 2026-10-27 the recorder holds several
streams on it (the connection's "Recorder streams": Tradier 6 x 2,000 symbols,
tastytrade 2 x 8,000), each contract on one of them (`subscription.split()`),
each reconnecting on its own; a minute is whole only while all were up. SPX
alone lists ~12,000 over 52 expirations, so `subscription.fit()` keeps
every symbol's front expiration whole first, trimmed only if the fronts alone
don't fit, and gives the room left to the later ones, nearest the money
first. Each expiration gets its own `sessions` row. One whose chain fails to
load is tried again at each 15-minute chain refresh. The stocks' and futures'
runs on one connection load their chains in turn, stocks first, rather than
both at once.

**Later expirations upload like any other.** The server keys flow by
expiration; the Flow tab's "All expirations" box reads every expiration
recorded on a day as one tape (minutes summed strike by strike, large orders
each naming its expiration, `server/tape.py`). Every flow read starts at
00:00 UTC on the day (`expiration_day_start_ms()`: 20:00 ET the evening
before in summer, 19:00 in winter), so a later expiration's minutes are
never shown as another day's, and overnight recording is the next day's.

**Open interest is snapshotted every morning** into the `open_interest`
table, one row per contract per day for every recorded chain, first fetch of
the day wins, and uploaded with the flow (to `/api/tape/open-interest`, beside
the ingest URL; a day is re-sent whole if a chain refresh adds strikes). A 1DTE contract's OI on its 1DTE morning and again on its 0DTE
morning bracket the day's tape: the difference is contracts opened minus
closed. Read it with:

```
sqlite3 data/tape-tradier.sqlite "SELECT trade_date, expiration, COUNT(*), SUM(oi) FROM open_interest GROUP BY 1, 2"
```

Python 3.11+ and the dashboard's own dependencies (`requirements-lock.txt` at the
repo root). It runs on the same PC as the dashboard, from this folder of the same
checkout, since it uses the dashboard's `connectors/`.

## Run

```
python record.py                 # today's 0DTE, stops itself at 16:05 ET
python record.py --until 13:30   # stop earlier
python summary.py                # read today back
python summary.py --expiration 2026-10-02   # read a 1DTE back (any recorded expiration)
python -m unittest test_classify # classifier tests, no token needed
```

Run these from inside `recorder/`, or as `python recorder/record.py` from the
repo root. It exits 0 straight away on a day with no contracts listed, and
when started after `--until`.

## Leave it running on a schedule

**The dashboard does this itself** (since 2026-10-08, `server/recorder_job.py`):
while it's open, every weekday it starts the recorder at 09:20 ET and the
recorder stops itself at 16:05; if the recorder crashes mid-session it is
restarted (5s, 10s, 20s… up to 60s apart). Holidays are skipped automatically.
Output goes to `logs/YYYY-MM-DD.log`, and the dashboard's **Recorder** tab shows
the state, the last lines and the recorded symbols, which can be edited there.
The times are `[recorder] start` and `until` in `config/settings.toml`; closing
the dashboard stops the recorder cleanly (it flushes and makes a last upload),
even if the dashboard is killed rather than closed.

**Recording on another machine than the dashboard**: set `[recorder] in_app =
false` on the dashboard's machine, and on the recording machine double-click
**`run-recorder.bat`** (or `python scheduler.py`) and leave the window open.
Same schedule, same restarts; options `--start 09:20 --until 16:05`.

Starting either mid-session begins recording immediately. Times are always ET,
whatever the machine's own zone. Two recorders on the same connection on one
machine can't happen: the second exits at once (code 3), and the dashboard's
Recorder tab says so and retries each minute.

A missed session cannot be recovered later, so on recording days the PC must
stay on, awake and online from 09:20 to 16:05 ET:

- **Plugged in, never sleeping.** Settings → System → Power: "when plugged
  in, put my device to sleep after" = Never. On a laptop, stay plugged in: on
  battery Windows sleeps on its own timer. Check from a terminal with
  `powercfg /q SCHEME_CURRENT SUB_SLEEP STANDBYIDLE` (AC index `0x00000000`
  means never).
- **No update restarts in market hours.** Settings → Windows Update →
  Advanced options → Active hours covering 09:00–16:30 ET.
- The dashboard stays open (or, recording elsewhere, the window running
  `run-recorder.bat`).

## Upload to the dashboard

The recorder sends per-minute totals (contracts by side, per strike), large
orders, open interest and the stocks' share flow to Open Dashboard's local
server once a minute, and once more when it stops. Raw prints never leave
`data/tape-<connection>.sqlite`. With the dashboard on the same machine there is nothing
to set up: it uploads to `http://127.0.0.1:<port>/api/tape/ingest` from
`config/settings.toml`.

It's safe to interrupt: anything not yet uploaded (the dashboard closed, the
machine off) goes up on the next successful push, including earlier days up
to 29 days back. Upload failures are logged once, then once more on recovery.
`python pusher.py` uploads anything outstanding by hand.

Progress is tracked per upload address, so pointing it somewhere new uploads
everything again rather than assuming it's already there.

**Optional: recording on a different machine than the dashboard.** Not
needed when both run on one PC, the normal setup. Set the same
`[recorder] ingest_token` in both machines' `settings.toml` (or
`TAPE_INGEST_TOKEN` in the recorder's `.env`), set the recorder's `ingest_url`
to the dashboard machine's address, and start the dashboard with
`[server] host = "0.0.0.0"`. Without a token the dashboard accepts uploads
from its own machine only.

## Tape from an earlier recording PC

Recorded sessions can't be fetched again, so a tape recorded elsewhere is
worth keeping. Stop the recorder on the old PC, then copy its
`recorder/data/tape.sqlite` into this `recorder/data/` as `tape-<id>.sqlite`,
named for the connection it was recorded from (`tape-tradier.sqlite`; with this
recorder stopped; keep the old file if there's one here already, the two aren't
merged), and run `python pusher.py --connection <id>` to upload what the
dashboard doesn't have yet, labelled with that source. A file from before
2026-10-08 is called `tape.sqlite`: rename it the same way. The dashboard keeps 30 days of uploaded flow; the tape file keeps
everything.

## Connections and keys

The recorder uses the connections in `config/settings.toml`: the one serving
`trade_stream`, plus `option_chains` and `quotes` (by default the first
connection offering each). A key can also come from the environment or
`recorder/.env` (optional, see `.env.example`), e.g. `TRADIER_TOKEN`; the
environment wins. Both files are gitignored. `TAPE_DATA_DIR` moves the
database. `summary.py` and `pusher.py` only read the local tape, so they need
no key at all.
