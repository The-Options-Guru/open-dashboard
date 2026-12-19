# Privacy

Open Dashboard runs on your computer. It has no accounts of ours, no
analytics, no crash reports and no tracking. This page lists everything it
sends anywhere, and how to turn each off.

## What it sends, and to whom

**The data services you connect.** On the Connections tab you add your own
accounts (your broker, data providers, an AI provider). The app talks to each
one directly, with your key, to get the data you ask for. Your keys stay in
your computer's own key store (Windows Credential Manager, the Mac Keychain,
or Linux's secret store), never in a file and never sent to us. Some sources
are free and need no key, or a free one (Yahoo, Polymarket, Cboe, FRED, SEC
EDGAR); they too are used only once you add them. SEC EDGAR asks every program for a contact
email, so the one you type there is sent with each request to the SEC.

**Your AI provider, if you add one.** A question you ask on the AI tab, or in
a tab's Ask AI box, goes to that provider with the market data you ticked.
The app shows you that data before it's sent. Nothing goes to an AI unless
you ask.

**Looking for updates.** At start and every few hours the app reads a small
file from this project's releases on GitHub to see whether there is a newer
version, and downloads the new installer from there when you ask. The
request says only which system it's for (Windows, Mac or Linux); nothing
about you or your data. Like any website, GitHub sees your internet address.
(Versions up to 0.9.77 asked our update service on Cloudflare instead.) To
turn it off: on the About tab, untick **Look for new versions by itself**.
**Check now** still works when you ask.

**The Discord sign-in, if you use it.** Only when you click **Sign in with
Discord** (for the members' Chat tab), your browser goes to our sign-in
service and to Discord. Discord tells the service your Discord user id and
whether you have the member role; the service sends back a sign-in token,
kept in your key store with a scrambled id of this computer. About once a
week the app sends that token back to the service to recheck the role. The
service stores nothing. To stop it: **Sign out** on the About tab.

**The members' chat, if you use it.** While you're signed in and looking at
the Chat tab, the app reads the members' channel of our Discord server
through our service, and the messages you send are posted there under your
Discord name. Names show in their Discord role colour: for that, the service
remembers which Discord account posted each of the last 200 messages sent
from the app (Discord itself doesn't say), and nothing else. Nothing is read
or sent while the tab isn't on screen.

**Your own devices, if you turn them on.** Watching from your phone and
recording on another computer let your own devices reach this one, on your
home network or your own Tailscale network. Nothing passes through our
service. Both are off until you turn them on, on the About tab.

## What it never sends

Your keys, your recordings, your settings, your trades, or anything about
how you use the app. There is no usage data to send: the app doesn't collect
it.

## Questions

Ask in our Discord: https://discord.gg/r7a6vawX8c
