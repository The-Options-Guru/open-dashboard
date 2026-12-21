# Getting started

Click a topic above to jump to it. The **?** buttons on the other tabs open the part of this page that explains what you're looking at.

## Connect your data

The app shows data from your own accounts with data providers. It has nothing to show until you add one.

- Open the **Connections** tab, pick your provider under **Add**, and click **Add connection**.
- Paste in the key or log in the way it asks, then click **Save**.
- Once a connection is working, the other tabs fill in.
- If two connections offer the same data, choose which one to use under **Who provides what** on the Connections tab. Each choice says which tabs it feeds.

## Extended hours

The **Extended hours** box at the top, beside Refresh, sets which hours every tab shows, for every symbol, futures included.

- **Off** (the default): regular hours only, 9:30 am to 4 pm ET.
- **On:** everything recorded: pre-market, after hours, the overnight session and a future's whole session from 6 pm ET.

It applies to today and to past days alike: the Flow tab's charts, totals, large orders, Option volume, By expiration and Order flow; the Exposure tab's session trend and price chart; and the Chart tab. It only changes what's shown: the recorder keeps recording at its own hours. The choice is kept on this computer.

## Which tabs need what

- **Exposure, Chain:** a connection that provides option chains (Tradier, tastytrade, Schwab, IBKR, TOS RTD (Windows only), or Cboe or Yahoo Finance for free delayed data; neither has futures).
  - **tastytrade needs a funded account for this.** tastytrade's API gives prices only to funded accounts; an unfunded one gets "tastytrade refuses quotes to this account (403)". Add Cboe (delayed) on the Connections tab and pick it for option chains and quotes. The Recorder still uses tastytrade's list of contracts, without open interest.
