# Feed measurements: how complete each source's trades and order book are

Measured numbers, dated, so questions like "does Tradier get every trade?"
have an answer on file. Add new measurements as new dated sections; don't
overwrite old ones (feeds change).

## 2026-11-25: SPY, IBKR vs Tradier vs tastytrade (Windows PC, 0.9.54)

All three recorded SPY (shares + 0DTE options) on the same PC at the same
time: IBKR from the app's own recorder, Tradier and tastytrade from two extra
`OpenDashboard.exe record --connection <id> --combos SPY:SPY` runs.
Scripts used: `compare3.py` and `missing.py` (session scratchpad, not kept;
the queries are described below).

### Stock trades against official volume (09:54-10:06 ET, 13 min)

"Official" = Tradier's 1-minute SPY bars (`/markets/timesales`), which carry
consolidated volume. Recorded = `SUM(size * seen)` from `stock_prints`.

| Source     | Shares    | % of official | Missing  | Trades |
|------------|-----------|---------------|----------|--------|
| Official   | 3,278,569 | 100%          |          | (bars give no trade count) |
| IBKR       | 3,167,688 | 96.6%         | 110,881  | 49,105 |
| Tradier    | 2,896,726 | 88.4%         | 381,843  | 25,497 |
| tastytrade | 0         | -             | -        | 0 (connector drops share trades on purpose: Nasdaq only) |

- **10:00 minute:** official 518,849, IBKR 406,184, Tradier 377,048. Both
  feeds miss ~110-140k shares there: most likely one or more large prints
  counted in the volume but never sent live. Only gap of its kind in the window.
- **Without 10:00:** IBKR 2,761,504 vs official 2,759,720 (~100%); single
  minutes differ by up to +/-4% only from trades landing either side of a
  minute boundary. Tradier 91.3%, short 8-10% in every minute.
- **Trades:** Tradier has about half of IBKR's trade count for 9% fewer
  shares, so what it misses is mostly small trades.
- **Delay (receive time - trade time, median):** IBKR 1 ms, Tradier ~414 ms.
  (IBKR stamps tick-by-tick trades in whole seconds; the recorder uses arrival
  time to the ms, see recorder/ibkr_live.py.)

### SPY shares by exchange (IBKR tape, from 09:54 ET)

| Exchange              | Shares | Trades |
|-----------------------|--------|--------|
| FINRA (off-exchange)  | 47.9%  | 37.1%  |
| NASDAQ                | 17.1%  | 19.0%  |
| ARCA                  | 13.0%  | 15.5%  |
| BATS                  | 6.9%   | 8.9%   |
| DRCTEDGE (EDGX)       | 3.8%   | 5.0%   |
| NYSE                  | 3.7%   | 5.0%   |
| IEX                   | 2.4%   | 2.9%   |
| MEMX                  | 1.7%   | 2.3%   |
| PSX                   | 1.3%   | 0.7%   |
| BYX                   | 0.8%   | 1.3%   |
| EDGEA                 | 0.7%   | 1.1%   |
| PEARL, TXSE, BEX, others | <1% together | |

