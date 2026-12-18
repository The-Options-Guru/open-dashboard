# Tape design notes (history)

The measurements and decisions behind `recorder/` and the flow routes in
`server/tape.py`: Phases 6 and 8 of `UPGRADES.md` from the hosted predecessor
of this project, copied unchanged on 2026-10-07. Code comments cite these by
section number (e.g. "docs/tape-notes.md 6.10").

The hosted site was closed because sharing market data with visitors needed
data licenses with large ongoing costs (see ROADMAP.md, boundary 1).

Read it as a log, not as current documentation. In it:

- **"the Worker"** is the hosted server; its job is now done by `server/` here.
  `src/flowSeries.ts`, `src/openInterest.ts` and `routes/tape.ts` became
  `server/tape.py`.
- **D1** was the hosted database; flow, flags, open interest and stock flow
  are now in the local SQLite database (`data/open-dashboard.db`).
- Deploy steps, `wrangler` commands, migrations, version IDs, "production",
  the persona and the admin panel belong to the hosted site and don't apply.
- `CLAUDE.md` and other sections it mentions (Phases 0–5, 7) were not copied.
- **Some time & sales work was only ever done locally** and never reached the
  hosted site (6.18's stock prints, for one, say "local only"). Where a
  status here disagrees with the code, the code in this repo is current: its
  recorder is the hosted one's latest version plus the changes to run locally.
- 8.3 step 3 (the open vs. close read) was prototyped but never finished; see
  the idea backlog in ROADMAP.md.

What still holds: everything measured about Tradier's API and stream (6.1–6.6,
6.10, 6.16–6.18, 8.4), the classification and order-grouping rules (6.10,
6.14, 6.15) and the reasons behind the recorder's design.

---

## Phase 6 — Time & sales for SPXW — LIVE SINCE 2026-09-23

> **Status: live** — recorder uploading since 2026-09-23, chart and rail on the site;
> where things stand is 6.12, the backlog 6.15. The paragraph below is the original
> 2026-09-22 probe note, kept for its numbers.
>
> *(2026-09-22)* Nothing built yet. This is a feasibility probe run
> against the live Tradier API on **2026-09-22** (~13:30 ET, SPX 7764.82, today's
> SPXW 0DTE = 528 contracts / 264 strikes / 303 of them traded). It is here so the
> numbers don't have to be re-derived, and because the first finding changes what
> kind of feature this can be at all.
>
> Everything below is measured, not read off Tradier's docs. Several of these
> contradict the docs or aren't in them.

### 6.1 The finding that decides the design: expired contracts are delisted

```
timesales SPXW260921C07750000 (yesterday) -> 400 "Invalid parameter, ...: symbol not found."
timesales SPXW260918C07700000 (Friday)    -> 400 "... symbol not found."
timesales SPXW260908C07600000 (10d ago)   -> 400 "... symbol not found."
quotes    SPXW260921C07750000             -> 200 {"quotes":{"unmatched_symbols":{...}}}
```

It is **not** a history-retention limit. A *live* contract carries full
back-history: `SPXW260925C07750000` returned **1,043** 1-min bars spanning 6
trading days back to 09-15, and `SPXW261016C07800000` returned 302 over the same
window. The symbol simply stops existing once it expires, and `/markets/quotes`
agrees — expired symbols come back under `unmatched_symbols`, not as a quote.

**So for 0DTE there is no backfill, ever.** Any SPXW time & sales must be captured
live, during that session, or it is unreachable. This inverts the pattern the whole
repo is built on: every other source here is re-fetchable on demand, which is
exactly what lets snapshots be lazy and viewer-driven (see the caching model in
CLAUDE.md). A T&S feature cannot be demand-driven. It has to be a recorder that
runs whether or not anyone is watching — the one thing the cron removal in Phase 0
deliberately got rid of.

### 6.2 Retention windows (Tradier states the boundary in the 400 body)

Probed by asking for too much and reading the refusal, on 2026-09-22:

| interval | earliest `start` accepted | span |
|---|---|---|
| `tick` | 2026-09-14 | ~8 calendar days |
| `1min` | 2026-08-24 | ~29 calendar days |
| `5min` | 2026-07-27 | ~57 calendar days |
| `15min` | 2026-07-27 | ~57 calendar days |

Moot for 0DTE given 6.1. It matters for the index series (`history.ts` asks for 2
trading days at `5min`, so it has ~28× headroom and is nowhere near this).

### 6.3 Request-level limits

- **One symbol per request.** A comma-delimited list is rejected outright —
  `"SPXW260922C07765000,SPXW260922C07770000: symbol not found"` — unlike
  `/markets/quotes`, which does take a list. A full 0DTE chain is therefore
  **528 requests**. At the measured ~1,166 calls/min Tradier ceiling that is ~45%
  of one minute's budget per sweep: fine at the 5-minute cadence, not at 1 minute.
- **Response-size ceiling, ~7.2 MB.** Over it, Tradier's gateway answers
  `502 {"faultstring":"Body buffer overflow","errorcode":"protocol.http.TooBigBody"}`.
  Bracketed on SPY tick from 09:30: `11:00` = 4,766,745 B ok · `11:30` = 5,529,430 B
  ok · `12:00` = 6,455,851 B ok · `12:30` = **7,219,893 B ok** · `13:00` and beyond
  = 502. The true ceiling is somewhere above 7.22 MB; the failing request's size is
  unknowable because the body never arrives. **The failure is slow** — 1.6 s to
  11.4 s before the 502 — so this is a `OPEN_FILTER_TIMEOUT_MS`-shaped hazard, not
  a clean error. Tick requests have to be windowed.
- **The tick payload is thin.** Every row is exactly
  `{time, timestamp, price, volume}` — verified across all 31,287 rows of one
  contract, one distinct key shape, no variation. No exchange, no NBBO at print
  time, no trade conditions, and **no side**. The `type` field the docs describe
  for tick data is absent entirely on option symbols. So buy/sell classification is
  not available from **REST** at any resolution. **Superseded for streaming — see
  6.10:** the stream's `timesale` event carries bid/ask at print time, which makes
  aggressor side inferable. The REST half of this bullet still stands.

### 6.4 The timezone trap, which is worse than the usual one

Same endpoint, same request, and the `time` string is in a different zone
depending on `interval`:

| interval | `time` of the first bar | `timestamp` | unit |
|---|---|---|---|
| `tick` | `2026-09-22T13:30:03` (**UTC**) | 1790083803627 | **ms** |
| `1min` | `2026-09-22T09:30:00` (**ET**) | 1790083800 | **seconds** |
| `5min` | `2026-09-22T09:30:00` (**ET**) | 1790083800 | seconds |
| `15min` | `2026-09-22T09:30:00` (**ET**) | 1790083800 | seconds |

Both describe the same instant. Neither string carries a designator, so both parse
as naive local time and neither *looks* wrong. This is the `utcDate()` bug from the
admin panel (CLAUDE.md, 2026-09-14) with an extra dimension: there, one source was
UTC and mislabelled; here two responses from one endpoint disagree with each other.
**Read `timestamp`, not `time`, and branch on the unit** — and note that
`history.ts` currently slices `bar.time.slice(11, 16)` to trim to 09:30–16:00,
which is correct today only because it asks for `5min`. Switching that call to
`tick` would silently shift the trim by the UTC offset.

Positive finding in the same area: **`session_filter=all` does return Cboe
overnight GTH on option symbols** — 558 1-min bars from `2026-09-21T16:05` through
`2026-09-22T09:24` on today's contract. The overnight session is reachable, which
matters given how much of this project's reasoning (the 09:30 session roll in
`sessionDateOf()`, the prior-close gap in `priceAction.ts`) is built around SPX
trading overnight.

### 6.5 Streaming — works, accepts the whole chain, and is the only viable source

```
POST /v1/markets/events/session -> 200 {"stream":{"url":"https://stream.tradier.com/v1/markets/events","sessionid":"..."}}
wss://ws.tradier.com/v1/markets/events
```

`GET` on the session endpoint is a 404 — it is POST-only. Subscribed **all 528
SPXW contracts in one subscription**: all 528 were delivered, no truncation, no
error, no documented-limit refusal.

| filter | measured rate | wire | projected 6.5h session |
|---|---|---|---|
| `trade`+`quote`+`summary` | 238 msg/s | 37.4 KB/s | ~900 MB |
| `trade` only, **steady state** | **~8.4 trades/s** | **~2.1 KB/s** | ~50 MB |

Two things will corrupt the rate measurement if you don't filter them, and both
did on the first attempt here:

- **Placeholder records arrive on subscribe** — 106 of them, shaped
  `{"type":"trade","symbol":...,"exch":"","price":"","size":"0","cvol":"0","date":"0"}`.
  They are `type: "trade"` but carry no trade. Counting them overstated the rate
  **3×** before they were filtered out on `price === ""`.
