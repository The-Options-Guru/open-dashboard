# Using the order-flow charts: a practical guide

The Help tab says what each card shows. This guide covers how to use the cards together so you aren't reading everything at once. The main idea: **each chart answers one question, and you only go to the next one when the current one points you there.**

## The four cards, one question each

| Card | Question it answers | How often to look |
|---|---|---|
| **Order flow** (price, delta, cumulative delta, bias strip, marks) | Who is in control, and is it changing? | All the time. This is your main screen. |
| **Large prints** | Did someone big just act, and did it work? | When a dot shows up on the price line |
| **Footprint** | What exactly happened at this price? | Only at a level you care about, or after a mark or a large print |
| **Options cards** (Aggressor flow, Large orders) | Are option traders leaning the same way? | A few times a session, as a cross-check |

Most of the time you should be looking only at the Order flow card. The other cards are for closer looks when it sends you there.

## Step 1: Pick the right data source

From the feed checks of 2026-11-17 (08:00 and 09:35 ET):

- **/ES and /NQ:** tastytrade. A future trades on one exchange, so its tape is complete. This is the cleanest data you have, so start with it.
- **SPY, QQQ, NVDA and other stocks:** Tradier. tastytrade sends only Nasdaq trades, so it misses every other exchange.
- **Neither stock feed is complete.** Just after the open, Tradier carried trades from every exchange but only about 40% of the Nasdaq shares tastytrade saw. Its total was roughly 87% of SPY's real volume and only about 50% of QQQ's. So read a stock's delta for direction, not size, and expect fewer large prints than really happened, more so on QQQ.
- **Stocks are rougher in any case.** They include late off-exchange reports and the open and close auctions. Use them to confirm what you see on /ES, not as your main read.
- **Range bars and Large prints work only on the computer that did the recording.** Another copy of the app (or a phone) shows the other charts but not these.

## Step 2: Settings to choose once and leave alone

- **Extended hours off** (the box at the top of the app) for stocks. For /ES, off too, unless you trade overnight. Cumulative delta starts at zero from the first bar shown, so the overnight session changes how the day looks.
- **Bias shift:** leave it on auto (about 10,000 contracts on /ES). If the bias strip flips many times a day, raise it. If it never flips, lower it.
- **Large prints size:** Auto, which gives about 200 orders a day (100 lots on /ES). Raise it to 200 on /ES if the list is too busy.
- **Footprint:** range bars at the auto size for live trading, and **Whole day at 1 hour** for the review after the close. On /ES, use a larger range (for example 6.00) on fast days.

## Step 3: A routine for the session

**Before the open (5 minutes)**

1. Mark the levels you already care about: GEX walls and flip, yesterday's high and low, the overnight high and low, anchored VWAP. Order flow is most useful **at a level you chose in advance.** In the middle of nowhere it's mostly noise.
2. Look at overnight /ES in the footprint's Whole day view. Find where the busiest prices were, and whether the overnight session ended buyer-led or seller-led.

**First 30 minutes**

3. Look only at the bias strip and cumulative delta. Is delta rising with price (buyers are lifting it) or against it (price is going up, but not on aggressive buying)?
4. Ignore marks in the first few bars. The open is chaotic and the stock auctions are labelled AUCTION for that reason.

**During the session: wait for price to reach one of your levels, then check three things**

5. **Order flow:** Is there a mark (A, S or D) at this high or low? Has cumulative delta stopped following price?
6. **Large prints:** Are there dots at the level? Look at the outcome column:
   - **moved** in the trend's direction means the move is being supported.
   - **TRAPPED** against the move means big buyers or sellers are now losing. Watch that side.
7. **Footprint** (click the mark or the large-print row): look for one of two things:
   - **Absorption:** heavy buying in the top cells, but the bar closed lower. Someone is selling into it.
   - **Exhaustion:** almost nothing traded at the high (or low). Buyers (or sellers) stopped showing up.

**When to act:** only when two or three of these agree at a level you chose before the open. For example: price reaches yesterday's high, an **A** mark appears, a large buy shows **TRAPPED**, and the footprint shows buying at the top of a bar that closed red. If only one of them shows up, it's background, not a reason to trade.

**Cross-check with options (a few times a session)**

8. Look at Aggressor flow for SPX/SPY 0DTE. If /ES buying is backed by calls being bought near the money, the move is better supported. If calls are being sold while /ES rises, be more careful.

**After the close (10–15 minutes, the most useful part)**

9. Open the footprint in Whole day / 1 hour view and look through every mark and every trapped print from the day. Note which ones worked. The charts read the same afterwards as they did live, so old sessions are free practice, and your own notes are worth more than the statistics we have so far.

## Reading the patterns

| What you see | Usually means | Check before believing it |
|---|---|---|
| Price up, cumulative delta up | Buyers are driving it, and the trend is healthy | Nothing; go with it |
| Price up, cumulative delta flat or falling | Rising without aggressive buying, so the move is weak | A mark or trapped buyers at a level |
| Pullback with flat delta and low volume | Just a pause | Bias strip still the same colour |
| Pullback with delta, volume and bias all turning | A real change | It's at a level you expected |
| Big buy shows **TRAPPED** | Buyers are losing, and price often keeps going against them | Not by itself: only 22–37% follow-through so far |
| **D** at a new high | Nobody wanted to buy up there | Footprint shows thin cells at the top |

## Caveats

- **The statistics are thin.** The trapped and moved numbers come from five sessions in total. Treat them as a hint until you have a few weeks of your own after-close reviews.
- **No order book.** None of the connections provide resting orders, so you see orders that hit the market, not limit orders waiting to be hit.
- **Gaps:** a dashed amber line means the recorder wasn't running. Don't read delta across it.
- **On trend days, marks are often wrong several times in a row.** If the bias strip hasn't flipped, don't fight it.