So a Nasdaq-only feed (tastytrade's shares) is at most ~17% of SPY's shares.
(On 2026-11-17 tastytrade's SPY shares were 52% of Tradier's just after the
open, a different window and measure: see docs/order-flow-guide.md.)

### 0DTE options (09:54-09:58 ET)

| Source     | Contracts | Trades | Strikes | Delay p50 |
|------------|-----------|--------|---------|-----------|
| Tradier    | 225,158   | 47,646 | 170     | 380 ms    |
| tastytrade | 225,158   | 47,646 | 170     | 378 ms    |
| IBKR       | 193,532   | 23,366 | 78 (679-717) | ~1.2 s |

- Tradier and tastytrade matched exactly: separate recordings (different rows,
  arrival times, exchange counts), both complete OPRA feeds.
- IBKR records only near-the-money strikes (market-data line limit). On its
  78 strikes (09:54-09:59): IBKR 240,026 vs Tradier 238,983 = 1.004x, i.e.
  complete there. Those strikes held 85% of the volume; far strikes (e.g. 720C)
  are missing.

### Rerun over 30 min (09:54-10:23 ET, checked ~10:25)

| Source  | Shares    | % of official | Trades  |
|---------|-----------|---------------|---------|
| Official| 9,541,024 | 100%          |         |
| IBKR    | 9,392,644 | 98.4%         | 104,131 |
| Tradier | 6,213,977 | 65.1%         | 53,008  |

- **The 10:00 gap was a bar not yet final:** Tradier's 10:00 bar was later
  revised from 518,849 to 406,480; IBKR had 406,184. Fresh bars can run
  high, so compare only minutes a few minutes old. 10:20 showed the same
  (official 517,755 vs IBKR 365,743) when only ~5 min old.
- **Tradier drops off-exchange reference-price prints.** IBKR carried
  2,643,942 shares in prints of 100k+ shares, all FINRA, all at **$718.53
  while SPY traded ~$703**, repeating sizes (881,314 x2 at 10:11:26 and
  10:22:37; 125,902 x7). Tradier had none of them (its biggest print within
  5 s: 520-4,362). They count in the official volume, so Tradier's % fell to
  65%. They are not aggressor trades (price ~$15 away from the quote; likely
  VWAP / prior-reference / late reports).
- By size bucket, Tradier vs IBKR: 10k-100k equal (16,220 both), 1k-10k
  98%, 100-1k 99%, under 100 shares 78% (1,815,530 vs 2,322,836). So Tradier
  misses odd lots, not round lots.
- **Bug found:** server/prints.py treats a print as a late report (no side, no
  price move) only when `exch == "D"` (Tradier's code for FINRA). IBKR labels
  the same prints `"FINRA"`, so these $718.53 prints count as aggressive buys
  in delta / footprint / large prints from IBKR. The side is already "ask"
  in the recorded row (recorder classify.py marks price above ask as ask).
- Options over 31 min: Tradier = tastytrade again (1,252,557 contracts each);
  IBKR 1,100,479 on 89 near-the-money strikes, same per strike as the others.

### 11:04-11:11 ET: tastytrade shares on (0.9.56), /ES IBKR vs tastytrade

All recorders up by 11:02:46; full minutes from 11:04 compared.

| SPY shares | Shares  | Trades |
|------------|---------|--------|
| IBKR       | 578,310 | 14,360 |
| Tradier    | 519,386 | 5,351  |
| tastytrade | 343,957 | 9,630  |

- tastytrade = 59% of IBKR, not the ~17% "Nasdaq only" predicted. Every
  print is labelled "Q", but matched to IBKR's prints by second + price +
  size, its shares fall on FINRA (off-exchange) 145k, NASDAQ 85k, no match
  63k, ARCA 17k, others small. The match is loose (common 100-share prints
  at one price in one second can pair wrongly), so "Q" looks like more than
  the Nasdaq exchange, possibly Nasdaq plus off-exchange prints reported
  through Nasdaq's facility. Unproven: 2026-11-17's probe said Nasdaq only.
- tastytrade has more round lots and fewer odd lots than IBKR's on-exchange
  prints (odd lots: tt 121k vs IBKR lit 197k).

| /ES contracts | Contracts | Trades |
|---------------|-----------|--------|
| IBKR          | 18,801    | 9,551  |
| tastytrade    | 18,822    | 15,854 |

- **IBKR /ES is complete while it also records SPY:** 99.9% of tastytrade's
  contracts, every minute within ~1% (11:04 2,280 vs 2,265 ... 11:10 3,379 vs
  3,403). IBKR reports fewer, larger trades (9,551 vs 15,854): it groups
  fills of one order that tastytrade sends one by one.

### Why tastytrade's SPY tape is short (11:04-11:26 ET)

tastytrade 1,438,129 shares vs IBKR 2,634,502. Sub-penny prices (not a
half-penny) can only come from off-exchange: tastytrade had 187,345 such
shares, Tradier (all venues) 160,296, IBKR 0 (**IBKR rounds stock prices to
whole cents**). tastytrade minus IBKR's Nasdaq family (NASDAQ + BEX + PSX,
550,051) = 888,078 = 95% of IBKR's off-exchange (935,690). So tastytrade =
Nasdaq's exchanges + nearly all off-exchange, and none of ARCA, NYSE, Cboe
(BATS/EDGX/BYX/EDGA), IEX, MEMX: ~40-45% of SPY. Every print says "Q".
Consistent with a Nasdaq Basic / Last Sale-type feed (inference: the vendor
agreement isn't visible).

## 2026-11-25: QQQ, IBKR vs Tradier vs tastytrade (11:32-11:40 ET)

IBKR from the app's recorder (the user switched it from SPY to QQQ);
Tradier and tastytrade from source-code test recorders. Official = Tradier
1-minute bars.

| Source     | Shares    | % of official | Trades (11:32-11:39) | Sub-penny |
|------------|-----------|---------------|----------------------|-----------|
| Official   | 1,199,459 | 100%          |                      |           |
| IBKR       | 1,213,860 | 101.2%        | 25,725               | 0         |
| Tradier    | 885,525   | 73.8%         | 6,587                | 58,244    |
| tastytrade | 754,271   | 62.9%         | 19,181               | 63,402    |

- IBKR QQQ by exchange: FINRA 50.7%, NASDAQ 16.8%, ARCA 10.5%, EDGX 8.1%,
  BATS 7.6%, IEX 1.9%, NYSE 1.4%, MEMX 1.2%, EDGA 0.5%. Nasdaq family 17.1%
  + off-exchange 50.7% = 67.8%; tastytrade minus Nasdaq family = 93% of
  off-exchange. Same pattern as SPY.
- 11:33: official 276,957, IBKR 278,186, tastytrade 231,794, Tradier only
  107,394: a large off-exchange print Tradier didn't send.
- Tradier QQQ 74% (SPY was ~90%): matches 2026-11-17's finding that
  Tradier's QQQ tape is much less complete than its SPY.

### Off-exchange prints vs the stamped quote (IBKR)

| | SPY 09:54-11:30 | QQQ 11:32-11:42 |
|---|---|---|
| Off-exchange share of all shares | 46% | 49% |
| At/inside bid-ask | 34.0% | 38.9% |
| Up to 5c outside | 19.5% | 26.0% |
| 5c-$1 outside | 6.3% | 31.4% |
| Over $1 away (reference prints) | 40.1% | 3.6% |

Inside-quote trades average 35-55 shares (retail / dark pool). The 1-cent
late rule also drops the "up to 5c" group, which is mostly real-time trades
against a stale quote.

### IBKR's buy/sell side is unreliable (stale quote stamp)

Trades matched one-to-one with Tradier's (same price + size, unique within
a few seconds, 200+ shares):

| | SPY (6,098) | QQQ (1,049) |
|---|---|---|
| Same side as Tradier | 60.5% | 57.0% |
| Opposite side | 24.0% | 27.8% |
| Exchange trades inside their stamped quote: IBKR | 54.4% | 38.0% |
| Exchange trades inside their stamped quote: Tradier | 81.3% | 70.1% |
| Tradier trade time minus IBKR arrival (median) | -550 ms | -545 ms |

An exchange trade has to print at or inside the quote (bar sweeps), so a
good stamp brackets nearly every one: IBKR's quote is ~0.5 s late (trade
time = arrival; quote line sampled ~250 ms). On SPY exchange trades that
Tradier calls buy or sell (3,492), IBKR's quote side agreed 66.8%, a tick
rule on IBKR's own trades (up/down from the last different price) 81.3%.
Volume from IBKR is right; its side is not, as recorded today.