- **The first ~10 s is a backfill burst.** Real trades per 10 s bucket over one
  minute: `508 | 84 | 76 | 75 | 114 | 92`. The 508 is the last-trade replay for
  each subscribed symbol, not live flow. Steady state is the 75–114 band. A
  recorder must not treat the opening burst as same-instant prints.

A real trade looks like
`{"type":"trade","symbol":"SPXW260922P07555000","exch":"C","price":"0.06","size":"1","cvol":"184","date":"1790096836067","last":"0.06"}`
— note `date` is epoch **ms as a string**, and every numeric field is a string.

### 6.6 How big the dataset actually is

Sampled 12 contracts spread across the volume distribution (rank-stratified, from
101,958 contracts of volume down to 1), full session, real tick counts rather than
an estimate:

| | |
|---|---|
| Chain volume at 13:30 ET | 1,850,052 contracts across 303 traded contracts |
| Sample | 50,342 prints over 131,744 contracts of volume |
| Ratio | **2.6 contracts per print** |
| Extrapolated full chain | **~707,000 prints/day** |
| Raw JSON at ~80 B/print (measured) | **~57 MB/day** |
| Cost to pull that day by REST | **528 requests, ~178 MB download** |

The distribution is extremely sparse, same shape as the volume-flow finding in
5.2: the ATM contract alone was 43,525 prints / 3.4 MB, while four of the twelve
sampled contracts returned **zero** prints despite non-zero reported volume
(1–18 contracts each — presumably off-exchange or too small to surface).

### 6.7 What it would cost inside this architecture

Not a plan, just the arithmetic. **The headline is that the binding constraint is
storage, not compute** — which is the opposite of what the first draft of this
section said, and the correction is worth keeping because the wrong version points
the design at the wrong problem.

- **A Worker cannot hold a 6.5 h stream; a Durable Object can — and that costs
  nothing in dollars.** An always-resident DO bills wall-clock at the ~450 GB-s/hour
  measured in 0.4: ~2,925 GB-s/session, ~64,000 GB-s/month over 22 sessions, which is
  **~16% of the 400,000 GB-s included on Workers Paid — i.e. $0 incremental** unless
  something else pushes the account past the allowance. Recording overnight GTH as
  well (~24h × 22) is ~237,600 GB-s, still inside; seven days a week is ~324,000,
  ~81%, inside but no longer comfortable.

  An earlier revision of this bullet called it "the largest new line on the bill".
  That was wrong — it is 16% of an allowance, not 16% of a bill — and it mattered,
  because it made compute look like the reason to move the recorder off Cloudflare
  when the real reason is the next bullet. **What the DO does still cost is
  architectural**: it reintroduces the always-resident pattern `chatRoom.ts` was
  rewritten to eliminate, and it spends headroom that currently absorbs chat. Judge
  it on that, not on money.
- **D1 cannot take the raw tape, and this is the actual constraint.** 707k rows/day
  × 22 sessions = 15.5M rows/month against 50M included writes, so the write count is
  survivable — but **57 MB/day reaches the 10 GB storage cap in roughly six months**,
  and that cap is for the whole database, shared with `gex_series`, `volume_series`,
  accounts and sessions. So D1 can hold *aggregates* and never prints: the
  `volume_series` treatment from 5.2 applied harder — one row per interval, per-strike
  deltas as a blob. Anything that wants print-level detail needs storage that isn't D1,
  which is what 6.9 is about.
- **The 6-simultaneous-outbound-connection cap** means a 528-call REST sweep
  serialises into ~88 waves regardless of `Promise.all`, the same reason refresh
  wall time varies 0.2–2.4 s at `MAX_EXPIRATIONS = 10`.

### 6.8 Conclusion as of 2026-09-22

**REST `timesales` is unusable as a T&S source for SPXW**, and the reason is 6.1
rather than any of the rate or size limits: 0DTE contracts are delisted before you
could ever go back for them, so a polling design can only ever capture what it
happened to be awake for, and cannot repair a gap. The one-symbol-per-request and
7.2 MB limits would be worth engineering around if 6.1 didn't exist; with it, they
don't matter.

If this is wanted, it is **something holding the WebSocket for the whole session,
writing aggregates rather than prints**. The trade-only stream is cheap on bandwidth
(2.1 KB/s); the entire cost is keeping something awake for 6.5 hours, which is the
one thing this project has consistently refused to pay for. Two candidates for that
something — a resident Durable Object, or a recorder on the operator's own machine —
are compared in 6.9.

### 6.9 Local recorder + Worker access — the storage answer

Considered 2026-09-22, nothing built. **This is the recommended shape**, and the
reason is 6.7's second bullet rather than cost: the DO is free, but D1 cannot hold
print-level data at 57 MB/day and a local disk can hold it forever.

#### The networking fact that shapes everything

**A Worker cannot reach into a machine behind a home router.** There is no inbound
route, no static IP, no port Cloudflare knows about, and no amount of Worker code
changes that. So "save it local and let a Worker read it" has exactly two
implementations:

1. **Cloudflare Tunnel.** `cloudflared` on the local machine dials *outward* to
   Cloudflare and holds the connection open; Cloudflare maps a hostname on the zone
   to it. The Worker then does an ordinary `fetch("https://tape.gex-explorer.com/…")`
   and never knows the origin is a desktop. No port forwarding, no firewall change,
   free. **Not currently installed** — verified 2026-09-22, `cloudflared` is not on
   PATH.
2. **Push, don't pull.** The recorder POSTs rolled-up aggregates to an authenticated
   Worker endpoint, which writes D1. The Worker reads D1 exactly as it already does
   for `volume_series`.

#### The split worth building

Hybrid, and the boundary falls straight out of the two constraints above:

| | where | why |
|---|---|---|
| Raw prints | local SQLite | ~700k rows/day, ~30–40 MB/day as real columns rather than stringified JSON, **~8 GB/year**. Fills D1 by itself; trivial on a local disk, and retained indefinitely. |
| Per-minute aggregates | pushed to D1 | ~390 rows/session, the 5.2 blob shape already costed at 0.4% of the write budget. |
| Dashboard hot path | unchanged | reads D1. **Never touches the local machine**, so charts keep working when it is off — a downtime window is a gap in history, not an outage. |
| Tunnel | later, optional | only for ad-hoc deep queries against raw prints. Do not build it on day one. |

Two rules for the ingest endpoint, both from CLAUDE.md's Security section rather
than taste. It must be **token-gated** — a new secret with a timing-safe compare, as
`adminAuth.ts` already does — because "never add an unauthenticated endpoint that
writes storage" is the hardest line in this project. And it must write **D1, not
KV**, which keeps it clear of the KV write budget and therefore of the write-limiter
question entirely.

#### The risk being taken on, stated plainly

The machine becomes a single point of failure for data that **6.1 says can never be
recovered**. A missed session is not a degraded chart, it is a permanent hole.

- **Sleep is already handled** — verified 2026-09-22 on the operator's machine:
  `powercfg /q SCHEME_CURRENT SUB_SLEEP STANDBYIDLE` reports AC index `0x00000000`,
  never sleep while plugged in. Re-check this after any power-plan change.
- **Windows Update reboots are the real threat**, not sleep. Active hours or a
  weekday update pause.
- **Reconnect logic is mandatory, and it is not just re-dialling.** The Tradier
  `sessionid` does not survive a dropped socket — the recorder must re-POST
  `/markets/events/session`, resubscribe, and then **discard the 508-record backfill
  burst and the 106 empty placeholders** from 6.5. Without that, every ISP blip
  injects several hundred phantom prints stamped at reconnect time.

#### The alternative, if the uptime burden isn't wanted

A resident DO pushing the same aggregates to D1. Also $0 (6.7), no uptime problem,
no tunnel, no ingest endpoint to secure. The only thing given up is the raw
print-level tape — **which would have been given up anyway** if it were going to
live in D1. Choose local only if keeping the prints is worth owning the uptime.

### 6.10 Aggressor side — the stream's `timesale` event carries the quote

Probed 2026-09-23 ~12:50 ET, SPX ~7705, the 40 SPXW 0DTE contracts nearest spot,
two 45 s runs. 6.5 tested `trade`/`quote`/`summary` only; `filter: ["timesale"]` is
a fourth event type and the one that matters here:

```
{"type":"timesale","symbol":"SPXW260923P07705000","exch":"C","bid":"7.7","ask":"7.8","last":"7.7","size":"2","date":"1790182195264"}
```

Every event (9,128 across both runs) has exactly that shape — **bid and ask stamped
on the print**, so no quote stream has to be joined against the trade stream and no
race between the two exists. That makes buyer-/seller-initiated classifiable by the
quote rule (last ≥ ask → buy, ≤ bid → sell). Measured, run 2 (live prints only, first
10 s discarded as replay):

| | prints |
|---|---|
| at/above ask | 186 (429 contracts) |
| at/below bid | 121 (326 contracts) |
| inside spread | 154 — of distinct ones: 49 nearer bid, 36 exact mid, 28 nearer ask |
| outside NBBO | 0 (run 1: 17 of 6,402) |
| no bid/ask | 0 |