- **Flow, Recorder:** a connection that streams live trades (Tradier, tastytrade or IBKR). The Connections tab has three recorder choices, so each kind of trade can come from the connection best at it:
  - **Recorder (options):** your stocks' option trades (options flow, large orders). tastytrade and Tradier are good at these.
  - **Recorder (stock trades):** the stocks' own trades (footprint, delta, range bars, large prints). IBKR sends the most complete stock tape, but only for a handful of stocks at once. Unless you pick one, the same connection as Recorder (options) records both.
  - **Recorder (futures):** futures (/ES) and their options: tastytrade, or IBKR (IBKR records the futures' options only while no other recorder records options from it).
- **Chart:** a connection that provides price bars (Tradier, tastytrade, Schwab, IBKR or Yahoo Finance).
- **AI:** an AI connection (OpenRouter, Google AI Studio, Anthropic, OpenAI or Ollama).
- **News:** a free Finnhub key (headlines and earnings) or a free Massive key (headlines only). For the economic calendar, a free FRED key too.
- **Insiders:** the SEC EDGAR connection, which only needs your email address.
- **Odds:** the Polymarket connection, which needs no account or key.
- **Map:** a connection that can price hundreds of stocks at once (tastytrade, Schwab, Tradier, or Yahoo Finance for free delayed prices). Cboe, IBKR and TOS RTD can't.
- **Chat:** nothing to connect. It's for members of our Discord server, who sign in with Discord (below).

# Members' chat and Discord

Everything in Open Dashboard is free: every tab, the recorder, phone access and recording on another computer. Nothing needs a sign-in, except one thing: the **Chat** tab, which is our Discord server's members' channel inside the app.

Join our Discord at **discord.gg/r7a6vawX8c** (also on the About tab), then sign in with Discord as below to open the Chat tab. Names in the chat show in their Discord role colour, as in Discord, so Patreon supporters stand out. To support the project: **patreon.com/cw/Options_Guru**.

## Signing in

- On the **Chat** tab, click **Sign in with Discord**.
- Your browser opens Discord. Approve the sign-in there, and the chat opens.
- You only need to do this once per computer. If you use the app on two computers, sign in on each.
- The About tab shows whether this computer is signed in, and has a **Sign out** button.

Discord only tells the app who you are and whether you're in the server. Nothing else is shared.

Every message you send checks with Discord first: if you've left the server, or a moderator has timed you out, it isn't posted.

## Staying signed in

- About once a week the app quietly rechecks your membership with Discord. You don't need to do anything, and a new version doesn't need a new sign-in.
- From January 1, 2027, the chat needs an active membership. If it ends, the Chat tab closes on your computers within about two weeks. Everything else keeps working.
- The app needs to be online now and then for the recheck. After about two weeks without one, the Chat tab closes until the app can check again.

## If it asks you to sign in again

- **"Made for another computer":** the sign-in was copied from a different computer. Sign in again on this one.
- **"Signed in before this version came out":** the app rechecks your membership by itself within a few seconds of starting. If the chat stays closed, sign in again.
- **"Hasn't been able to recheck":** the app couldn't reach the sign-in service for about two weeks. Connect to the internet and give it a minute, or sign in again.
- **"No longer has a member role":** your membership has ended, or the Discord role was removed. Once it's back, sign in again.
- **Nothing happens after signing in:** finish the sign-in in the browser window that opened, then come back to the app. If no browser opened, make sure your computer has a default browser set.

# Updating the app

The app looks for a newer version shortly after it starts and every few hours. When there is one, a dot appears on the About tab, and the About tab says what's new. Nothing installs by itself.

- **On Windows:** on the About tab, choose **Download update**, then **Restart and update**. The app closes, installs the new version and reopens, in about a minute. Your settings, connections, keys and recorded data stay.
- **On a Mac or Linux:** the About tab gives you the download. Close the app and install it the way you first did.
- **The recorder stops while the app is closed.** If you're recording, update after the market closes.
- **If the update didn't install:** Windows sometimes blocks an installer it hasn't seen before. The About tab says so the next time the app opens and gives you the download to run yourself.
- **To stop the app from looking by itself:** on the About tab, untick **Look for new versions by itself**; **Check now** still works. New versions come from this project's releases on GitHub.

# Watching from your phone

Phones you pair can watch the dashboard in their own browser, with no app to install. A phone can look at any tab and change the symbol, but it can't change anything on the computer: settings, connections and keys, Ask AI and chat messages stay there. The computer has to be on and awake, with Open Dashboard open.

## Pairing a phone

- On the **About** tab, under **Watch from your phone**, choose **Turn on phone access**. The first time, Windows asks whether to let Open Dashboard use the network: choose **Allow**.
- Pick the address the phone will use, choose **Pair a phone**, and scan the code with the phone's camera. The code works once, for five minutes.
- The phone opens the dashboard and stays paired. To add it to the home screen, use the browser's **Share** or menu button, then **Add to Home Screen**.
- To stop a phone watching, choose **Remove** next to it. **Turn off phone access** stops every phone at once.
- A phone is paired to one address. If it uses two (home network and Tailscale), pair it on each. Pairing on the Tailscale address covers both home and away.

## Setting up Tailscale

Only for watching away from home. On the same Wi-Fi as the computer, a phone needs no Tailscale and no account: pair it on the **home network** address and you're done.

Away from home the phone needs a private way back to the computer, and Tailscale gives it one: a free private network between your own devices. Nothing goes through our servers, and nothing on your router is opened to the internet. It takes about ten minutes, once.

- **1. Make an account.** Go to tailscale.com and choose **Get started**. The free Personal plan is enough. Sign in with Google, Microsoft, Apple or GitHub; that sign-in is your Tailscale account.
- **2. Install it on the computer.** Download it from tailscale.com/download (Windows or Mac), install it, and sign in with the same account. On Windows its icon sits by the clock, in the hidden icons; on a Mac, in the menu bar.
- **3. Install it on the phone.** Get **Tailscale** from the App Store or Google Play, open it, and sign in with the same account. When the phone asks to add a VPN configuration, allow it. Then switch Tailscale on.
- **4. Pair on the Tailscale address.** On the computer, open the **About** tab: the address list now has one marked **Tailscale** (it starts with 100.). Choose it, then **Pair a phone** and scan the code.
- **5. Try it away from home.** Turn the phone's Wi-Fi off, keep Tailscale on, and open the dashboard from the home screen icon or the browser. It should load as it does at home.

## Keeping it working

- **The computer must stay awake.** A sleeping computer can't answer. In Windows **Settings > System > Power**, set the screen to turn off whenever you like, but **sleep** to **Never** while you want to watch from your phone.
- **Tailscale on the phone stays on.** If the dashboard stops loading away from home, open the Tailscale app and check it says **Connected**.
- **Tailscale asks you to sign in again every 180 days** on each device. To stop that for the computer, open the admin console at login.tailscale.com, find the computer under **Machines**, choose the **...** menu, then **Disable key expiry**.

## If it doesn't connect

- **At home, nothing loads:** Windows may be treating your home Wi-Fi as a public network, which the firewall closes. In Windows **Settings > Network & internet > Wi-Fi**, open your network's properties and set **Network profile type** to **Private network**. Only do this for your own home network.
- **It said "This phone isn't paired":** pair it again. This also happens when it opens an address it wasn't paired on.
- **The page is blank or times out away from home:** check that Tailscale is connected on both the phone and the computer, and that the address you're opening is the Tailscale one (100.something).
- **Other security software:** some antivirus firewalls (Bitdefender, Norton and others) block it on their own. Allow Open Dashboard there too.

## Tailscale on your router instead

Some routers run Tailscale themselves (GL.iNet, for example). Then the computer needs no Tailscale: the router shares your home network over Tailscale.

- Turn on the router's option for sharing its home network. On GL.iNet routers (firmware 4.9 or later) it's **Applications > Tailscale > Advertise LAN Subnets**; older firmware calls it **Allow Remote Access LAN**.
- In the admin console at login.tailscale.com, the router shows that it has subnets. Choose its **...** menu, **Edit route settings**, and turn the subnet on.
- Install Tailscale on the phone only. On Android, also turn on **Use Tailscale subnets** in the Tailscale app's settings.
- Pair on the computer's **home network** address. It then works at home and away.

# Recording on another computer

One computer can do the recording while you watch on another. Use a computer that stays on (an old laptop, a small Linux box) for the recording, and look at what it recorded on your everyday computer, which can be off overnight and on weekends. Both run Open Dashboard.

While it's on, these come from the computer that records: the **Flow** tab, **GEX history**, the AI's recorded data (Flow, Flow by expiration, Order flow, Order book, Open interest change) and the **Chain** tab's open interest change. The **Recorder** tab runs that computer's recorder: changing the symbols, hours or the GEX background list there changes them on that computer. Live data (quotes, chains, the Exposure tab) still comes from this computer's own connections, and this computer's own recorder is paused, so the two don't both stream from the same accounts.

This is for your own computers only. The data services' terms don't let you pass market data on to someone else.

## Pairing the two computers

- **On the computer that records:** set up its connections and the Recorder tab as usual. On the **About** tab, under **Watch from your phone**, choose **Turn on phone access**, pick its address, choose **Pair a phone**, then **Copy address**.
- **On the computer you watch on:** on the **About** tab, under **Recordings from another computer**, paste that address and choose **Pair**. The address works once, for five minutes.
- The computer that records lists this one as **Computer: (its name)** with the paired phones. **Remove** there stops it reading anything.
- **Use this computer's recordings** switches back, without forgetting the pairing; **Forget** ends it.

## Keeping it working

- **The computer that records must stay awake**, with Open Dashboard open (see Keeping it working under Watching from your phone). Leave its sleep setting at **Never**.
- **At home** pair on its home network address. **Away from home** (a laptop at work, say) pair on its Tailscale address instead: it's encrypted, and works at home too. Set up Tailscale as for a phone, on both computers.
- **On the home network the connection isn't encrypted.** Anyone on the same Wi-Fi could read the recordings that pass, though not change anything but the recorder. Prefer Tailscale on a network you share. Never open the port on your router to the internet.

# Choosing an AI model

The AI tab and the Chart's **Write with AI** both use the AI connection you add on the Connections tab. Pick your model on the AI tab; the Chart uses the same one.

If your model doesn't answer (it's busy, retired, or no longer on your connection), the app tries your connection's other models and tells you which ones it skipped.

## Cloud or on your computer