**Fix tested (QQQ 12:17-12:23 ET):** tick-by-tick AllLast + BidAsk on ONE
connection (read-only, client 64; IBKR /ES recording paused to free the
slots), each trade stamped with the last quote received before it in IBKR's
own order. Round-lot exchange trades inside that quote: **80.6%**, against
35.3% for the app's current stamp and 70.9% for Tradier's own quote over the
same minutes. Side vs Tradier on 2,273 matched trades: 70.5% same, 22.5%
opposite (Tradier's quote fits worse, so part of that is Tradier's error);
the tick rule agreed 79.1%. The test connection got 27,324 trades / 2,134,562
shares vs the app recorder's 25,414 / 1,988,966 over the same span.
Cost: two of IBKR's ~3 tick-by-tick slots per stock (AllLast + BidAsk).
(Earlier separate-connection BidAsk scored 70.1%; two first attempts had a
script bug, ib_async empties tickByTicks every update.)

### Conclusions

- **Stock order flow / footprint:** IBKR is complete (every venue incl.
  off-exchange, every trade). Tradier ~9% short on shares, ~half the trades.
  tastytrade unusable for shares (Nasdaq only).
- **Options:** Tradier or tastytrade give the whole chain, faster. IBKR
  matches them strike for strike but only near the money.

