# Building the Linux version

Built on the Linux machine itself (packaging/build.py can't cross-build):
Linux Mint 22 (Ubuntu 24.04 underneath), x86_64, driven from the Windows PC
over SSH (`ssh mint`). First done 2026-11-04 with 0.8.76.

## What's different on Linux

- **Python:** the system's 3.12 (Mint has no 3.11). The tests pass on it.
- **The window:** pywebview's GTK backend, drawing with the system's
  WebKitGTK (Mint has it). PyGObject and pycairo are in
  requirements-lock-linux.txt and build from source.
- **The system's libraries stay the system's:** the spec leaves GLib, GTK,
  WebKit, OpenSSL and the rest out of the bundle, and drops PyInstaller's
  GTK runtime hooks, so the app uses what apt keeps up to date. Only
  libpython and the extension modules ship (about 29 MB unpacked, a 16 MB
  tarball). A machine without WebKitGTK gets the app in the browser.
  The build prints tracebacks from PyInstaller's GTK hooks ("Namespace
  GIRepository not available"): harmless, nothing of GTK is collected anyway.
- **Keys:** keyring's libsecret backend, through PyGObject: the login
  keyring (gnome-keyring), unlocked when the user logs in.
- **Folders:** the program in `~/.local/opt/OpenDashboard/`, the user's
  in `~/.local/share/OpenDashboard/` (`$XDG_DATA_HOME` if set). Never rename
  the latter.
- **Menu entry:** the installed app writes
  `~/.local/share/applications/opendashboard.desktop` at each start when it's
  missing or points elsewhere (server/desktop.py); About → Remove my keys
  and data takes it out.
- **No TOS RTD** (Windows only), as on a Mac.

## 1. One-time setup on the Linux machine

Needs the user's password, so the user runs it there:

```
sudo apt install -y libgirepository-2.0-dev libcairo2-dev python3-dev
```

Node (only for the tests' JavaScript), no sudo: the linux-x64 tarball from
nodejs.org unpacked to ~/node.

## 2. Code and tests

No git on that side; the code goes over as a file tree. With uncommitted
changes, archive a tree of the working copy instead of HEAD (a temporary
index: `GIT_INDEX_FILE=<copy of .git/index> git add -A`, then `git
write-tree`), which also gives LF line endings (scp would carry CRLF).

```
git archive HEAD | ssh mint "mkdir -p ~/open-dashboard && cd ~/open-dashboard && tar -x"
ssh mint "cd ~/open-dashboard && python3 -m venv .venv && .venv/bin/pip install -q --no-deps -r requirements-lock-linux.txt && .venv/bin/pip install -q httpx==0.28.1 pytest"
ssh mint "cd ~/open-dashboard && PATH=\$HOME/node/bin:\$PATH .venv/bin/python -m unittest discover -s tests -t . -q"
```

220 skip, as on a Mac.

## 3. Build

The window check needs the user's desktop session (logged in; a locked
screen is fine). The build runs the tests first with the Python running it,
so use the venv from step 2 (it has pytest; the system Python doesn't), with
node on the PATH:

```
ssh mint "cd ~/open-dashboard && export PATH=\$HOME/node/bin:\$PATH DISPLAY=:0 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus XDG_RUNTIME_DIR=/run/user/1000 && .venv/bin/python packaging/build.py --installer"
```

Files deleted from the repo since the last build stay on Mint (tar only
adds): remove them first, e.g. from `git diff --name-only --diff-filter=D
<last built commit> HEAD`.

→ `build/installer/OpenDashboard-<version>-Linux-Other.tar.gz`.

## 4. Install or update

Quit the app first. The user's folder isn't touched:

```
mkdir -p ~/.local/opt && rm -rf ~/.local/opt/OpenDashboard
tar -xzf OpenDashboard-<version>-Linux-Other.tar.gz -C ~/.local/opt
~/.local/opt/OpenDashboard/OpenDashboard
```

After the first start it's in the menu as Open Dashboard. The log:
`~/.local/share/OpenDashboard/logs/server.log`.

The build also makes `build/installer/OpenDashboard-<version>-Linux-Ubuntu-Mint.deb` (packaging/build.py
deb()): members double-click it and choose Install. It puts the app in
/opt/open-dashboard with a menu entry; GitHub Actions builds and test-installs it
(.github/workflows/build.yml). A .deb copy can't replace itself (/opt is the
system's): its About tab offers the download instead. Not yet: an AppImage.