Four things before costing it:

- **~20–23% of events exactly repeat an earlier one** (same symbol, ms timestamp,
  price, size, bid, ask) — and **they are real fills, not echoes. Do not dedupe.**
  Settled the same afternoon against Tradier's own counter: over a 150 s window the
  SPXW chain's volume rose 43,579; recorded contracts *counting* repeats came to
  43,539 (**0.999×**), *dropping* them 37,933 (0.870×). A sweep filling at one price
  in one millisecond reports each fill separately. `recorder/store.mjs` keeps one row
  per tuple with a `seen` count, and every total is `SUM(size * seen)`.
- **Rate varies ~14× between runs** — 6,402 live prints in 35 s, then 461 a few
  minutes later on the same 40 contracts. Size the recorder against the burst, not
  the second run's ~10 distinct prints/s.
- **~1/3 of prints are inside the spread and unclassifiable by the quote rule.**
  Nearer-bid/nearer-ask (Lee-Ready's midpoint split) recovers most; exact-mid prints
  (~8%) stay unknown and must be shown as such, not split 50/50.
- **No trade-condition field**, so complex-order legs (spreads print against the
  package, not the leg's NBBO) can't be filtered out. That is the largest known source
  of misclassification on SPX, and it is invisible here. And aggressor ≠ open/close:
  a buy at the ask can be closing a short. This improves "turnover, not direction"
  to "initiated side of turnover", not to dealer positioning.

None of this changes 6.1/6.8/6.9: it is still stream-only, still live-capture-or-lost,
still needs something resident all session. What it changes is that the recorder can
write **signed** aggregates (buy/sell/unknown contracts per strike per minute) rather
than turnover — a second blob next to the one 5.2 already costed, not a new storage
shape.

### 6.11 The recorder — built 2026-09-23, local testing stage

`recorder/` — **Python** (3.9+, stdlib `sqlite3`/`asyncio` plus the one package
`websockets`), because the always-on Linux Mint box it is moving to is a Python
machine and the operator maintains Python. A same-day Node version was written first
and replaced; the SQLite schema is unchanged, so its tape still reads. Raw prints go to
`recorder/data/tape.sqlite` (gitignored). `npm run tape [-- --until HH:MM]` (or
`python recorder/record.py`) records today's SPXW 0DTE and stops itself at 16:05 ET by
default; `npm run tape:summary` reads a day back; `npm run test:tape` (18 unittest
cases, pure, mutation-tested) covers classification and parsing. It exits 0 when the
expiration has no listed contracts, so a weekday timer needs no holiday calendar. Mint
setup is in `recorder/README.md`.

Plan: run it on another Windows machine for a few weeks, then move it to the Mint box.
Scheduling is `recorder/scheduler.py` (double-click `run-recorder.bat` on Windows):
runs indefinitely, launches `record.py` every weekday at 09:20 ET, restarts it with
backoff if it exits non-zero, treats exit 0 as done-for-the-day (which is how holidays
are skipped), and logs to `recorder/logs/`. The operator's own pattern, and it moves to
Mint unchanged — there it becomes a systemd service rather than a timer. Verified live
2026-09-23: mid-session start records immediately, stops on time; a bad token retries
at 5/10/20/40 s and stops at the window's end. The aggregate push to D1 is 6.12. **Not yet exercised: the SIGTERM stop
path** (what systemd sends) and a mid-session reconnect — both need the Linux box or
a deliberate network drop.

First live runs (12:59–13:16 ET, all 530 contracts, Node then Python): ~2,000–7,500
prints/min, clean stops. The Python run re-confirmed the repeat finding against
chain volume at **1.002×** counting repeats, 0.913× without. **No replay burst arrived with the `timesale` filter**
(0 events older than the subscribe), unlike 6.5's `trade` filter — the replay rule
is kept as a guard for reconnects. Receive lag read −40 ms, i.e. this machine's clock
runs slightly behind the exchange; the stats line reports it so a drifting clock on
the Linux box is visible.

**Storage is ~4× 6.9's estimate.** Seven minutes was ~31k rows in 5.9 MB, ~190 B/row
once the unique index is counted — so a ~700k-print session is **~130 MB/day, ~30 GB/
year**, not 30–40 MB/day and ~8 GB. Still trivial on a local disk and still the reason
prints can't go to D1; re-measure on a full session before sizing the Linux box's disk.

### 6.12 Upload to D1 — built and deployed 2026-09-23

The "push, don't pull" half of 6.9. The recorder machine dials out over HTTPS, so
nothing about the home network changes and no tunnel is needed.

- **Worker:** migration `0005_flow_series.sql`; `src/flowSeries.ts` (validation,
  store, read); `src/routes/tape.ts` — `POST /api/tape/ingest` (secret
  `TAPE_INGEST_TOKEN`, its own and not `ADMIN_TOKEN`; 405 → 401 → 413 → 400 before
  any write; D1 only) and `GET /api/flow-history[?since=]`. Row per (combo, minute),
  `INSERT OR REPLACE`, 30-day retention swept in the same batch.
- **Recorder:** `recorder/pusher.py`, run by `record.py` every 60 s and once on stop.
  Re-sends the last 3 minutes each time (late prints), advances its watermark only on
  success, catches up any day in the last 29 whose upload didn't finish, and sends an
  empty row for each minute it was connected for, so absent ≠ quiet on the server.

Verified against `wrangler dev` with today's tape: 16 minutes up, the recorder's own
off periods (13:07–13:12, 13:16–13:25) correctly *absent*, a second push sending 0,
and **D1's total equal to the local tape's exactly** (138,696, then 153,231 after a
live 3-minute run uploading on its own). That live run found one bug: the stop-time
push still applied the 5 s late-print grace, stranding the day's final minute until
the next run — fixed with a `final` flag, now tested. Payload ~2 KB/minute (~57
active strikes), so a full session is ~760 KB raw / ~175 KB gzipped.

**Production, done 2026-09-23 ~13:45 ET:** migration 0005 applied remote (verified
first with `migrations list --remote`, which showed only 0005 pending);
`TAPE_INGEST_TOKEN` set with `wrangler secret put` (a random 32-byte token, never
printed; the same value is in `recorder/.env` on the dev machine, gitignored); deployed
as version `bb294b39-4774-42e8-84c4-caacec23cdd1` with no config diff. The deploy also
carried whatever else was uncommitted in the tree at the time, including
`src/routes/admin.ts`. Checked live: `GET` → 405, `POST` without token → 401, and an
authorized `POST` from Python's urllib reached the Worker's own validator (400 on a
deliberately bad minute) — **the zone's bot protection does not challenge it.**

**Live test 13:47–14:08 ET:** 21 minutes recording and uploading to production every
minute, no upload failures, no reconnects. Afterwards **production matched the local
tape exactly — 322,143 contracts over 42 minutes, 12:59–14:08 ET**, with the four
gaps exactly the recorder's own off periods, and a repeat push sending 0.

That comparison caught a second bug. Upload progress was keyed by `(root,
expiration)` only, not by destination, so the earlier test uploads to `wrangler dev`
had marked 12:59–13:40 as done and production silently skipped them (it held only
13:38 onward, 178,836 contracts). Now keyed by target URL as well (`uploads` table,
old `pushed` dropped), with a test. It would have recurred on any URL change —
localhost to production, or a future domain move.

**Where things stand, for picking this up later:**

- The dev machine's `recorder/.env` holds the production URL and token. Copy that
  file to the second Windows machine; don't generate a new token unless the old one
  should stop working (`wrangler secret put` replaces it for every recorder at once).
- Local testing needs `TAPE_INGEST_URL=http://127.0.0.1:8787/api/tape/ingest` set in
  the shell, overriding `.env`, and the local token in `.dev.vars`.
- `python recorder/pusher.py` uploads anything outstanding by hand, including earlier
  days (up to 29 back).
- `/api/flow-history?symbol=SPX&root=SPXW&expiration=YYYY-MM-DD` reads a day back.
- The dashboard chart is 6.13.

### 6.13 The aggressor-flow chart — built and deployed 2026-09-23

`public/js/flow.js` plus a card under volume flow in `index.html`: a strikes × time
heatmap of contracts **bought at/near the ask minus sold at/near the bid**, blue =
net bought, red = net sold. Views: calls, puts, and "calls net − puts net" (a rough
directional tilt, labelled as such). Buckets: 5 min (default), 15 min, 1 min over the
last recorded hour. A summary line gives session totals and the share at mid; the
spot line comes from `/api/gex-history`. Polls `?since=` once a minute while the tab
is visible, the combo's expiration is today and it's roughly session hours.

A separate card rather than a mode of the volume-flow heatmap, because the two
answer different questions over different data (turnover from snapshots vs. signed
prints from the tape) and folding them together would have tangled two refresh
models in `dashboard.js`. Its own file for the same reason `chat.js` is.

Checked in the browser against `wrangler dev`'s D1 (today's 12:59–13:41 test tape):
summary totals reconcile with the recorded contracts; unrecorded periods render as
empty columns; partially recorded buckets carry the gap mark (correctly almost all of
them, given how choppy the test runs were); tooltip, all three views and all three
buckets work; no console errors; at a 360 px card the ticks scale up and stay legible.
Found in that pass and fixed: "last hour" was measured from the clock, which made
1-minute mode empty for any past day or stalled recorder — it is now measured from
the newest recorded minute.

`test:flowchart`, 34 checks, mutation-tested against 8 rules (mid split into sold,
empty minute treated as unrecorded, gap collapse, spot clamped, no spot lookback,
zeros in the colour cap, row trim from the wrong end, strike order). The colour-cap
one survived the first pass — no fixture had a mostly-balanced grid — and got a test.

**Deployed 2026-09-23** as version `6412396a-92b3-41ce-bb02-1ef126a68b6f` (three assets: `index.html`, `css/app.css`, `js/flow.js`; no config diff). Checked live: `flow.js` carries the CSP/nosniff/frame headers from `_headers`; the card renders the production tape (42 minutes, 12:59–14:09 ET, summary reconciling with the 322,143 recorded contracts at 12% mid), spot line broken across the recorder's off periods, no console errors.

**Recoloured by direction, same day** (operator's request): green = bullish (calls
bought, puts sold), red = bearish (calls sold, puts bought), so calls sold and puts
bought share a colour; `bullishSign()` flips the Puts view. New tokens `--bull`
`#009e84` / `--bear` `#e4572e`, chosen with the dataviz validator: the obvious pure
green (`--good`) against `--neg` is ΔE 2.5 deutan — the same colour to red-green
colour-blind viewers — while this pair is 12.4 and passes every check in light and
dark. `test:flowchart` went 34 → 39 with direction checks; removing the put flip fails
two. Found while checking it: a string replace meant for this chart's legend matched
the identical stops of the GEX heatmap's legend earlier in `index.html` and recoloured
that instead — caught by the screenshot, reverted, and the diff confirms that legend
is untouched. Deployed as version `14b800db-3953-4747-b749-a1381ea76b7c` (same three assets, no
config diff); production verified serving the new tokens and legend, with the GEX
heatmap's legend still on `--neg`/`--pos`.

Not verified: light mode by eye (the colours are the same tokens every other chart
uses), and real touch devices.

### 6.14 Large-order flags — built and live 2026-09-25

A feed of single large orders in the empty left margin (the operator's request: on a
wide monitor the centred 1080px column leaves that side blank while chat takes the
right). `recorder/pusher.py` `flag_orders()` → migration `0006_flow_flags.sql` →
`GET /api/flow-flags` → `public/js/flags.js`.

**An order is every fill of one contract in the same millisecond**, summed with
`seen` like everything else (repeats are real fills, 6.10). Premium = Σ price × size ×
100. **Sized against the full 2026-09-24 session, measured:** 677 SPXW + 261 SPY
orders at ≥ $100k, 164 + 83 at ≥ $250k, 19 + 21 at ≥ $1M; busiest minute 14 at
$250k. So the recorder uploads everything ≥ $100k (`FLAG_MIN_PREMIUM`, under a
thousand D1 rows a day) and the page filters, defaulting to $250k, so loosening the
filter needs no recorder change. **SPXW never touches a second exchange** (0 of ~1M
orders — SPX options are Cboe-only), so the `SWEEP` tag can only ever appear on SPY,
where 399 orders of $250k+ hit several exchanges in one millisecond.

Verified: uploaded both recorded days to `wrangler dev` with `pusher.py --resend`
(846 minutes), and D1 matched the local tape **exactly at all six thresholds**
above. In the browser at a 1707px viewport, the rail sits at 16–290px against content
at 322px, shows the 164 rows, and a click switches the heatmap to that order's side and
outlines its cell; the sub-1600px inline card was checked by removing the media rule
in-page (the window wouldn't shrink, and the site's own frame headers refuse an
iframe). No console errors. Tests: `test:tape` 32 → 39, `test:routes` 145 → 157, both
mutation-tested (7 recorder rules, 4 server rules, every mutant caught). One mutant
survived the first pass — counting rows instead of distinct exchanges — because no
fixture had two fills on the same exchange; fixed with a fixture.

Three limitations, all visible in the real tape and worth building on:

- **Multi-leg packages show as separate orders.** At 14:59:37 on 09-24, 7695C, 7700C,
  7715P and 7720P each printed exactly 739 contracts in the same millisecond. That is
  one four-leg order (condor/butterfly shape), and its per-leg bought/sold labels mean
  little, since legs print against the package price (6.10). **Most valuable next
  step:** group same-millisecond, same-size orders across strikes into one
  "N-leg package" row.
- **An order split across milliseconds stays split.** 7750P at 15:48:12–13: 250, 650
  and 550 lots at the same $44.70 within 200 ms show as three rows. Clustering same
  contract + price inside a short window would merge them.
- **The exchange count is a lower bound.** The store's unique key has no `exch`
  (store.py), so identical fills on two exchanges fold into one row. Contracts stay
  right; pinned by a test so it can't change silently.

**Production, done 2026-09-25 ~00:45 ET:** `migrations list --remote` showed only 0006
pending; applied, re-listed clean. Deployed as version
`61e40caa-00a3-45dc-a078-706937690072` (five assets: `index.html`, `css/app.css`,
`js/dashboard.js`, `js/flow.js`, `js/flags.js`; no config diff, binding list matching
wrangler.toml). Checked live, reads only: `/api/flow-flags` answers with the right
shape, `flags.js` carries the `_headers` CSP/nosniff/frame headers, ingest still
answers 405 to a GET and 401 without its token. Production's 09-24 tape is complete and
matches the local tape to the contract (3,522,583 SPXW, 9,849,854 SPY), so a backfill
has the full day to flag.

**Still to do (operator, on the recording machine):** update `recorder/` to this
commit, then run `python recorder/pusher.py --resend` once to backfill flags for days
already uploaded. Until then the rail stays empty in production. That's harmless:
a pre-flags recorder's minutes carry no `flags` key, so they leave stored flags alone.

### 6.16 Spot streamed by the recorder — built and deployed 2026-09-26

**Why.** The flow chart's spot line and the large-orders "spot · N OTM" came from
`gex_series`, written once per snapshot refresh: every ~5 minutes at best, and for
SPX not at all while nobody had it open (the cron covers SPY only). So every order in
a five-minute window showed the same spot, and an order more than 10 minutes from a
refresh showed none.

**Probed first (Saturday 2026-09-26, so replay only).** Subscribing `SPX,SPY` with
every filter: the SPX index arrives as `trade` (`"price":"7743.41","size":"0"`, no
`timesale`), SPY as `trade` and `timesale`, plus `quote`/`summary` for both. The
filter applies to every symbol on the connection, so the recorder now subscribes
`["timesale","trade"]` and **drops options' `trade` events unread**: each duplicates
that print's `timesale`, and those carry no quote. The dry run confirmed it: "0
non-print" with ~800 option symbols subscribed.

**What it stores.** `spot` table in `tape.sqlite`, one row per symbol per second:
the **median** of that second's ticks, not the last one, so a late-reported SPY print
off the market can't become spot. A second is held until 2s past its end
(`SPOT_HOLD_MS`) so it's complete before its median is written. Same replay rule as
prints: the subscribe replays each symbol's last trade (Friday's close on a Monday
morning), which is dropped.