### SPY order book (IBKR smart depth): only IEX

IBKR's 2152 message at book start (09:47:11):
- Depth received: **IEX** only (free).
- Need extra market-data permissions for depth: **NASDAQ (TotalView), BATS
  (Cboe BZX), ARCA (ArcaBook), BEX, NYSE**.
- Top of book only: BYX, AMEX, PEARL, T24X, MEMX, EDGEA, OVERNIGHT, TXSE,
  CHX, NYSENAT, IBEOS, PSX, LTSE, ISE, DRCTEDGE.

The recorded book had 15 levels a side (20 asked) with 50-800 shares per
price: IEX's book, a small slice. Adding depth subscriptions needs no code
change (smart depth merges them, book_row sums one price across exchanges).
No subscription shows hidden or off-exchange liquidity (~48% of SPY shares
traded off-exchange above). /ES (CME, one exchange) is complete within the
levels IBKR sends.

### Live in 0.9.57 (QQQ, 12:36-12:38 ET)

App's IBKR recorder with the tick-by-tick quotes: 812 round-lot exchange
trades, 77.1% inside their quote (35% before the change); Tradier's own over
the same minutes 59.1%. No tick-by-tick refusals in the recorder log.

### Live in 0.9.57 (SPY, 12:42-12:46 ET)

| SPY        | Shares  | Trades | Round-lot exchange trades inside quote |
|------------|---------|--------|----------------------------------------|
| IBKR       | 510,189 | 8,755  | 86.7% of 750 (54.4% before the change) |
| Tradier    | 456,684 | 4,879  | 84.8% of 755                           |
| tastytrade | 282,528 | 4,486  | 94.0% of 612 (Nasdaq-family trades only) |

IBKR vs Tradier on 294 uniquely matched trades (200+ shares): same side
85.7%, opposite 4.1% (before: 60.5% / 24.0%). IBKR granted SPY both
tick-by-tick streams (no refusals; 80 option lines as before).

### Options buy/sell side (SPY 0DTE, 12:42-12:51 ET, IBKR's strikes only)

| Source     | Trades | Inside quote | Contracts buy / sell / mid |
|------------|--------|--------------|----------------------------|
| IBKR       | 26,299 | 85.4%        | 46% / 47% / 7%             |
| Tradier    | 40,118 | 92.2%        | 47% / 48% / 5%             |
| tastytrade | 40,118 | 92.2%        | 47% / 48% / 5%             |

- Tradier vs tastytrade on 21,340 matched trades: 100.0% same side (one
  OPRA tape, quote sent with each print).
- IBKR vs Tradier on 10,792 matched trades: 84.2% same, 6.1% opposite.
  IBKR options come from RTVolume on a market data line, quote from the same
  line (sampled ~100 ms); fewer trades for the same contracts (close prints
  arrive as one). Tick-by-tick quotes per option contract aren't possible
  (~3 slots per account).
- Totals barely differ (46/47 vs 47/48): IBKR's errors mostly cancel out in
  aggregate delta, not in per-trade sides or large prints.

## 2026-12-01: Level 2 by broker (Schwab streamer, Windows PC)

Who sends an order book at all:

| Source     | Stocks                                  | Futures (/ES, /NQ)             |
|------------|-----------------------------------------|--------------------------------|
| IBKR       | depth per exchange (IEX only so far)    | CME depth (paid permission)    |
| Schwab     | NASDAQ_BOOK, NYSE_BOOK (see below)      | none                           |
| Tradier    | none (Level 1 only, per its docs)       | none                           |
| tastytrade | none (DXLink lists no depth events)     | none                           |

