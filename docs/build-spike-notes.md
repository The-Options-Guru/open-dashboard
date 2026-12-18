# Build spike notes (milestone 3a)

What happened when the app was frozen with PyInstaller (`--onedir`), done
2026-10-09 before the paths module is written so its design follows what the
build actually does. The spec and a throwaway launcher are on the
`spike/3a-build` branch (`packaging/spike/`); nothing here is a release path.

Setup: PyInstaller 6.22.3, Python 3.11.9, `requirements-lock.txt`, Windows 11,
built in a separate venv. Checked live after hours against Tradier from the
built folder, with a copy of the settings on a spare port.

## Result

It works. With the fixes below, the frozen app serves the shell, all four
tabs and their files, live data (roots, expirations), a module dropped into a
folder outside the bundle, and the recorder: launched by the dashboard from
the exe, streaming (2,000 of 2,766 symbols), uploading labelled `tradier`,
and closing its sessions as a clean `stop` when the dashboard was killed
outright. 29 MB, 706 files; 34 MB with the whole standard library. Serving
0.5 s after launch.

## What broke, and what it means

1. **Everything resolves inside the bundle.** `ROOT` comes from `__file__`,
   which frozen is `_internal/`. So the first run looked for
   `_internal/config/settings.toml`, and once given settings it wrote
   `_internal/data/open-dashboard.db`, `_internal/recorder/data/` and
   `_internal/recorder/logs/`. Fine in a folder on the desktop; read-only once
   installed under Program Files. The paths module needs two roots: the
   bundle (read-only: `web/`, `modules/`, recorder scripts, the example
   settings) and a per-user folder (settings, `data/`, `recording.json`,
   recorder data and logs, later scripts). Every place that builds a path
   today: `server/config.py`, `server/app.py` (store, recording.json),
   `server/recorder_job.py` (script path, `cwd`), `recorder/config.py`
   (settings, saved list, data, logs).
2. **Connectors are imported by name** (`connectors/__init__.py`), so
   PyInstaller doesn't see them: `No module named 'connectors.tradier'`.
   Modules' `api.py` files are loaded from disk, so whatever they import must
   be bundled too. The spike collects `connectors`, `core`, `server`,
   `uvicorn` and `websockets` whole; the real build should do the same.
3. **The recorder is started as `sys.executable -u record.py`**, and frozen,
   `sys.executable` is the app. The spike's launcher recognises that shape
   and runs the script, which worked first time. The real build should give
   the exe an explicit mode (`OpenDashboard.exe record ...`) set in
   `RecorderJob._command`, the one place made for it. The recorder then shows
   in Task Manager as a second `OpenDashboard.exe`.
4. **Settings problems are invisible.** No settings: a `sys.exit` message in a
   console that closes the moment it opens on a double-click. A settings file
   saved with a UTF-8 byte-order mark (PowerShell 5.1 does this; some editors
   too) is worse: `tomllib` rejects it and the app dies with a traceback, not
   a message. Both are for the connections page and first run; the BOM case
   also affects the source app today.
5. **Only the standard library the app uses is bundled.** A module importing
   `xml.etree`, `html.parser`, `http.server`, `shelve` or `unittest` would
   fail. Bundling the whole standard library (minus tkinter, tests, idle and
   the like) cost 5 MB and fixed all of them.

## What didn't break

- `tzdata` was collected without asking (PyInstaller's hook).
- `web/` and every module's files served from the bundle unchanged.
- Module discovery against a folder next to the exe: a module using only what
  the app bundles loaded, routes and all; one importing `numpy` was left out
  with `api.py: ModuleNotFoundError: No module named 'numpy'` and the app
  carried on, as `server/modules.py` intends.
- SSL, websockets and sqlite in the recorder.
- Windows Defender (real-time on, current signatures) flagged nothing on a
  scan of the folder. The exe is unsigned. One launch from a shell was refused
  ("Permission denied") right after the build and worked a moment later,
  likely a first-run scan. SmartScreen only reacts to downloaded files run
  from Explorer, so it can't be judged here: check at milestone 4 on a clean
  machine, and expect the unsigned-app warning until the build is signed.

## The third-party module question

A module in the installed app can import the standard library (once all of it
is bundled), what the app bundles (FastAPI, Pydantic, Requests, websockets)
and the app's own API (`core`, `connectors`, `server.params`). Anything else is
absent, and the module is left out with a message saying which import failed.

Recommendation: keep exactly that, and document the list in
`docs/writing-a-module.md`. Modules stay Python-capable without the app
promising a package set it would have to keep forever. Add a library to the
build only when a module of ours needs it (principle 7): numpy and pandas
would add tens of MB on their own. Shipping an embedded Python with pip means
compilers, version conflicts between modules, and installing code from the
internet into an app that holds the user's keys; not worth it before anyone
asks. If pure-Python dependencies become a need, a module could carry them in
its own folder; untested.

Whether the installed app loads a module the user drops in at all was
decided separately: it doesn't (ROADMAP.md, What code runs). Technically
it's trivial; the question is trust, since a module runs with the user's
keys.

## For the paths module and milestone 4

- Two roots, as in (1). No user-modules folder: the installed app runs only
  the modules it ships with (ROADMAP.md, What code runs).
- A `record` mode on the exe, as in (3).
- Collect the packages in (2) and the whole standard library (5), and ship
  `DISCLAIMER.md` with the program (the first run shows it, 3e).
- The spike ran with a console window. A windowless build has no stdout; check
  what that does to logging and to `print` before choosing it.