**What it uploads.** Each minute's `spot` (its last recorded second) and each flag's
`spot` (latest second at or before the order's millisecond, no older than 60s,
`FLAG_SPOT_MAX_AGE_MS`). Absent when unknown. D1 migration **0007** adds a nullable
`spot` column to `flow_series` and `flow_flags`. The page prefers it and falls back
to `gex_series`, so days recorded before this keep drawing as they did.

**Not yet verified live.** Everything above ran against a weekend stream, which
sends one replayed tick per symbol. **Monday's first session is the real test:**
the recorder's stats line now prints `spot SPX 7xxx.xx (N ticks) / SPY …` each
minute. `SPX none` all session means the index doesn't tick on the stream during
the session, and the page falls back to the 5-minute readings (no worse than
before). Also worth measuring on Monday: SPX tick rate (expected ~1/s) and the
extra SPY `trade` volume (every SPY trade now arrives, twice with `timesale`).

**Deployed 2026-09-26** as version `d3ab5a9e-1717-47ae-96a0-fbafc3d74c83` (no config diff; assets `js/flags.js`, `js/flow.js`), after migration 0007 was applied remote (the first `apply` failed with Cloudflare API error 7403 despite a valid login with `d1 (write)`; nothing had been applied, and a plain retry succeeded). Checked live: both assets served, Friday's 401 minutes and 692 flags read back through the new columns without spot, ingest still 401 without the token. **Still to do: copy `recorder/` to the recording PC before Monday 09:20.**