Schwab futures, tried live 00:50 ET with /ES trading (LEVELONE_FUTURES
streamed fine as a control): FUTURES_BOOK answers code 11 "Service not
available or temporary down" (known name, switched off); CME_BOOK,
LEVELTWO_FUTURES, FUTURES_OPTIONS_BOOK answer code 21 "Bad command
formatting" (unknown names) and Schwab closes the socket.

### Schwab stock books (09:31-09:32 ET, 60 s, account status NP)

Subscriptions accepted with no extra permission. 61 updates in 60 s for the
busy symbols: a whole-book snapshot once a second, not every change.

| Book        | Symbol | Bid / ask levels | Inside the book                        |
|-------------|--------|------------------|----------------------------------------|
| NYSE_BOOK   | SPY    | 7 / 7            | 735.80-737.32, all 15 exchanges        |
| NASDAQ_BOOK | SPY    | 15 / 14          | 588-882: Nasdaq market makers' stubs   |
| NASDAQ_BOOK | QQQ    | 11 / 9           | 656-666.5, exchanges + market makers   |
| NASDAQ_BOOK | NVDA   | 13 / 10          | 155-161                                |
| NASDAQ_BOOK | AAPL   | 14 / 14          | 344-354                                |
| NYSE_BOOK   | IBM    | 10 / 11          | 230-258                                |
| NYSE_BOOK   | JPM    | 10 / 11          | 308-342                                |

- It is a Level 2 montage, not depth of book: each exchange (ARCX, NSDQ,
  NYSE, BATX, BATY, EDGX, EDGA, MEMX, IEXG, PHLX, MIAX, BOSX, CINN, TXSE,
  MWSE, AMEX) or market maker appears once per side, with its best price
  and size. Liquidity resting behind an exchange's best price isn't sent.
- Each level lists who is there, their size and a time (ms after midnight
  ET). SPY NYSE_BOOK at 09:32:08: bid 736.39 x600 (ARCX 160, IEXG 160,
  NSDQ 160, NYSE 120), ask 736.43 x2840 (NSDQ 1000, ARCX 480, PHLX 400,
  NYSE 400, MIAX 320, EDGX 120, MEMX 120).
- Use NYSE_BOOK for NYSE/Arca-listed symbols (SPY, IBM, JPM) and
  NASDAQ_BOOK for Nasdaq-listed ones (QQQ, NVDA, AAPL). NASDAQ_BOOK for SPY
  is mostly market makers' far-away placeholder quotes.
- Compared with IBKR (above): IBKR's SPY book is IEX's own depth, 15 levels
  of one venue; Schwab's is every venue's best price, about a dollar wide
  for SPY. Neither is a full consolidated depth of book. For futures, IBKR
  is the only source.

## 2026-12-06/07: /ES IBKR vs tastytrade (Mint, 0.9.65-0.9.66)

Both feeds recorded /ES side by side on Mint (`[recorder] futures_compare =
["tastytrade"]`, IBKR the main futures recorder).

### Volume: the same tape

18:31 ET 12-06 to 12:28 ET 12-07: IBKR 925,517 contracts, tastytrade
925,470. Every minute has prints from both; the median minute matches to
the contract, 80% within 2%; the busiest prices match to the contract.
Differences come in pairs across a minute boundary (IBKR's print time is
whole seconds). IBKR's prints arrive ~20 ms sooner (tastytrade's p50 21 ms,
p99 ~240 ms). IBKR missed trades twice overnight: 00:13 ET (16 prints / 20
contracts vs 67 / 113) and a 39-lot at 03:10:15 at 7295.00, a point off the
market, likely a calendar-spread leg (roll week), which IBKR may not send.

### Buy/sell side: tastytrade matches CME; IBKR is an estimate

- Before 0.9.66 (18:31-20:03 ET): IBKR stamped prints with the market data
  line's quote, which lags. 19% of contracts unsided, 41% of prints stamped
  with a 2-tick spread (tastytrade 13%), side against the price's move 38%
  of the time (tastytrade 11%). Cumulative delta +107 vs tastytrade -804;
  delta sign agreed in 51 of 92 minutes.
- 0.9.66 (cee2e58): futures take IBKR's tick-by-tick BidAsk stream, each
  print the last quote before it. 20:37 ET to 12:28 ET: delta -5,911 vs
  -5,936, 0.4% unsided, same trade on the same side 66,689 contracts vs
  383 opposite, sign agreed in 925 of 951 minutes.