- **Cloud models** (OpenRouter, Google AI Studio, Anthropic, OpenAI, or Ollama's cloud models) run on the provider's computers. Many are hundreds of billions of parameters (B), some over a trillion, far too big for any home computer. That size is why they're better at complex indicators and at converting TradingView scripts. Free ones work but are shared by everyone, so at busy times they're slow or refuse ("rate-limited"). A low-cost paid model is faster and makes fewer mistakes.
- **Google AI Studio** gives Google's Gemini models with a key from aistudio.google.com. A free key works but is limited per minute and per day, and Google may use what you send to improve its products. With billing turned on in AI Studio you pay Google by the token, and it doesn't. The model list doesn't show prices; Google's pricing page has them.
- **Anthropic** gives the Claude models, and **OpenAI** the GPT models behind ChatGPT, each with a key from its own site (console.anthropic.com, platform.openai.com). Neither has a free tier: you pay by the token, and a ChatGPT or Claude subscription doesn't cover it. Neither trains on what you send through its API. The model lists don't show prices; each company's pricing page has them.
- **Models on your computer** (Ollama) are free and private: nothing leaves your computer. They're slow, often minutes per answer, and fine for simple indicators but usually not for complex ones.

## How big a model your computer can run

A model has to fit in your computer's memory. It runs much faster with a graphics chip (any Apple Silicon Mac, or a PC with a recent graphics card). As a guide:

- **8 GB of memory:** models of about 4B or smaller, or use a cloud model
- **16 GB:** up to about 12B (a 7 to 9 GB download)
- **32 GB or more:** up to about 27B

The number before the B is the model's size; Ollama shows it on each model's page. A model that's too big won't load, or is too slow to use. Anything bigger than about 30B is cloud-only in practice.

# Exposure

Gamma, delta, vanna and charm exposure for the selected symbol (this tab was called GEX until 0.8.80). The by-strike chart shows the one picked under **Greek**; the quad shows all four at once.

**Two sub-tabs:** **Overview** has the price chart, the session trend and net GEX by strike; **Detail** has implied volatility by strike, the GEX heatmap and the four exposures together. The controls (expiration, Greek, strikes) are on both. The tab remembers the one you were on.

The percentage beside **Spot** is the change on the day: spot against the last session's close from your quote provider (hover it for the points).

## DEX, vanna and charm

The **Greek** picker switches the by-strike chart and the heatmap between GEX and three more exposures. The banner shows all four. Each is in dollars of the underlying's delta: delta × open interest × the contract's multiplier × spot.

- **DEX:** the delta of the open interest, each option with its own sign, so calls add and puts subtract. Positive means the open calls carry more delta than the open puts.
- **Vanna:** how much that delta changes for one point of IV (say 15% to 16%). Signed like GEX: call side minus put side.
- **Charm:** how much it changes in a day as time passes, with price and IV unchanged. Also call side minus put side. It's largest near expiration.

GEX, vanna and charm assume dealers are long the calls and short the puts. Nobody outside knows who really holds what, so read them as a common convention, not a measure of dealers' books. The app works out every greek itself, from the IV of each option's bid/ask mid, so they're the same whichever provider you use; most providers send no vanna or charm.

## Expected moves

The banner's **ATM straddle** and **ATM IV** are for the expiration picked in the bar (the nearest one with All expirations): the call and put at the strike nearest spot, priced at their mid, and the average of their two IVs, worked out from those prices.

**Expected daily move** uses the nearest expiration still trading: today's 0DTE, or the next one after the close. **Expected weekly move** uses this week's Friday expiration (Thursday's when Friday is a holiday), and next Friday's once it has expired. Each shows two numbers:

- **IV:** spot × ATM IV × √(time to expiry). One standard deviation: price ends inside this range about 68% of the time, if the model is right.
- **Straddle:** the ATM straddle's price, so the move a straddle buyer needs to break even. It's usually a little smaller than the IV move.

The price chart draws spot ± each IV move as dashed lines (1D EM, 1W EM). They're centred on the current spot, so they move with it, and they narrow through the day as time runs out. Hover a tile for the price range.

It also draws the same moves **fixed in place**, as solid lines: the daily one at the 09:30 ET open (1D EM open), the price then ± the move priced in then, held until the next open; the weekly one at the week's last close (1W EM close), usually Friday's (Thursday's when Friday is a holiday, 13:00 on half days): the close ± the move priced in for the week ahead, held from that close until the week's expiration. Futures use the stock market's open and close too, so /ES and SPX line up. They're taken in the first 30 minutes after the open and the last 15 before the close, from the GEX tab or the background readings, so a copy that wasn't running then shows no fixed lines; when the app missed the Friday close, the weekly line is taken at the week's first open instead and labelled 1W EM open.

# Chart

Price bars for the regular trading session. It refreshes every minute while you're on the tab. Your timeframe and indicators are shared with the price chart on the Exposure tab.

- If your provider doesn't offer a timeframe, the app builds it from smaller bars (for example 3-minute bars from 1-minute ones).
- How much history you get depends on your provider.

## Anchored VWAP

Anchored VWAP is the volume-weighted average price from a bar you choose onward. Add it under Indicators, then press **Set anchor** (beside Indicators) and click a bar. Esc cancels.

- **Each symbol keeps its own anchor.** Your SPY anchor stays on SPY when you switch to NVDA and back.
- **It works on any timeframe.** An anchor set on the 5-minute chart lands in the bar that contains it on the hourly chart.
- **Other anchors:** instead of a clicked bar, it can start at each session, week, month, quarter or year, at the highest high or lowest low of the last N bars, or N bars ago.
- **Bands** at 1 and 2 standard deviations can be turned on in its settings.
- **Cash indices have no volume.** SPX and NDX show nothing. Use SPY or QQQ, or /ES or /NQ.
- **An anchor older than the loaded bars** isn't drawn. Pick a longer timeframe to reach it.

Futures sessions start at 6 pm ET, so the session VWAP on /ES or /NQ starts over then, not at midnight. To start it at the 9:30 ET open instead, set the VWAP's **Starts at** to **9:30 ET**: it then covers regular hours only (9:30 am to 4 pm ET) and is blank outside them.

## Drawing on the chart

The buttons under Indicators draw on the price chart. Esc cancels a drawing you've started.

- **Trend line:** click where it starts, then where it ends. The line follows your mouse until the second click.
- **Level:** click once at the price you want. A line goes across the whole chart, with its price on the right-hand scale.
- **Fibonacci:** click where the move starts, then where it ends. The levels (0%, 23.6%, 38.2%, 50%, 61.8%, 78.6% and 100%) run from there to the right edge. 0% is at the second click and 100% at the first, as in TradingView and thinkorswim.
- **Click a drawing to select it.** You can then change its colour, remove it (or press Delete), or, for a trend line, **Extend** it to the edge of the chart. Esc deselects it.
- **Drag to move.** Drag a selected drawing's end point to move just that point, or drag its line to move the whole drawing. A level drags up and down. Dragging anywhere else scrolls the chart, even across a drawing that isn't selected, so a drawing only moves after you click it. A new drawing isn't selected once it's placed.
- **Clear drawings** removes every drawing on the symbol. Click it twice.
- **Each symbol keeps its own drawings,** on every timeframe, and the Chart tab and the GEX tab's price chart show the same ones.
- **Points snap to the bar you click.** To put a point to the right of the last bar, draw it and then drag the point there.
- **A trend line that starts before the loaded bars** is placed by counting back in bars, so on intraday charts it can sit a little off. Pick a longer timeframe to see it exactly.

## Writing an indicator

You can write your own indicators in the editor, using the same function names as TradingView's Pine Script (ta.sma, ta.ema, ta.rsi, ta.atr, ta.crossover and so on).

- **Indicators are safe to run.** They can't reach the internet, your keys or your files.
- **Plots** can be lines, histograms, dots, markers or shaded bars. Avoid pure white or black: they disappear on one of the chart themes.
- **Check the numbers.** An indicator can draw nicely and still be wrong. Compare a few bars against TradingView or thinkorswim before you rely on it.

## Writing one with AI

Describe the indicator you want, and your AI model writes it and previews it on the chart. Nothing is saved until you click **Save**.

- Only your request (and the code, if you're changing an existing indicator) goes to your AI provider. No market data or anything else from the app is sent.
- Read what it wrote before saving.
- If it shows an error, click **Ask the AI to fix the error**.
- For which model to use, see Choosing an AI model.

## Converting a TradingView script

- On TradingView, open the script, click **Source code**, and copy all of it.
- Paste it in and ask for a conversion.
- Protected and invite-only scripts hide their code, so they can't be converted.
- Some Pine features aren't available here (other symbols or timeframes, labels, boxes, tables, alerts, strategy orders). They're left out, and a note at the top of the result says what was dropped.
- Someone else's script still belongs to them. Its license, at the top of the code, says what you may do with it.

## Sharing

**Copy to share** copies an indicator so another member can paste it in. Read a shared indicator before saving it. It can't reach your keys or files, but make sure it does what it says.

# Flow

Shows where option traders are buying and selling.

**Three sub-tabs:** **Options flow** (Large orders, Aggressor flow, Tape by expiration), **Order flow** (the symbol's own trades: Order flow, Large prints, Footprint and the Order book) and **Option volume** (Volume flow and the other volume charts). The tab remembers the one you were on, and Back and Forward step through them. Order flow, the order book and option volume only refresh while their sub-tab is on screen.

**Two kinds of data feed this tab:**

- **Time & sales** (every individual trade, with the bid and ask at that moment): Large orders, Aggressor flow, Tape by expiration, Order flow, Large prints and Footprint. This comes from the Recorder, so these cover only the symbols you record, only while the app was running, and only on a connection that streams trades (Tradier, tastytrade or IBKR).
- **Volume** (each contract's running total for the day): Volume flow. This comes from the option chain, so it works for any symbol on any connection that provides chains. It can show how much traded, but not whether it was bought or sold.

**Green is bullish** (calls bought, puts sold). **Red is bearish** (calls sold, puts bought).

**"Bought" doesn't mean a new position.** It means the buyer paid up to get filled. Someone buying could be closing a short, so treat the colours as a lean, not proof.

## Large orders

**Needs: time & sales (Recorder).**

The biggest trades of the day, one row per order.

- **MID:** traded at the middle of the bid and ask, so the direction is unknown.
- **>OI:** bigger than the contract's open interest, so it's most likely a new position.
- **PACKAGE:** a spread (several legs traded together). Click it to see the legs.
- **SWEEP:** filled across several exchanges at once, often a sign of urgency.
- Click any other row to find it on the aggressor-flow chart.
- Spread legs sometimes land on the wrong side.

## Aggressor flow

**Needs: time & sales (Recorder).**

Whether traders were buying or selling each strike through the day, on the nearest expiration (0DTE when there is one).

- A trade at or near the ask counts as bought, at or near the bid as sold. Trades exactly at the middle are left out.
- **Prints:** by default spreads are left out, because one spread shows up as a buy at one strike and a sell at another. You can include them or show only them. Small spreads (under 10 contracts) can't be spotted, so they stay in.
- **Measure:** Contracts counts contracts; Premium counts the dollars paid.
- **"Calls net − puts net"** is a rough read on direction, nothing more.
- **Blank columns** mean nothing was being recorded then, not that it was quiet.
- **An amber mark** over a column means part of it wasn't recorded (a dropped connection or a restart), so the numbers are low.
- **Rows:** every strike the price passed through, the strikes just beyond, then the busiest of the rest (up to 60). **A dashed amber line** between two rows means strikes that traded are left out there.
- Hover any cell for exact figures. The line is the stock's price.

## Tape by expiration

**Needs: time & sales (Recorder).**

The same buying and selling, for every expiration side by side. Each column is an expiration, each cell a strike: green where traders bought, red where they sold. The bars underneath are each expiration's total.

- **Scale:** 0DTE usually trades far more than the rest and washes them out. Choose **Each expiration** to colour every column on its own, so quieter expirations show their pattern.
- **Contracts or Premium:** a far-dated contract costs much more than a 0DTE one. Use Premium to compare near and far expirations fairly.
- **Missing expirations:** only expirations the Recorder records show here. To see them all, tick **All expirations** for the symbol on the Recorder tab.
- Click a cell to open that expiration in the aggressor-flow chart.
- An amber mark means part of that time wasn't recorded.

## Order flow

**Needs: time & sales (Recorder) of the symbol itself.** A future's own trades (/ES, /NQ) come through tastytrade; a stock's shares (SPY, QQQ) through Tradier. An index (SPX) doesn't trade, so it has none: pick its future or its ETF.

The charts above are about options. This one is about the future or the stock itself. The idea behind it: price only moves when buyers use up the offers above it or sellers use up the bids below it, so who is paying up, and whether price follows, says more than price alone.

Three panels share one time axis:

- **Price:** the line is each bar's close, the thin bars its range.
- **Delta per bar:** contracts (or shares) bought at the ask minus sold at the bid. Trades at the middle count as volume but not as bought or sold.
- **Cumulative delta:** the running total of delta from the first bar shown. It reads the same afterwards as it did live, so old sessions are good practice.

**The bias strip** along the top is green while buyers hold the bias and red while sellers do. It changes sides when cumulative delta comes back from its extreme by the **Bias shift**. Left empty, the shift is about half a percent of the day before's volume, close to 10,000 contracts on /ES. Type a number to set your own for that symbol.

**Reading a pullback:** price pulling back while cumulative delta stays flat and volume is low is usually just a pause. A real turn shows delta, volume and a bias change together, at a price you already expected to matter.

**Marks** appear only at a recent high or low (of the last 20 bars), where a turn would start:

- **A, absorbed:** heavy buying into the high that price didn't follow (or heavy selling into the low). Someone took the other side.
- **S, stepped in:** the other side arriving in force at that high or low, with price going their way.
- **D, dried up:** a new high or low on well under half the usual volume. Nobody wanted to trade there.

A mark under a bar leans up, a mark over a bar leans down. They are things to look at, not signals to trade: on a strong trend day several will be wrong in a row. The list under the chart names each one; click it, or any bar, to open that time in the footprint.

- **Hours:** the **Extended hours** box at the top. Off, regular hours, 09:30 to 16:00 ET; on, everything recorded. Cumulative delta starts from zero at the first bar shown, so switching it moves the zero.
- **A dashed amber line** means the time before it wasn't recorded.
- **Futures are complete, stocks aren't.** A future trades on one exchange, and tastytrade sends every trade. A stock trades on many, and no connection sends them all: tastytrade sends only Nasdaq's, and Tradier sends every exchange but misses many trades. Checked just after the open, Tradier carried about 87% of SPY's volume and about half of QQQ's. So a stock's volume, delta and large prints run low (and more so on some stocks than others). Read a stock for direction, not size, and lean on /ES or /NQ.
- **Stocks are rougher than futures in other ways too.** A stock's tape includes trades done off the exchanges, reported late, and the opening and closing auctions as single huge prints. Those can land on the wrong side.
- **Dots** on the price are large prints (below): green bought, red sold, bigger for bigger orders. A dot with a ring trapped its side.
- This chart's bars are time bars. The footprint can use range bars. Neither shows resting orders (the order book): no connection provides them.

## Large prints

**Needs: the same as Order flow, recorded on this computer.** Large prints read every single trade from the Recorder's own files. A copy of the app that didn't do the recording (on another computer, or a phone) shows the charts above but not these.

The biggest orders of the day in the symbol itself, newest first.

- **One order** is every trade on one side in the same millisecond. The exchange splits a big order into many small fills as it eats through the resting orders, and they all carry the same time, so they are put back together here. On /ES a 100-lot order usually arrives as a dozen or more prints.
- **Size:** Auto shows about the day's 200 largest orders (100 lots on /ES). Pick a smaller or larger minimum; the choice is kept for that symbol.
- **BOUGHT / SOLD:** which side paid up. **MID:** traded between the bid and the ask, side unknown. **AUCTION:** a stock's opening or closing auction, a single price for everyone, with no buyer or seller paying up.
- **BLOCK BOUGHT / BLOCK SOLD:** a stock trade of 10,000+ shares in one print. Usually negotiated with a broker's block desk and done whole, off the exchanges, at a price agreed at that moment, often a few cents through the quote as the price of moving that much at once. It counts as buying or selling like any other trade.

**Trades that aren't buying or selling at that moment.** Every stock trade is reported with sale conditions that say what kind of trade it is. IBKR, tastytrade and Tradier send them. IBKR sees the most of these trades; tastytrade misses many (most come through a venue its stock feed doesn't carry). These have no side and are left out of the footprint and delta, however near the quote they printed:

- **PACKAGE:** the trade report says this stock trade was done together with a trade in something else, as one deal, neither without the other. The stock price is whatever makes the deal work, so it can print well outside the quote. The report doesn't say what the other part was: options, another stock (a merger arbitrage, a pair), an ETF against the stocks it holds, a future, a swap or a convertible bond.
- **HEDGE:** a package whose other part was found: an options trade in the same seconds, of the right size to be offset by these shares. A fund buys calls and sells the shares that offset them in one deal with a market maker. The row shows the options trade and how many shares were traded per contract, which is about the option's delta; that's how the two are matched, and checked against the option's delta at the price it traded (SPY on Dec 21, 2026: 86,000 shares with 2,000 September 2027 780 calls, 43 per contract). The options trade is the one to read. A package stays a PACKAGE ("no options trade fits it") when it's another kind of deal, when its options were in strikes or expirations not recorded on this computer, or when it hedged several options at once (a spread), whose shares fit no single one.
- **AVG PRICE:** a broker filled a client's order over minutes or hours and books it to them at the average price. Each fill already printed on its own, so this one is bookkeeping.
- **PRICED OFF:** priced from something else: a closing price, a benchmark, or the market at an earlier time.
- **LATE REPORT:** reported after the fact, or (on a feed without sale conditions) printed far from its own quote, which is how a late report looks. A large print far outside the quote is almost always one of these four, not someone paying up.

**What happened next**, judged one minute after the order:

- **moved:** price went at least two ticks beyond the order, its way.
- **TRAPPED:** price didn't go its way and ended the minute past the order's average price the other way. Those buyers (or sellers) are losing. This is the "big buying that failed to lift price" pattern: price often goes on against them. On the few days checked so far (two of /ES, one each of /NQ, SPY and NVDA), the trapped side's direction followed through within five minutes only 22 to 37% of the time, against 52 to 58% after orders that moved. That is too little to trade on by itself.
- **held:** neither.
- **watching…:** its minute isn't over yet. **not recorded after:** the recorder stopped during that minute.

Click a row to open that moment in the footprint.

## Footprint

**Needs: the same as Order flow.**

The same trades, price by price. Each column is a bar, each row a price, and each cell reads **sold × bought**: on the left what was sold at the bid, on the right what was bought at the ask.

- **Green** cells had more bought, **red** more sold; the stronger the colour, the bigger the difference.
- **The outlined cell** is the bar's busiest price. **The small mark** on a cell's right edge is where the bar closed.
- **Under the footprint**, a column per bar:
  - **Volume, Delta, Cum Δ:** each bar's numbers, shaded by size so the unusual bar stands out before you read it. Cum Δ is the running total from the first bar loaded.
  - **Vol:** a volume bar per bar, with the average of the last 20 bars as a line. A bar half again above that average is drawn solid.
  - **Δ candles:** delta drawn as a candle. It opens at zero, the wick runs from the lowest to the highest delta reached inside the bar, and the body ends where delta closed. A long wick on the other side of the body means one side pushed hard and the other took it all back: a **delta reversal**. On range bars the high and low are exact, trade by trade; on time bars they're read at each minute's end, so a turn inside one minute is missed (1-minute bars show no wicks).
  - Hover any of them for the bar's volume against its average and delta's high and low.
- **On the right:** the same for all the bars shown together: sold, then bought, then trades at the middle in grey.
- **Rows** are grouped so the chart fits: the step is shown above the chart.
- **Bars:** time bars (1 minute to 1 hour), or **range bars**: a range bar ends when its high and low are a set distance apart (4.00 on /ES means 16 ticks), however long that takes. Quiet markets make few range bars and busy ones many, so each bar holds a similar amount of movement, which is what a footprint reads best on. The auto size aims at about one bar a minute on average; the menu offers sizes around it, and **Custom range…** takes any size you type, in price (it's rounded to whole ticks and kept for that symbol). In a fast market a larger size keeps bars from piling up. Range bars need the Recorder's files on this computer, like Large prints.
- **Days:** draw this session and the ones before it (2, 3, 5 or 10), so 1-hour bars can show a week. Only sessions that were recorded count, and the hint says when fewer were found. A dashed line marks where each session starts (a future's at 18:00 ET), with the date on the first time after it. Cum Δ runs from the first bar drawn. Time bars only: range bars are built trade by trade, one session at a time.
- **Zoom and move with the mouse**, as on the order book: the **wheel** over the chart shows more or fewer bars around the pointer (zoomed out far, the numbers give way to colour; the bar count is kept); the wheel over the **price labels** or the **profile** on the right zooms the prices, down to a tick a row. **Drag** to move: sideways through time, up and down through prices. **Shift + wheel** or a sideways swipe moves through time too, and so do the **arrow keys** with the pointer on the chart. **Double-click** (or **Latest**) goes back to the newest bars, every price.
- **‹ › and Latest** move through the session. Clicking a bar on the order-flow chart jumps here.
- **Whole day** (**All days** with more than one) fits every bar to the card. Columns too narrow for numbers show colour only: green where more was bought, red where more was sold, stronger where more traded, with a line through each bar's busiest price and the same panels underneath. Hover a cell for its numbers; click a column to look closer. Bigger bars fit more: **1 hour** shows a whole /ES session, **5 min** or **15 min** a stock's day. With more bars than fit, it shows the newest and says how many are left out.

Things to look for: a lot bought at the top of a bar that closed lower (buyers absorbed), or a high where almost nothing traded (buyers dried up).

## Order book

**Needs: IBKR with futures depth of book (CME Real-Time Level 2, about $12 a month, or the US Futures Value Bundle PLUS at $5 on top of the $10 US Securities Snapshot and Futures Value Bundle) and IB Gateway on this computer, with the IBKR live recorder running.** Being tested on one computer; the card only appears where an order book is recorded.

Resting orders over time, like Bookmap. Time runs left to right, price top to bottom, and each cell's brightness is how many contracts were waiting at that price then: dark is little, yellow and white are walls.

- **Green line:** the best bid. **Red line:** the best offer.
- **Circles:** trades, at their price and moment, bigger for more contracts; **green** where more was bought (at the offer), **red** where more was sold (at the bid).
- **Brightness is against the window shown:** the legend says what full brightness is. A wall that stays bright while trades pound into it and price doesn't move through is being **absorbed**; one that vanishes just before price gets there was **pulled**.
- **A grey stripe** is time the book wasn't recorded (IB Gateway restarting, the recorder off).
- **Window:** how much time the card shows. Live, it moves with the clock every few seconds; on an earlier day, or when nothing is recording, it shows the last window recorded.
- **Mouse:** scroll the wheel on the heatmap to zoom in or out on time (10 seconds to 6 hours). Drag left or right to look back in time. On a trackpad, swipe two fingers up or down to zoom and left or right to move through time; Shift + wheel and the left/right arrow keys (with the mouse on the heatmap) move through time too. Scroll over the prices on the right to zoom in or out on price. **Double-click** to go back to live.
- **Height:** the card fills your window's height. Drag the grip under the heatmap to make it taller or shorter (it remembers); double-click the grip to fit the window again.
- **Pause:** freezes the view so you can study it; click **Go live** (or press the space bar with the mouse on the heatmap) to follow the clock again.
- **Remember levels:** IBKR sends only the 10 nearest prices each side. With this on, a price that moves out of those 10 keeps showing the size last seen there, **faded**, until it's back in view. Those orders may have been pulled since; the card can't see them. It remembers only from the start of the window shown, and forgets at a grey stripe.
- IBKR sends about 10 price levels each side, so the book reaches only so far from the price.

## Volume flow

**Needs: option chain volume.** Works for any symbol, recorded or not.

How many contracts traded at each strike, every 5 minutes.

- **It shows activity, not direction.** It can't tell buying from selling; use aggressor flow for that.
- **It only fills in while the app is open** during market hours. Blank cells mean no data for that time.

# Chain

The option chain for the selected expiration: calls on the left, puts on the right, strikes in the middle. Shaded cells are in the money. IV comes from your data provider, or is worked out from the bid and ask where the provider doesn't send it. It refreshes every 30 seconds.

**Greeks** are worked out by the app from each contract's IV, the same way on every connection, so they can differ a little from your broker's. **Delta** is always shown; tick **Gamma, theta, vega** for the rest. Theta is per calendar day and vega per point of IV, both in the option's price (multiply by 100 for one stock or index contract).

**Expected move**, the line above the table, says how far the market prices the underlying to move by this expiration:

- **1 SD (16Δ):** the call and put strikes nearest 16 delta, outlined in the table; those strikes and the ones beyond them (calls above, puts below) are tinted. 16 delta is about one standard deviation out, roughly a 68% chance of finishing between them. Each side uses its own IV, so with the usual put skew the put strike sits further away.
- **2 SD (2.5Δ):** the strikes nearest 2.5 delta, outlined dashed: about two standard deviations out, roughly a 95% chance of finishing between them.
- **ATM IV:** spot × at-the-money IV × √(time left), the same one standard deviation up and down. The Exposure tab's daily and weekly lines use this.
- **Straddle:** the at-the-money straddle's price, what buying the move costs.

**OI chg** is each contract's open interest less its figure from the update before. Open interest is updated once a day, usually in the morning, so the change is the contracts opened minus the contracts closed in the last session: green where open interest grew, red where it shrank. No provider sends yesterday's figure, so the app keeps the figures it sees, on your computer. For the symbols with **Keep readings** on (the Exposure tab's switch, or the GEX readings list on the Recorder tab), it keeps the next 10 expirations by itself: when the app starts, then every hour until that day's update is in. So the app only needs to be open some time each day, not overnight, and nothing has to be opened. Other symbols are kept when you look at them on the Chain or Exposure tab. The note under the table says which two days are compared. If the app was closed for a few days, the change covers all of them.

# AI tab

Ask about the selected symbol's GEX levels, open interest, news, earnings, the economic calendar, or what a number means. The AI explains the data. It doesn't tell you what to trade.

## What is sent

- Your questions, the chat so far, and the data you've ticked on the tab go to your AI provider. Nothing else does: not your keys, your settings, or any of your files.
- Click **What is sent** on the tab to see exactly what goes with each question.
- Free models' providers may keep what you send them.
- Chats aren't saved. Reloading starts a new one.

## Asking on a tab

The Exposure, Flow, Chain, Insiders, News and Odds tabs have an **Ask AI** button at the bottom right corner. It opens a small box for a question about what that tab is showing, without leaving the tab.

- Only that tab's data is sent, for the symbol and expiration selected, so a question there is smaller and cheaper than one on the AI tab. Click **What is sent** in the box to see it.
- On the Insiders tab it sends what you're looking at: the selected company's filings, or the whole market's.
- It asks the model you picked on the AI tab, at the detail (Standard or Full) set there.
- The buttons above the question box ask a ready-made question about the tab, such as **Describe exposure** or **Headlines this week**, for the symbol selected.
- **–** shrinks the box to its title bar so it's out of the way; click the bar to bring it back. **×** closes it back to the button. The chat is kept either way.
- Each tab keeps its own short chat. **New** clears it, and so does reloading.
- **Continue in AI tab** moves the chat to the AI tab, where you can tick other tabs' data to go with the next question.
- The button shows only with an AI connection.

# Insiders

Stock trades by company insiders (executives, directors, big shareholders), from their filings with the SEC. Insiders have two business days to file, so this runs a little behind the market.

- **Buys (P) and sells (S)** are trades the insider chose to make, the ones worth watching. Grants, option exercises and shares held back for tax mostly aren't.
- **10b5-1 plan trades** were scheduled ahead of time, so they say less. Tick **Leave out 10b5-1 plan trades** to hide them (from the AI tab too).
- **4/A** is a correction to an earlier filing and may repeat its trades.
- **Whole-market lists** take a few minutes to fill the first time, because the SEC limits how fast filings can be read. After that they're saved on your computer.
- **A flagged price** far from the stock's current price is probably a mistake in the filing. It's left out of the totals.
- Click a column heading to sort; click a symbol to see only its filings.
- The SEC asks everyone reading its filings for an email address. Yours, on the SEC EDGAR connection, goes only to the SEC.

# News

Headlines, earnings dates, estimates and results from your Finnhub connection, or headlines from a Massive connection (no earnings). Click a headline to read the full article on the publisher's site.

- **Busy symbols** may only show the last few days of headlines from Finnhub. Massive reaches back further but has fewer publishers.
- **Index symbols** (SPX, NDX) and index futures show news for the index (with Massive, for the ETF that tracks it, such as SPY). VIX has no news on Massive.
- **Sentiment (Massive only):** Massive rates each story positive, neutral or negative for every ticker it mentions. The ticker chips are coloured by it (green, grey, red), a badge gives the story's tone for the symbol you're looking at, and the heading counts them. Hover for the reason. Massive's own model does the rating, not the app or the publisher, so treat it as a rough guide. The AI tab sees the tones too.
- **A free Massive key** allows 5 calls a minute. Switching symbols quickly can reach that; the tab then says so and tries again after a minute.
- **Earnings dates** can change until the company confirms them.
- **Company names and market caps** fill in over a few minutes the first time. They're updated weekly, so a market cap may be a few days old.
- Click a column heading to sort; click a ticker to see only its news.
- **Economic calendar** (under **Look at**, with a FRED connection): the big US reports (CPI, the jobs report, GDP, PCE, retail sales, jobless claims and more) and the Fed's meetings, from this week's Monday to 7 or 14 days ahead. Times are New York's.
- **What it said:** once a report is out, its numbers and the ones before. Upcoming reports show last time's numbers. FRED gets each report up to an hour after it's out; until then the row says so.
- **No forecasts:** FRED has only what was published, not what economists expected.
- **Fed meetings** come from the Fed's published schedule, built into the app: the decision at 2:00 pm (the press conference at 2:30), the minutes three weeks later.
- **The AI tab** gets the calendar too: **Economic calendar** is ticked there by default (this week and next at Full detail). Without FRED it still gets the Fed's meetings.
- **Get a FRED key** free at fred.stlouisfed.org (My Account, then API Keys) and add it on the Connections tab. This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.

# Map

Every company in the S&P 500 as a bubble, grouped by sector. A bubble's size is the company's market value; its colour is how far the price has moved since the last close, from orange (down) through grey (flat) to teal (up). The name over each group shows the sector's own move, with bigger companies counting for more.

- **Hover** over a bubble for the company's name, price and change. **Click** it to make it the symbol on every tab.
- **Full colour at** sets how big a move gets the strongest colour. On a quiet day pick ±1% to see more contrast; on a wild one pick ±5%.
- **Find** highlights the companies whose ticker or name matches what you type.
- **How fresh it is:** the map asks for every price again about once a minute while the tab is open. Yahoo Finance prices are about 15 minutes delayed; tastytrade, Schwab and Tradier are live.
- **Which connections work:** tastytrade, Schwab, Tradier and Yahoo Finance, because they answer for hundreds of companies in a few calls. Cboe, IBKR and TOS RTD only give one company at a time and cut off long before 500, so with only those, add the free Yahoo Finance connection for the map.
- **The list and the sizes come with the app** and are updated with each release, so a company that just joined or left the index may be missing or still shown until the next update. Sizes are rounded and only set how big a bubble is drawn.
- The app is not sponsored or endorsed by S&P Dow Jones Indices. S&P 500 is its trademark, named here only to say which companies are listed.

# Odds

What traders on Polymarket, a prediction market, are paying on events that move markets: the Fed's next decision, inflation and jobs reports, Treasury yields, oil and more. A price of 77¢ on an outcome reads as a 77% chance. Click an event's title to see it on Polymarket.

- **Pick a group** under **Events**. Each event lists its outcomes with their chance now and how many percentage points it moved in the last day and week.
- **Chart** draws how the likeliest outcomes' chances moved over the last day, 7 days or 30 days.
- **These are market prices, not forecasts.** Quiet events with little traded can jump on a few trades; the money traded in 24 hours is shown under each title.
- **The AI tab** can read the busiest events of every group: tick **Event odds** there.
- The odds are read straight from Polymarket for your own use. Polymarket's terms don't allow professional trading firms or data resellers to use them without its agreement. Trading on Polymarket is closed to US residents; reading the odds is not.

# Chat

The members' chat, inside the app. It is one channel of our Discord server, not a separate chat: what you send here shows up in that channel, and what members type in Discord shows up here.

- **Your name:** messages post under the Discord account this computer is signed in with, using your name and picture in the server. There is nothing to set up.
- **Sending:** type and press **Enter**. **Shift+Enter** starts a new line. A message can be up to 1,500 characters, and an @mention typed in the app doesn't ping anyone.
- **How fresh it is:** a message sent from the app reaches the other apps at once. One typed in Discord shows up within about 5 seconds while people are talking, and within 30 seconds once the channel has been quiet for a few minutes. A message edited or deleted in Discord changes here the same way.
- **Only while you're looking:** the app connects to the chat when the tab is in front and disconnects about a minute and a half after you leave it, so it shows nothing new in the background.
- **What the app shows:** the latest 50 messages, as text. Links and attached files open in your browser. Pictures, embeds, reactions and threads are only in Discord.
- **Rules:** the server's rules and moderators apply, exactly as in Discord. A member who is timed out in the server, or who has left it, can't post from the app.
- **What goes where:** a message travels from the app to our chat service and on to Discord, which keeps it. The service passes messages along and stores none. Nothing else about you, your data or your connections is sent.
- Messages are members' own opinions. They aren't advice and they don't come from the app.

# Recorder

The recorder saves every options trade on the symbols you choose, along with the bid and ask at that moment. The Flow tab is built from these recordings.

**Keep the app running during the hours you want recorded.** It records in the background while the app is open, and a missed day can't be filled in later.

It needs a connection that streams live trades (Tradier, tastytrade or IBKR).

## Recording hours

Set the times, in New York time, on weekdays.

- Most options trade from 9:30 to 4:00 ET. Longer hours mainly add overnight trading, such as SPX options.
- To record overnight, set a stop time earlier than the start. Recording begins the evening before, and that night's recording counts toward the next day.
- Futures always record their full session, whatever the hours.

## Recorded symbols

Each symbol records its 0DTE options, or its nearest expiration on days nothing expires.

- **More symbols means fewer strikes each.** A live stream can only carry so many contracts (2,000 on Tradier). When you go over, every symbol is trimmed to the strikes nearest the price. The log at the bottom of the tab shows how far out each one reaches.
- **All expirations** adds a symbol's later expirations too, nearest the money first, as space allows.
- **Saving restarts the recorder**, which misses a few seconds of trades.
- **Futures** (type /ES, /NQ and so on) need tastytrade. They record from 6:00 PM ET the evening before to 5:00 PM ET. Use ESW for the E-mini's weekly and month-end options, ES for its quarterly ones.

## GEX readings

For each symbol on this list, the app checks GEX every 5 minutes during market hours, even when you're not on the Exposure tab, so the Exposure tab's trend chart has no gaps. It also keeps the open interest of their next 10 expirations, for the Chain tab's OI chg column. The **Keep readings** switch on the Exposure tab adds and removes symbols here too. Changes save right away.

## Stored tape

The recorded trades are saved in the recorder/data folder and take about 200 to 300 MB per trading day for each connection. Recordings older than your **Keep** setting are deleted automatically.

- Deleting recordings doesn't empty the Flow tab. Its charts keep their own 30 days.
- Today's recording can't be deleted until the day's recording is over.
- Deleted recordings are gone for good.

## Dashboard data

The data the Flow tab is drawn from: its charts and large orders (kept 30 days) and each morning's open interest (kept 400 days, for the AI tab's open interest changes). To clear it, use **Dashboard data** on the Recorder tab. Deleted days can't be rebuilt.