**Deploy order.** `wrangler d1 migrations apply gex-dashboard --remote` → `npm run
deploy` → copy `recorder/` to the recording PC. An old Worker ignores `spot`, so the
recorder can go first; a new Worker without 0007 applied fails every ingest.

### 6.17 QQQ and NDXP added, with a parity-implied spot — built and deployed 2026-09-26

**Deployed** as version `785d375f-a5ac-4300-be6f-39f3d9c13ad2` (assets `js/flags.js`, `js/flow.js`, no config diff); both served with the four-combo `RECORDED` map. **Still to do: copy `recorder/` to the recording PC before Monday 09:20** (one copy covers 6.16 and 6.17).

`DEFAULT_COMBOS` is now `SPX:SPXW,SPY:SPY,QQQ:QQQ,NDX:NDXP` (NDXP = NDX's PM-settled
dailies; plain `NDX` is the AM-settled monthly root and is not recorded). `RECORDED`
in `flow.js` and `flags.js` carries all four. No Worker change: ingest, D1 and the
routes are combo-agnostic, and the dashboard already offered both symbols (`/api/roots`
gives NDX → `NDXP, NDX`).

**Measured on Monday 2026-09-28's chains (weekend probe):** SPXW 486, SPY 314, QQQ
378, NDXP 788 contracts, **1,970 symbols in one subscription**, and every one replayed
its last trade, so none were silently dropped. 6.5 had only established 528.

