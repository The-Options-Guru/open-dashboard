# Building the Mac version on a rented Mac

A Mac build needs a Mac (packaging/build.py can't cross-build), and there's
none here, so a cloud Mac is rented for a day or so when a version is ready:
about once a month. What worked on the first rental (Scaleway, 2026-10-30
to 11-04), in order. Driven from the Windows PC over SSH; the screen is only
needed for the build's window check and for looking at the app.

## 1. Rent

- **Scaleway Mac mini**, any Apple Silicon model (M1 is fine) running macOS.
  Not the "Asahi" ones: that's Linux. Tahoe (macOS 26) or newer: a build
  made on an older macOS runs on newer ones, not the reverse.
- Register the SSH key (the PuTTY key in Desktop\ssh, converted to
  ~/.ssh/scaleway_mac_putty). Each rental has a new address: update
  `HostName` under `Host mac` in ~/.ssh/config, then `ssh mac` (accept the
  new host key once). Setup takes a while after renting: a timeout at first
  is normal.
- Keep the login password Scaleway gives out of the repo and out of notes.

## 2. One-time setup on the Mac

```
ssh mac "sw_vers -productVersion; uname -m"          # a macOS version, arm64
```

- **English menus:** a Paris Mac comes up in French.
  `ssh mac "defaults write -g AppleLanguages -array en-US; defaults write -g AppleLocale en_US"`,
  then log out and in at the screen (or quit and reopen the apps).
- **Python 3.11 from python.org**, not the system's 3.9. It needs the admin
  password, so the person at the screen runs it (Terminal, or `ssh -t mac`):
  ```
  curl -fLO https://www.python.org/ftp/python/3.11.9/python-3.11.9-macos11.pkg
  sudo installer -pkg python-3.11.9-macos11.pkg -target /
  ```
- **Node** (only for the tests' JavaScript), no admin needed: the macOS arm64
  tarball from nodejs.org unpacked to ~/node, so `~/node/bin/node` runs.

## 3. Code and tests

There's no git or remote on the Mac: the code goes over as a file tree.

```
git archive HEAD | ssh mac "mkdir -p ~/open-dashboard && cd ~/open-dashboard && tar -x"
ssh mac "cd ~/open-dashboard && /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11 -m venv .venv \
  && .venv/bin/pip install -q --no-deps -r requirements-lock-mac.txt && .venv/bin/pip install -q httpx==0.28.1 pytest"
ssh mac "cd ~/open-dashboard && PATH=\$HOME/node/bin:\$PATH .venv/bin/python -m unittest discover -s tests -t . -q"
```

The same number of tests skip as on Windows, plus two that need the local
recording fixture. Later versions: the `git archive` line again (it writes
over the old tree), and the venv only when requirements-lock-mac.txt changed.

**When requirements.txt changes**, the Mac lock is made again on the Mac:
a fresh venv, `pip install -r requirements.txt` (plus the pins the Windows
lock's header explains), test the app, then `pip freeze >
requirements-lock-mac.txt` and bring the file back to the PC to commit.

## 4. Build

Someone has to be **logged in at the Mac's screen** first (screen sharing:
RDM or TigerVNC through `ssh -L 5901:localhost:5900 mac`, then
localhost:5901). Over SSH alone the window check fails: the app finds no
screen.

```
ssh mac "cd ~/open-dashboard && caffeinate -u -t 2; .venv/bin/python packaging/build.py --installer"
scp mac:open-dashboard/build/installer/OpenDashboard-<version>-Mac-Apple-Silicon.dmg build/installer/
ssh mac "rm -rf ~/open-dashboard/build/dist/'Open Dashboard.app' ~/open-dashboard/build/dmg"
```

`caffeinate -u` wakes the display. The last line removes the build's copy
of the app, which Spotlight otherwise shows as a second Open Dashboard.
Check the copy on the PC matches (`shasum -a 256` there, `sha256sum` here).

## 5. Try it

- **Install as a member would:** download the .dmg in Safari (a Drive link
  works; Google warns it "can't scan" a .dmg), drag the app to
  Applications, open it from there, and get past Gatekeeper with System
  Settings → Privacy & Security → Open Anyway. A file copied with scp
  carries no download mark, so it skips that test.
- **Quick install for testing:** quit the app, then
  `hdiutil attach` the .dmg and `ditto` the app into /Applications.
- **Keys go through Apple's `security` tool** (connectors/mac_keychain.py)
  from the first build after 0.9.15, so a new build no longer asks for the
  Keychain once per saved key. Not yet run on a Mac: see the checks below.
- **Pasting a key into the Mac:** `Get-Clipboard -Raw | ssh mac "tr -d '\r\n' | pbcopy"`
  from PowerShell, then Edit → Paste on the Mac (Windows catches the key
  combinations). Clear it after: `ssh mac "printf '' | pbcopy"`.
- The app's log: `~/Library/Application Support/OpenDashboard/logs/server.log`.

### Keychain checks (first build after 0.9.15)

**Run on the second rental (2026-11-15, macOS 27, M1):** 0.8.77 → the
fixed 0.9.18 builds. Passed: 1, 2, 3, 4, 6, 7, 8, 9, 10; 5 passed on
0.9.19 (tastytrade's client id, secret and refresh token survived a quit
and reopen, /ES loaded, no prompt). Found and fixed on the way: one denied key took every
connection down; a denied or locked key prompted again at each read; Cancel
while saving gave "Internal Server Error"; the Discord sign-in had been
refused by the cross-site guard since 0.9.4 (every system).
Notes for the member guide: the login Keychain unlocks when the Mac is
logged in, so normally nothing asks; a locked Keychain asks once ("security
wants to use the login keychain"), Cancel = keys missing until the next
start, nothing lost. `security lock-keychain` over SSH doesn't lock the
screen session's Keychain: run it in Terminal on the Mac. Over SSH,
`security ... -w` can't read keys at all (exit 36). Keychain Access on
macOS 27 isn't in Utilities and Spotlight doesn't find it: Finder → Go → Go
to Folder → `/System/Library/CoreServices/Applications`.

The list as written before the run:

1. **No prompt on a fresh save.** New build, no keys yet: save a key in
   Connections, quit, reopen. No Keychain prompt at any point, and the
   connection works. In Keychain Access the item is named
   `OpenDashboard/<connection>/<field>`, account "Open Dashboard".
2. **No prompt after an update.** Install the next build over it and
   open it: no prompt, keys still there. This is the point of the change.
3. **Moving over from an older build.** Install 0.9.15 or older, save two
   keys and sign in with Discord, then install the new build: one prompt
   per key ("Always Allow" or "Allow"), server.log says "moved ... over in
   the key store" for each, and the older items (account = the field
   name) are gone from Keychain Access. Does removing the older item ask
   again or get refused ("couldn't remove the older ...")? Then the next
   build: no prompt.
4. **Deny while moving over.** Deny a prompt: the app opens, that
   connection says its key is missing, and the next start asks again.
   Typing the key in again saves without a prompt; is the older item
   removed, and if not, does anything ask later?
5. **Values come back whole.** A Schwab or tastytrade login (long, JSON
   with quotes) survives a quit and reopen: the connection stays logged in.
6. **Remove my keys and data** leaves no connection's `OpenDashboard/...`
   item, new or older, in Keychain Access, and doesn't prompt. The Discord
   unlock (`OpenDashboard/license/token`) stays by design (the About tab
   says so): Sign out removes it.
7. **The recorder** reads its keys without a prompt (a second process).
8. **A locked Keychain** (Keychain Access → lock "login", then open the
   app): macOS should ask to unlock it; note what the app shows meanwhile.
9. **What a sweep gets:** `security dump-keychain -d` in Terminal: are our
   items given without a prompt while other apps' items ask? Decides
   whether scrambling the stored value is worth adding.
10. **Where Keychain Access is** on the rental's macOS (26 moved it out of
    Utilities: Spotlight finds it), for the member instructions.

## 6. Before the rental ends

- In the app, About → **Remove my keys and data**, then empty the Bin
  (the Mac says Bin, not Trash).
- Anything else installed for testing, e.g. Ollama: `~/Applications/Ollama.app`
  and its models in `~/.ollama`.
- Check the Keychain is clear: `ssh mac "security find-generic-password -s OpenDashboard/openrouter/api_key"`
  (and the other saved keys) should find nothing. Delete `~/open-dashboard`. Clear the clipboard.