- Against CME's own aggressor flag (dxFeed's `aggressorSide` on
  tastytrade's TimeAndSale, which the app subscribes to but does not store),
  5 quiet minutes 21:22-21:27 ET, 418 prints: tastytrade's quote rule 446 of
  446 contracts right; IBKR (0.9.66) 124 of 141 matched contracts (88%).
  Caveat: tastytrade's quote and the flag come from the same dxFeed message,
  so this is not an independent check of dxFeed itself.

Owner's call: tastytrade for /ES data. The futures recorder follows the
trade_stream pick (IBKR, for stocks), so tastytrade /ES comes from
futures_compare.

## 2026-12-07: NVDA shares and options, IBKR vs tastytrade vs Tradier (Mint, 0.9.66)

12:38-12:48 ET. IBKR from the main recorder; tastytrade and Tradier from
recorders started by hand for the test.

### Shares

| | IBKR | tastytrade | Tradier |
|---|---|---|---|
| Shares | 4,217,497 | 3,178,734 (75%) | 3,133,515 (74%) |
| Trades | 41,272 | 35,597 | 10,613 |
| Odd-lot trades | 73% | 78% | 0% |
| Side against the price's move | 15% | 21% | 14% |
| Unsided shares | 24% | 37% | 38% |

IBKR by venue: FINRA (off-exchange) 62%, Nasdaq 14%, Arca 8%, Chicago 4%,
the rest under 3% each. Matching every trade by time (+-2 s), price and
size, with prices rounded to the cent (IBKR rounds sub-penny prices to the
cent; tastytrade and Tradier keep 4 decimals, so an unrounded match falsely
doubles the gaps): neither tastytrade nor Tradier has trades IBKR lacks
(under 5,000 shares each). Their timestamps run 0.05-0.25 s ahead of IBKR's.

What each is missing, of IBKR's shares:

- tastytrade, 25%: by venue, FINRA 8%, Nasdaq 8%, Arca 80%, NYSE 74%, other
  exchanges 78%. It carries Nasdaq's own prints plus off-exchange prints
  reported through Nasdaq's TRFs, all tagged "Q" (a Nasdaq Basic-like
  feed). Hence ~75% of NVDA (mostly off-exchange) but ~17% of SPY (mostly
  on other exchanges, 2026-11-25). Not usable for stock order flow.
- Tradier, 26%: every odd lot (15% of shares), 71% of 10,000+ share prints,
  6-8% of round lots between, and 35 whole seconds of 600 with nothing.
  Every venue present. Looks like last-sale-eligible prints only.
- Both lack a 165,000-share and a 10,400-share print on NYSE Chicago that
  IBKR has (likely negotiated/special-condition prints).

### Options (today's expiration)

IBKR 45,187 contracts on 58 contracts traded (its ~80 near-the-money lines),
tastytrade 45,632 and Tradier 44,193 on 83. On the 58 all three recorded:
volume within 3%, delta +3,681 / +4,352 / +4,032.

### Conclusions