**NDX is not on the stream.** No event of any kind, not even the last-trade replay SPX
and QQQ send. The REST quote exists but is `"NASDAQ-100 (Derived)"` with
`trade_date: 0`, and its `last` sat 53 points away from its own `close` on a
weekend. Not usable as spot. So `pusher.parity_spot()` implies it from the NDXP
prints: `S = K + C − P` on the mids of the quotes stamped on each contract's latest
print in the last 2 min, median of the 3 strikes nearest the money. It is only a
fallback. A streamed second always wins, so it also covers SPX if the index turns out
not to tick live. Checked against the 9/28 chains' Friday-close quotes (2.3 days to
expiry, so carry is visible): SPXW +2.09 vs SPX, NDXP +3.6 vs NDX's close, QQQ +0.05,
SPY −0.07. The SPX/NDX offsets are about the ~2.4/~10 points of carry expected, which
falls toward zero on a 0DTE. Mutation-tested on 10 rules; two survived the first
fixtures (the order's own quote, and the `NDX`-prefix-of-`NDXP` direction) and were
fixed.

**Unknowns for Monday:** QQQ 0DTE is as active as SPY, so tape size and message rate
grow (every QQQ trade now also arrives as an underlying tick). Check the recording
PC's disk after one session. `test:tape` is now **57**.

### 6.18 The stocks' own time & sales (SPY, QQQ shares) — recording built 2026-10-03, local only

**Why.** The operator asked for SPY's *share* tape, not just its options. The
recorder already received it: the underlying rides the options connection for spot
(6.16), and SPY sends every print as both `trade` and `timesale`. But it kept only a
per-second median price and dropped size and side.

**Measured first (2026-10-03, a Saturday, by the data provider's REST history,
`interval=tick`, 10-minute slices):** SPY's 2026-10-02 cash session (09:30–16:00 ET)
had **313,262 prints, 30.3M shares**, busiest 10 minutes 22,240 (~37/s). That's
under half the SPXW chain's ~707k (6.6), so the recorder and SQLite handle it. Two
traps found along the way: a whole day in one request fails (`protocol.http.TooBigBody`),
and the REST `time` field is **UTC** (6.4's trap again), so filter slices on
`timestamp`. **The REST history has no bid/ask**, so side only comes from the live
stream, and a day not recorded is gone for good (same as 6.1). That's why recording
went in before anything about upload or charts was decided.

**What it records.** `stock_prints` in `tape.sqlite`, one row per print tuple with the
stamped quote and `classify_side()`'s side. Same unique key, `seen` rule, `''`
exchange and replay rule as `prints`. Fed by `parse_stock_print()` from the same
message that feeds spot: **`timesale` only** (the `trade` copy has no quote, and taking
both would double every share). The SPX index never sends a timesale, so in practice
it's SPY and QQQ, and no new subscription is involved. That's not "a new symbol", so
the one-connection policy is untouched. The stats line gets one row per stock each
minute: prints, shares by side, buy − sell.

**Upload and storage — built 2026-10-03, not yet deployed.** No chart yet.
- **D1 `stock_flow`** (migration 0011): one row per (symbol, minute). `levels` holds
  `[price, ask, nearAsk, mid, nearBid, bid, none]` in shares, one row per **one-cent**
  level, ascending. Also `prints` (SUM(seen)) and `last` (the minute's last spot
  second, NULL = unknown). No root or expiration: a share is a share. Same
  empty-vs-absent rule and 30-day sweep as `flow_series`.
- **`POST /api/tape/stock`**: `TAPE_INGEST_TOKEN`, through `authedJsonBody()` like the
  other two recorder writes, D1 only. Strict: whole cents, ascending, distinct,
  integer shares, and `prints` > 0 exactly when there are levels.
- **`GET /api/stock-flow?symbol=SPY&date=YYYY-MM-DD[&since=]`**: public, one indexed
  read, columns stated in the response. The day is [04:00 UTC, +24h), the same
  convention as `expirationDayStartMs()`. `date` defaults to today ET.
- **Recorder** (`push_stock()`): its own watermark table (`stock_uploads`), same resend
  and advance-on-success rules. It runs after the option flow and OI, so a server
  without the route fails only this. Only configured symbols with any stock print in
  the window are pushed, by an indexed probe, so SPX never uploads empty days.
- **The `stocks` column on `sessions`** decides coverage. Earlier rows carried SPY for
  spot but kept none of its prints. Without the column, the first push would have
  uploaded 09-28 to 10-02 as connected minutes where nothing traded.
- Sub-penny prints (off-exchange price improvement) are filed at their nearest cent.

**Deploy order** (the 0007 rule): `wrangler d1 migrations apply gex-dashboard --remote`
→ `npm run deploy` → copy `recorder/` (classify, store, record, pusher) to the
recording PC. A recorder ahead of the Worker logs an upload failure each minute until
the deploy, but loses nothing: the watermark holds.

**Still open:** the chart. Options: volume at price, buy vs sell; cumulative delta;
block prints.

**Unknowns for the first live session:**
- Do SPY timesales really carry bid/ask during the session? The 6.16 probe saw them
  on the weekend replay only. The stats line answers it: a large `no-quote` count
  means they don't.
- The no-quote and mid shares for shares, and whether late-reported off-exchange
  prints (the reason spot is a median) land far outside the quote. Those would
  classify `ask`/`bid` while being neither.
- Disk growth per day on the recording PC.

### 6.15 Large-order flags — backlog, to tackle later

Found while building 6.14, measured on the full 2026-09-24 tape. In priority order.
Item 1 is live (2026-09-28). Items 2 and 3, and the heatmap's spread
handling (item 1b), were built 2026-09-29 and **went live the same day**
(0009 applied remote, deployed as `88fc4ccb`, recorder updated on the
recording PC) — see "Go-live for 1b, 2 and 3" after item 3. Each item says where the change goes
and what a test must pin.

**1. Group multi-leg packages into one row — LIVE since 2026-09-28.**

*Go-live verified 2026-09-29* against production: `d1_migrations` lists 0008 and
`flow_flags` has `pkg_legs`/`pkg_premium`; the last deploy (b31773bc, 2026-09-28
17:50 UTC) matches the last commit; and the recording machine runs the new pusher —
09-28 stored 1,370 flags, 435 of them package legs. **Not done:** the `--resend`
backfill, so 09-23/24/25 (976 flags, 0 legs) still show spreads as separate orders.

*Status.* `flag_orders()` groups same-ms, same-size orders across contracts into
packages; each leg is uploaded with `pkgLegs`/`pkgPremium` (migration 0008 adds
`pkg_legs`/`pkg_premium` to `flow_flags`), `/api/flow-flags?min=` filters on
`COALESCE(pkg_premium, premium)`, and `flags.js` draws one uncoloured `PACKAGE`
row ("4-leg · 739× each · $2.6M", shape "calls + puts", leg names) that expands
to its legs. Tests: `test:tape` 57 → 63, `test:routes` 189 → 196, both
mutation-tested (5 recorder rules, 4 server rules; each caught — the min-leg and
both-or-neither mutations survived the first fixtures and were fixed). Verified in
the browser against synthetic local data. **To go live, in order:** apply 0008
remotely, deploy, copy `recorder/pusher.py` to the recording machine, then
`python pusher.py --resend` to backfill the retained days.

*The rule, and the measurement it rests on.* The raw tape wasn't on the dev PC, so
the "measure before trusting" step was run on production's stored flags (every
order ≥ $100k, 2026-09-23 onward) instead:

| same-ms pairs of flagged orders | SPXW | SPY | QQQ | NDXP |
|---|---|---|---|---|
| same contract count | **472** | 82 | 13 | 30 |
| different count | 57 | 18 | 2 | 2 |
| …of which one is a multiple of the other (ratio spread?) | 33 | 1 | 0 | 2 |

Chance can't produce that: two unrelated orders almost never share an exact size,
so coincidences would land in the "different" row. And **not one of ~500 grouped
legs printed on more than one exchange**, which is what a complex order filled on
one book looks like. So the rule is same root + same ms + same contracts +
different contracts, with two guards: each leg on exactly one exchange (a sweep is
its own order), and each leg ≥ `PACKAGE_MIN_LEG` (10) contracts — the one guard
*not* measured here, since it's about the sub-floor legs this data can't see; it
exists for the 1-lot collisions 6.15's all-sizes counts are full of. **Re-measure
it on a raw tape** (the recording machine's `tape.sqlite`) before loosening or
tightening it. Ratio spreads (1×2 etc.) are deliberately not grouped yet.

*Original notes:* Orders of one root that
print in the same millisecond with the same contract count across different contracts
(e.g. 14:59:37: 7695C, 7700C, 7715P and 7720P, 739 lots each) are one spread, shown
today as separate "orders" whose per-leg bought/sold labels mean little, because legs
print against the package price (6.10). Measured:

| | SPXW | SPY |
|---|---|---|
| Flags ≥ $250k that are a leg of such a group | **132 of 164 (80%)** | 18 of 83 |
| Groups worth ≥ $250k in total | 169 | 32 |
| …of which no single leg reaches $250k (invisible today) | 87 | 20 |
| Groups by legs: 2 / 3 / 4+ (all sizes) | 125,348 / 5,071 / 23,203 | 30,418 / 1,889 / 2,337 |

The 80% is an **upper bound**: two unrelated orders can share a millisecond and a size
by coincidence. The 125k two-leg groups at all sizes are mostly that, 1-lots
colliding. Before trusting any rule, measure how the match rate falls as the minimum
leg size rises, and whether real legs share one `exch`.

- **Where:** `flag_orders()` in `recorder/pusher.py` groups by (ms, size) across
  contracts before applying the premium floor, so a package is judged on its total.
  That fixes the 87 invisible ones too. Needs a package shape in the ingest (legs as a
  list, plus the total) and a column or child table in D1 (new migration), and a
  package row in `flags.js`: "4-leg · $2.1M", expandable to its legs.
- **Direction:** don't give a package a bull/bear colour until the legs can be read
  as a structure (net long/short calls/puts). Label it `PACKAGE`, uncoloured, the same
  rule as `MID`. *Done 2026-09-28 (client-side only, `pkgLean()` in flags.js): legs are
  marked +/− and the header leans BULLISH/BEARISH/LONG VOL/SHORT VOL where the legs
  can be read. Measured on production's stored flags, 513 same-ms groups: 378 fully
  classified, 282 of them one bought + one sold (75% vs the 50% noise would give);
  356 get a direction, 10 a vol label, 147 stay PACKAGE. Not yet done: 3+ leg
  structures with legs pulling apart (flies, condors) — reading those needs per-leg
  deltas, e.g. an IV solve from each leg's vwap against spot.*
- **Test must pin:** same ms + same size across contracts groups; different size
  doesn't; different ms doesn't; a package over the floor whose legs are all under it
  is flagged.

**1b. Spread legs on the aggressor-flow heatmap — BUILT 2026-09-29, not deployed.**

A spread's legs print as a buy at one strike and a sell at another, so the
heatmap drew one hedged trade as two opposite directional ones. Now each
uploaded minute carries `pkgStrikes` — the part of its per-strike, per-side
counts that were package legs, same row shape (`package_rows()` in
pusher.py, using the flags' own `find_packages()` so there is one rule) —
stored in `flow_series.pkg_strikes` (migration **0009**). The chart's
**Prints** selector draws *Outright only* (default: legs subtracted), *All*,
or *Spread legs only*, and the summary gives the legs' share of contracts.

Decisions worth keeping:
- **Absent is not empty.** `[]` = separated, no legs; no key = a minute from
  an older recorder. In the two spread views an unseparated minute is drawn
  as a gap and counted in the hint — never as "no spreads", which would put
  every leg back into "outright" silently.
- **Only legs of 10+ lots are separated** (the package rule's guard), so
  small spreads stay in the outright view.
- The server refuses a `pkgStrikes` count above the same strike's total —
  the chart subtracts one from the other.
- Clicking a spread leg in the large-orders rail switches Outright → All, or
  its cell would be empty.
- Measured on a synthetic tape only (legs 17% of contracts, all three views
  reconcile to the contract). **The real share is unknown until a live
  session** — worth reading off the summary line on the first day.

Tests: `test:flowchart` 44 → 60 (`minuteRows`/`viewMinutes`/`spreadShare`),
`test:routes` 196 → 201, `test:tape` covers `package_rows`; all
mutation-tested (see item 3's note).

**2. Merge an order split across milliseconds — BUILT 2026-09-29, not deployed.**

*Status.* `merge_splits()` in pusher.py. Pieces chain: same contract, same
vwap (4 dp), each ≥ `SPLIT_MIN_PIECE` (10) contracts, each within
`SPLIT_WINDOW_MS` (250) of the piece before. The merged order keeps its first
piece's millisecond and sums contracts, premium, sides, exchanges and fills;
it is judged on its total, so pieces under the floor can add up to a flag.
Package legs are never merged. No wire or D1 change: `fills` already carries
the piece count's effect, and the `(ts_ms, right, strike)` key now means
"first fill of the order".

*Measured* on production's stored flags (the raw tape isn't on the dev PC),
same-contract same-price flag within N ms before another, non-package:

| day, root | n | 50 ms | 100 | 250 | 500 | 1000 | 5000 |
|---|---|---|---|---|---|---|---|
| 09-24 SPXW | 677 | 51 | 67 | 70 | 70 | 70 | 71 |
| 09-25 SPXW | 692 | 41 | 53 | 54 | 54 | 54 | 54 |
| 09-28 SPXW | 470 | 12 | 13 | 15 | 16 | 16 | 16 |
| 09-28 QQQ | 180 | 9 | 10 | 13 | 14 | 14 | 15 |

Flat from 250 ms on every root and day, so 250 stands. Different-price pairs
within 250 ms were 20 against 70 (09-24 SPXW), so price equality is doing
real work. This sees only pieces that are $100k+ on their own; pieces
smaller than that need the raw tape — re-measure there before changing the
window or `SPLIT_MIN_PIECE`.

*Window edges.* Orders are read from 250 ms before a push's start (to see
that a piece continues an earlier order, which then stays with its own
minute — exact, because pieces chain) and 2 s past its end
(`SPLIT_LOOKAHEAD_MS`, so an order begun in the last minute keeps later
pieces). Found by the test for it: without the look-ahead, a split crossing
a minute lost its later pieces. Chains longer than 2 s are cut short, never
double-counted.

*Original notes:* One order routed in pieces lands
a few ms apart, e.g. 7750P at 15:48:12–13, 250 + 650 + 550 lots at the same $44.70
within 200 ms, shown as three rows. Measured: **175 SPXW and 40 SPY** flagged orders
(≥ $100k) had a same-contract, same-price print ≤ 250 ms before them.

- **Where:** `flag_orders()` again: cluster same contract + same price within a short
  window (start at 250 ms; measure how the count moves at 50/100/500 ms before
  choosing). This changes the `(ts_ms, right, strike)` key's meaning to "first fill of
  the cluster". Say so in migration comments, and note the re-send can move a
  cluster's first fill.
- **Order with item 1:** decide whether a package's legs can also be split across ms.
  Do 1 first and re-measure.
- **Test must pin:** fills 1 ms apart at one price merge; at different prices don't;
  outside the window don't.

**3. The `SWEEP` exchange count is a lower bound — FIXED 2026-09-29, not deployed.**

*Status.* store.py's unique key is now `prints_key (symbol, ts_ms, price,
size, bid, ask, exch)`; `migrate()` drops the old `prints_tuple` and builds
it on the recorder's first start after the update — **a one-off index rebuild
over the whole tape.sqlite, so start the recorder a few minutes early that
day.** A missing exchange is stored as `''`, not NULL, since NULLs never
collide in a unique key and repeats would stop folding. The repeat
accounting 6.10 settled is unchanged by construction: the same arrivals are
split over more rows instead of counted on one, so `SUM(size * seen)` is
identical (pinned by a test). Rows recorded before the update keep their
folded counts. The rail's SWEEP tooltip now says older sessions may
undercount.

*Mutation-tested (1b, 2 and 3 together):* 15 recorder rules (window
boundary, price equality, min piece, package exclusion, chain vs.
from-first, look-back, look-ahead, range filter, exchange union, exch in
key, '' vs NULL, old index dropped, singles as legs, put columns, field
sent), 6 chart rules and 3 server rules — all caught. Two survived the first
fixtures (the 9-lot piece was too cheap to be read at all, and the leg test
had no puts) and one chart rule (a separated session with no legs showing no
share instead of 0%); all three fixed.

*Original notes:* `prints`' unique key is
`(symbol, ts_ms, price, size, bid, ask)` with no `exch` (store.py), so identical fills
on two exchanges fold into one row with `seen = 2`. Contracts stay right; the
exchange count undercounts. Pinned by
`test_identical_fills_on_two_exchanges_count_as_one_exchange`, which must change if this
is fixed. SPY only: SPXW is Cboe-only (0 multi-exchange orders in ~1M).

- **Fix:** add `exch` to the unique index. It's a store migration on the recording
  machine (rebuild the index; old rows keep their folded counts), so check first that
  it doesn't break the repeat accounting 6.10 settled: repeats would then be split
  per exchange rather than folded, and every `SUM(size * seen)` must still reconcile
  with Tradier's volume counter at ~1.00×, as 6.10 measured.
- **Worth it only if SWEEP turns out to matter to the operator**; SPY has 399 sweeps
  at $250k+ a day already visible with the lower-bound count.

**Go-live for 1b, 2 and 3, in order:**
1. `npx wrangler d1 migrations apply gex-dashboard --remote` (0009) — first,
   or every ingest carrying `pkgStrikes` fails (the recorder retries, so
   nothing is lost, but nothing lands).
2. `npm run deploy`.
3. Copy `recorder/` (`pusher.py`, `store.py`) to the recording PC, before
   09:20 with a few minutes' margin for the index rebuild.
4. Optional: `python pusher.py --resend` re-sends every retained day with
   packages, splits and `pkgStrikes`. Days not re-sent draw as gaps in the
   two spread views (the hint says so) and in full under "All".

*Done 2026-09-29.* Steps 1–3 done, then `--resend` re-sent 1,615 minutes —
09-28 only, all four roots, every minute now carrying `pkgStrikes` (checked in
D1). The recording PC's tape held no other day: the operator had deleted the
09-25 tape, and 09-23/24 were recorded on the dev PC, whose data is also
gone. So **09-23, 09-24 and 09-25 can never be separated or split-merged**;
their stored flow is intact and draws under "All", but opens blank in the
default "Outright only" view until it ages out of retention (~2026-10-25).
The first live session with the new recorder is 09-29 — check the summary's
spread-leg share and that the index rebuild didn't delay the 09:20 start.

**Smaller, noted in passing:**

- The narrow-screen card was verified only by deleting the media rule in-page; check it
  on a real phone and a sub-1600px window.
- `flags.js`'s pure helpers (`leanOf`, `spotAt`, `mergeFlags`, `exceedsOi`) have no
  test yet. They're shaped for the same brace-matching extraction as `test:flowchart`;
  `mergeFlags`' "a re-read replaces everything after `since`" is the one to pin first,
  since dropping it would let a deleted flag linger on screen until reload.


---

## Phase 8 — 1DTE tape and open/close inference — RECORDING LIVE 2026-10-01, UPLOADED BUT NOT SHOWN

> **Status (2026-10-01): step 2 of 8.3 is live** — SPXW 1DTE is recorded on the 0DTE
> connection (recording PC since 12:29 ET that day) and every chain's open interest is
> snapshotted each morning and uploaded to D1 (`open_interest`, migration 0010). The 1DTE tape **uploads**, and the server hides
> it from every read until its expiration's own day (8.4) — nothing on the site shows it.

### 8.0 Checks to run on 2026-10-02 (first full day) — not yet done

Run after the recorder's 09:20 ET start. All three read production; nothing needs the
recording PC. Tick them off here with the measured result.

1. **Did the overnight OI settlement land by 09:20?** Compare the 10-02 contracts'
   OI from the 10-01 and 10-02 snapshots:
   ```
   npx wrangler d1 execute gex-dashboard --remote --command "SELECT COUNT(*), SUM(b.oi <> a.oi) changed, SUM(b.oi - a.oi) net FROM open_interest a JOIN open_interest b ON b.contract = a.contract AND b.trade_date = '2026-10-02' WHERE a.trade_date = '2026-10-01' AND a.expiration = '2026-10-02'"
   ```
   Most of ~602 changed = the snapshot works. ~0 changed = 09:20 is too early and
   first-wins locked in yesterday's figure: move the snapshot later (or make it
   last-wins until 09:30) in `store.add_open_interest`/`record.py`. Note 10-01's 1DTE
   tape only starts 12:29 ET, so this day's ΔOI won't reconcile against its tape —
   10-05 is the first clean pair.
2. **Does the 1DTE's at-mid share hold over a full day?** It was 46% at mid (vs 19% on
   the 0DTE) in an 8-minute probe on 10-01. Measure on the stored 10-02 1DTE tape
   (10-01 12:29–16:05) and on Monday's 10-05 1DTE recorded on 10-02:
   ```
   npx wrangler d1 execute gex-dashboard --remote --json --command "SELECT strikes FROM flow_series WHERE symbol = 'SPX' AND root = 'SPXW' AND expiration = '2026-10-02' AND minute_ms < 1790913600000"
   ```
   (sum columns by side — FLOW_COLUMNS order in `flowSeries.ts`; the cut is 04:00 UTC
   10-02). If most 1DTE flow is unclassifiable, the open/close read (8.3 step 3) has to
   be built on it knowingly.
   *Interim, 10-01 13:40 ET:* the first 78 minutes stored (12:29–13:36, 73,071
   contracts) read **29% mid**, 15% ask, 18% near-ask, 24% near-bid, 14% bid — much
   less mid than the 8-minute probe's 46%. Re-read on the full day before concluding.
3. **Does the site show 10-02 from 09:20 only?** `/api/flow-history?symbol=SPX&root=SPXW&expiration=2026-10-02`
   must start at 09:20 ET 10-02 (no 10-01 minutes), `/api/flow-sessions` must list
   10-02 once with its own-day count, and `/api/flow-sessions` must **not** yet list
   10-05. Also glance at the chart and large-orders rail in a browser.
> Raised by the operator 2026-09-30. Record the *next* expiration's time & sales
> alongside the 0DTE, so that when a 1DTE turns 0DTE we already hold a day of
> aggressor flow on it — and, more importantly, so open/close can be inferred at all.

### 8.1 Why 1DTE is the only way to learn open vs close

The tape never says whether a print opened or closed a position. The only thing
that does is **open interest**, which the OCC settles once, overnight. A 0DTE
contract expires before its trades ever reach an OI print, so **every 0DTE print
recorded in Phase 6 is permanently unresolvable** on open/close. A 1DTE contract
gets exactly one overnight OI settlement before it expires. So, per contract:

- **ΔOI (next morning − this morning) = contracts opened − contracts closed** that day.
  10k traded with OI +9k ⇒ mostly opening; 10k traded with OI −8k ⇒ mostly closing.
- **Crossed with the aggressor side we already classify (6.10)**, that becomes a
  positioning read: bought at the ask + OI up ⇒ customers opened longs, dealers
  short. Real settled data, not a heuristic.
- On the 0DTE day the same contract starts with a **measured carried-in position**
  per strike; opposite-side prints at those strikes become *candidate* closes. That
  last step is still an estimate, bounded by the measured starting point.

**Limit, stated plainly:** this is net, per contract, per day — not a label on each
trade. Per-trade open/close tags exist only in the exchange's paid Open-Close
dataset (volume split by open/close and customer/firm). Worth pricing if this ever
becomes the core of the product; everything in this phase uses data already
reachable. The existing `>OI` flag tag (flags.js) is the one per-trade signal
available free: an order larger than prior OI must be at least partly opening.

### 8.2 What the recorder change involves

Most of the plumbing is already expiration-keyed — `prints`/`sessions` in the
local store, `push_expiration()` in pusher.py, and the `flow_series`/`flow_flags`
combo key on the server — so recording a second expiration is mostly "subscribe
two expirations instead of one" (`config.py` currently takes a single
`--expiration`, default `et_today()`). Four open questions:

1. **Stream size — answered 2026-09-30/10-01: it doesn't fit.** The stream refuses a
   subscribe over 2,000 symbols (probed with the quarter-end fix, `subscription.py`),
   and a second subscribe replaces the first. Counted 2026-10-01: four 0DTE chains
   1,948, four 1DTE chains 2,128. Settled on SPXW 1DTE only, on the one connection;
   see 8.4. **A second connection does work** (probed the same day, 8.4), so the cap
   is per connection, not per account.
2. **A daily OI snapshot — doesn't exist yet and is the prerequisite for 8.1.**
   One chain call per recorded expiration each morning (the chain already carries
   `open_interest`), stored per contract in a small new D1 table. KV snapshots
   hold only the latest OI and are overwritten, so they can't serve as the history.
   Take it after the OCC print lands and before the open.
3. **Overnight.** SPXW trades in Cboe's GTH session and the recorder stops at
   `--until 16:05`. Much 1DTE positioning may happen overnight; decide whether to
   extend recording hours for the 1DTE chain (the OI delta covers the overnight
   either way, so this affects the tape view, not the open/close numbers).
4. **Chart shape.** An expiration's aggressor-flow view would span two days.
   Preferred: a per-strike **carried-in column** (prior day's net bought/sold, and
   ΔOI once settled) beside today's grid, rather than stretching the time axis
   across the overnight break.

Friday's 1DTE is Monday's expiration, so "1DTE" means *next listed expiration*,
not calendar tomorrow.

### 8.3 Suggested order

1. **Probe** the ~4,000-symbol subscription on a weekend. No risk.
2. **Record 1DTE and start the morning OI snapshot** — data collection only, no UI.
   Time-sensitive in the way 6.15's lost 09-23/24/25 tape was: a day not recorded
   can't be recovered later.
3. After a few days of data, **compute open/close by strike**, check it by hand
   against the tape, and only then put it on the chart and in the persona's tape
   block (`persona/tape.ts`).

### 8.4 What was built (2026-10-01) — recording only

**Scope: SPXW's 1DTE, beside all four 0DTE chains, on the one connection.** Volume
share by distance from spot, measured off each chain's own volume at ~12:00 ET:

| Chain | ≤2% | ≤3% | ≤4% | ≤5% |
|---|---|---|---|---|
| 0DTE SPXW | 96.3% | 98.7% | 99.8% | 99.9% |
| 1DTE SPXW | 59.7% | 77.4% | 93.1% | 98.2% |
| 1DTE QQQ | 77.9% | 88.0% | 90.9% | 91.9% |
| 1DTE NDXP | 62.1% | 77.3% | 84.1% | 89.3% |

1DTE trades far wider than 0DTE and is ~1/6 its size (SPXW 300k vs 1.8M contracts
that day). Fitting all four 1DTE chains in would cut every chain to ~±4% and lose
7–16% of the 1DTE volume; SPXW alone (602 symbols) lets `subscription.fit()` keep
every chain to **±9.5%** (2,554 → 2,000 symbols), which kept ≥99.8% of each 0DTE
chain's volume and 99.6% of the SPXW 1DTE's. Operator's call: the underlyings
rarely move 2% in a day, so a ±9.5% window re-centred every 15 minutes is ample.
NDXP's 1DTE was 2.7k contracts — not worth the room.

What changed in `recorder/`:

- **`--next-combos`** (default `SPX:SPXW`, `""` = 0DTE only). The 1DTE is the next
  *listed* expiration from `/markets/options/expirations` with `includeAllRoots=true`
  — without it SPX lists only its monthlies (10-16 came first on 10-01) — confirmed
  by the root's chain listing contracts (`tradier.next_listed()`).
- **Chains are keyed `(root, expiration)`** ("legs") in `record.py`; `fit()` needed
  no change, it ranks every leg by relative distance alike. **One `sessions` row per
  expiration per connection**, so the pusher's coverage stays per expiration — a
  SPY 1DTE that isn't recorded never uploads as "nothing traded".
- **`open_interest` table** (store.py): every chain fetch offers each contract's OI
  for today's ET date, first one wins, `taken_ms` kept. On 10-01: 1,948 0DTE rows
  and 602 1DTE rows. The 0DTE snapshots matter too — tomorrow's 0DTE morning is the
  closing half of today's 1DTE pair.
- **Carried-in tape is uploaded but never read** (changed the same day). The first
  version held it back in the recorder (`pusher.expiration_day_start()`), because the
  server stores flow by combo and every read had no day filter: the 1DTE day would
  have shown in the next day's aggressor-flow chart, large-orders rail, session
  picker and persona tape block as that day's session. Operator's call: upload it so
  it's on the server, just don't use it yet. So the filter moved to the server —
  `expirationDayStartMs()` in `flowSeries.ts`: `readFlowMinutes`, `readFlowFlags` and
  `readFlowSessions` return nothing stamped before **04:00 UTC on the expiration date**
  (00:00 EDT / 23:00 EST the evening before — both inside the recorder's off hours,
  and one rule with no zone database, so the TS and SQL forms agree). Every consumer
  goes through those three, the persona's tape block included. The only things that
  see carried-in rows are the admin panel's row counts (storage, which is right) and
  a direct `wrangler d1 execute --remote` query, which is how to read them for now.
  **Deploy order: Worker first, then the recorder's `pusher.py`** — the other order
  puts a 1DTE day on the live chart until the Worker lands.

Tests: `test_onedte.py`, 15 tests (suite 86 → **101**), mutation-tested 12 ways
(the upload block put back, `includeAllRoots` dropped, today counted as next, unlisted
date not skipped, dates unsorted, a later OI snapshot overwriting, missing OI not
skipped, sessions filed under the 0DTE, session count not per expiration, stats not
split by day, no OI at startup, an empty leg claiming coverage) — all caught; the
last survived the first fixtures and got its own test. The server filter is pinned by
5 `test:routes` checks (ingest accepts a carried-in minute; flow-history, flow-flags and
flow-sessions don't return it; all three do on its own day), routes 204 → **209**,
mutation-tested 5 ways (each read's filter dropped, the SQL rule disagreeing with the
TS one, the TS rule hiding the expiration's own day) — all caught. The existing ingest
fixtures moved from expiration 2099-01-01 to 2000-01-01, since their "now" minutes are
exactly what the filter hides under a future expiration.

**Second connection probed 2026-10-01, 12:08:41–12:16:50 ET.** The new recorder ran
on the dev PC (uploads disabled, scratch data dir) while the live recorder ran on
the Win10 PC. Neither connection dropped — production has every minute 09:20–12:15
with no gap — and for 12:09–12:15 the two tapes agreed **to the contract** on SPXW
(31,750) and QQQ (63,491). SPY (132,590 vs 133,105) and NDXP (819 vs 830) fell short
by exactly the volume at strikes outside the probe's ±9.5% window, i.e. the trim,
not the stream. Same account, two machines; a second connection from one machine
wasn't tried but has no reason to differ.

**Operator's call (2026-10-01): stay on the single connection; any *new* symbol gets
a connection of its own** rather than squeezing into this one's 2,000. That would
also be the way to add SPY/QQQ/NDXP 1DTE untrimmed, if ever wanted.

First look at the 1DTE in that window: 3,140 SPXW 1DTE contracts (~1/12 of the
0DTE's 36,902), 138 contracts traded, strikes 6960–7950. **46% printed at mid**
against 19% on the 0DTE, with only 12%/13% at the ask/bid (0DTE 30%/30%). If that
holds over a full day, most 1DTE flow is unclassifiable by side — measure it on the
first full session before building the open/close read on it.

**Open interest uploads too (added 2026-10-01, migration 0010).** The operator asked
whether the site already kept OI across its 10 expirations. It reads it on every
refresh, but only into the KV snapshot, which each refresh overwrites; `gex_series`
holds scalars and `volume_series` per-strike volume, neither OI — so no day-over-day
OI history existed anywhere. The Worker could have kept one from its first refresh
each morning, but that adds work to the refresh path and keeps only the 160-strike
window; the recorder's snapshot is every contract of every recorded chain. So:
`POST /api/tape/open-interest` (same `TAPE_INGEST_TOKEN` gate, shared with the flow
ingest via `authedJsonBody()` in `routes/tape.ts`) takes `{tradeDate, contracts:
[{symbol, oi, takenMs}]}`; root, expiration, right and strike are parsed from the
OCC symbol server-side (`src/openInterest.ts`), stored by `(trade_date, contract)`,
replaced on re-send, swept at 30 days. `pusher.push_open_interest()` runs after the
flow in every push and sends a day whole whenever its local row count has grown
(`oi_uploads`, per target), 2,000 rows a request; `--resend` clears that too. **No
public read** — query with `wrangler d1 execute gex-dashboard --remote`. Tests:
routes 209 → **222** (gate, validation, re-send, the 04:00 UTC boundary from both
sides), tape 101 → **108**, mutation-tested 12 ways server-side and 7 recorder-side,
all caught; uploaded end to end against `wrangler dev` (2,550 rows, totals matching
the recorder's). Deploy order: migration 0010 remote, then the Worker, then the
recorder's `pusher.py` and `store.py` — a recorder ahead of the Worker gets a 404
on every push (logged once, retried; flow still uploads, since OI goes after it).

**Still to check, from the first live day:**

- **Is the chain's OI already the overnight settlement at 09:20 ET?** If Tradier
  hadn't updated it yet, first-wins locks in the stale figure. Check on 10-02: the
  10-02 contracts' OI rows for trade dates 10-01 and 10-02 must differ on most
  strikes. If they're identical, take the snapshot later (or last-wins before 09:30).
- **Calendar spreads stay unrecognised.** Package grouping (6.15) runs per
  expiration, so a 0DTE/1DTE calendar's two legs still flag as two single orders,
  as before. Now that both legs are on the tape it *could* be grouped.
- The 1DTE's overnight (8.2 item 3) is not recorded: the recorder still stops 16:05.