- /ES: tastytrade (same volume as IBKR, sides match CME's flag).
- Stock shares and stock order flow: IBKR, the only complete tape (every
  venue, odd lots, large prints). Stock delta stays rough on any feed: a
  quarter or more of the shares print between the bid and ask.
- Options: tastytrade or Tradier for the whole chain; IBKR only near the
  money.

## 2026-12-15: NVDA, all connections (Mint, 0.9.71)

09:31-10:11 ET (40 min, after the opening cross). IBKR (shares only) and
tastytrade from the app's recorders; Tradier from a recorder started by hand
at 08:51. Schwab has no trade-by-trade stream in its API, so it enters
through its 1-minute bars and its option chain. Script: `compare_all.py`
(session scratchpad, also ~/compare_all.py on Mint; output
~/compare-2026-12-15-a.txt). "Official" = Tradier's 1-minute bars.

### Shares

| | Shares | % of official | Trades | Odd-lot trades | Inside the spread | Delay p50 / p99 |
|---|---|---|---|---|---|---|
| Official (Tradier bars) | 39,335,151 | 100% | | | | |
| Schwab bars | 32,916,946 | 83.7% | | | | |
| IBKR | 39,400,913 | 100.2% | 392,889 | 71% | 30% | 1 / 211 ms (arrival-stamped) |
| Tradier | 32,916,891 | 83.7% | 113,635 | 0% | 48% | 40 / 493 ms |
| tastytrade | 27,480,184 | 69.9% | 318,352 | 78% | 59% | 32 / 557 ms |

- IBKR is 98-102% of the official volume in every one of the 40 minutes:
  still the only complete stock tape.
- **Schwab's 1-minute bar volume equals Tradier's recorded tape almost to
  the share, minute by minute** (32,916,946 vs 32,916,891). Both are
  last-sale-eligible trades only: no odd lots. So Schwab's bars undercount
  NVDA volume by ~16%, and Tradier's own bars (which do count odd lots) are
  the better reference. Same in premarket (08:53-08:55: 11,954 shares each).
- tastytrade: every print tagged "Q" (Nasdaq + off-exchange through Nasdaq's
  TRF). Of IBKR's shares it misses FINRA 8%, Nasdaq 6%, but Arca 63%, EDGX
  62%, BATS 45%, IEX 56%, MEMX 57%, NYSE 50%. Same picture as 12-07.
- Tradier misses 15-27% on every venue (the odd lots), not any one venue.
- IBKR by venue: FINRA 53.8%, Nasdaq 17.5%, Arca 10.3%, EDGX 6.7%, BATS 4.3%,
  IEX 3.9%, the rest under 1% each.
- Trade matching against IBKR (cent price + size, +-2 s): 95.8% of
  tastytrade's and 92.9% of Tradier's shares find a partner. IBKR's total is
  already 100% of the official volume, so the rest is matching noise
  (rounding, prints split differently), not trades IBKR lacks.

### Options (NVDA 2026-12-16, nearest expiration; checked 10:16)

| | Contracts | Trades | Contracts traded |
|---|---|---|---|
| Tradier chain day volume | 337,788 | | 129 |
| Schwab chain day volume | 337,973 | | 129 |
| tastytrade tape | 329,226 | 62,192 | 127 |
| Tradier tape | 329,178 | 62,177 | 127 |

- tastytrade and Tradier tapes are the same feed again (within 48 contracts).
  Both 97.5% of the chain: the last minute had not been written to the tape
  files yet when checked.
- Schwab's and Tradier's chains agree (112 of 129 contracts equal at the
  moment read, totals within 0.05%).
- IBKR options not recorded today (its recorder runs shares only, to keep
  its market-data lines for the stock tape).

### Verdict (unchanged)

Stock shares / order flow: IBKR. Options: tastytrade or Tradier (identical).
Schwab: fine for chains and quotes, but its bar volume leaves out odd lots.

### Schwab streamer: no trade-by-trade data (12:34-12:40 ET, live login, status NP)

- `TIMESALE_EQUITY`, `TIMESALE_OPTIONS`, `TIMESALE_FUTURES` (NVDA, NVDA
  12-16 121C, /ESZ26) each answered code 11 "Service not available or
  temporary down." during regular hours. Subscribing to several services in
  one request with an unknown one (`TIMESALE_FOREX`) closes the socket.
  Schwab's official Streamer Guide needs a developer login; community
  clients (schwab-py, a 2026-03 tick collector) report the same code 11.
- `LEVELONE_EQUITIES` NVDA: 59 updates in 60 s (one a second) while IBKR
  recorded 4,049 trades / 430,181 shares. Each update carries only the last
  trade (price, size, time): the last sizes add up to 17,698 shares (4%).
  Its total-volume field rose 417,480 (97% of IBKR's), so per-second volume
  can be read, but not individual trades, sizes or sides.
- `LEVELONE_OPTIONS` NVDA 12-16 121C: 59 updates in 60 s; volume +107
  (tastytrade: 40 trades, 112 contracts).
- `CHART_EQUITY`: 1-minute bars as each minute closes.

So Schwab can't stand in for IBKR, tastytrade or Tradier as a trade source.
Probe script: `schwab_trades_probe.py` (session scratchpad; ~/ on Mint).
