"""The synthetic member: uses an installed Open Dashboard that is left running
(the Mint test bed) the way a member would, all day, and writes down what
looks wrong.

    python3 walker.py run              # forever (the systemd user service)
    python3 walker.py once             # one full pass, printed, nothing written
    python3 walker.py report [DAY]     # rebuild a day's report (default today, ET)

Layer 1: the app's own HTTP API plus /proc. Layer 2, the browser, is
walker_browser.py; this file's daily report includes what it finds.

- Read-only. Only GETs, the ones the page itself makes; never a PUT, POST or
  DELETE, so it never changes settings, symbols or recorded data. Its own
  files live apart from the app's (OUT), and the only thing it deletes is
  its own files older than KEEP_DAYS.
- Through the app only: it never calls a broker. Most checks read what the
  app already stored; a "visit" (one symbol every VISIT_EVERY passes) opens
  GEX and Chain like a member, which costs one chain fetch.
- No AI calls: those cost tokens on the user's key.
- It never starts, stops or restarts the app. The app stays open for days;
  how it holds up over that time is the thing being tested.

Standard library only, so it runs on the system Python with nothing installed.
It isn't part of the app and isn't in the installer.
"""

import json
import math
import os
import re
import shutil
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BASE = os.environ.get("OD_WALKER_URL", "http://127.0.0.1:8787").rstrip("/")
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
APP_DATA = DATA_HOME / "OpenDashboard"
OUT = Path(os.environ.get("OD_WALKER_OUT") or DATA_HOME / "OpenDashboard-walker")

PASS_S = 300            # one pass every five minutes, day and night
VISIT_EVERY = 3         # a symbol visit every third pass (15 minutes)
HOURLY_EVERY = 12
INSIDERS_EVERY = 36     # the whole-market insider scan sets the SEC reading for a few minutes
KEEP_DAYS = 30
TIMEOUT_S = 30
SLOW_MS = 10_000
FLOW_STALE_S = 20 * 60  # a recorded symbol with no new minute for this long, in hours it trades
LAG_PROBLEM_MS = 5_000  # the recorder's "lag p50" above this

LOG_MARKERS = re.compile(r"error|exception|traceback|reconnect|fail|refus|timed out|exit|expired|gave up",
                         re.I)


# -- time --------------------------------------------------------------------

def now_et() -> datetime:
    return datetime.now(ET)


def stocks_phase(t: datetime) -> str:
    """regular, extended, overnight (weeknights) or weekend, for stocks."""
    m = t.hour * 60 + t.minute
    wd = t.weekday()            # Monday 0
    if wd == 5 or (wd == 6 and m < 20 * 60) or (wd == 4 and m >= 20 * 60):
        return "weekend"
    if wd < 5 and 9 * 60 + 30 <= m < 16 * 60:
        return "regular"
    if wd < 5 and 4 * 60 <= m < 20 * 60:
        return "extended"
    return "overnight"


def futures_open(t: datetime) -> bool:
    """CME equity futures: Sunday 18:00 to Friday 17:00 ET, less 17:00-18:00 daily."""
    m, wd = t.hour * 60 + t.minute, t.weekday()
    if wd == 5 or (wd == 6 and m < 18 * 60) or (wd == 4 and m >= 17 * 60):
        return False
    return not (17 * 60 <= m < 18 * 60)


def is_future(symbol: str) -> bool:
    return symbol.startswith("/")


def session_day(t: datetime, symbol: str) -> str:
    """The trading day the app files `t` under (core/sessions.py
    session_date_of): stocks roll at the 09:30 open, not midnight, futures at
    18:00 to the next day. Yesterday's expiration listed overnight is the
    app's design, not a missed rollover."""
    m = t.hour * 60 + t.minute
    if is_future(symbol):
        return (t + timedelta(days=1)).date().isoformat() if m >= 18 * 60 else t.date().isoformat()
    return (t - timedelta(days=1)).date().isoformat() if m < 9 * 60 + 30 else t.date().isoformat()


def trading(t: datetime, symbol: str) -> bool:
    return futures_open(t) if is_future(symbol) else stocks_phase(t) != "weekend"


def age_s(ms) -> float | None:
    return None if not ms else time.time() - ms / 1000


# -- one pass's findings -----------------------------------------------------

class Pass:
    def __init__(self, t: datetime):
        self.t = t
        self.calls: list[dict] = []
        self.problems: dict[str, str] = {}   # key -> text; the key dedupes across passes
        self.events: list[str] = []
        self.notes: dict = {}

    def problem(self, key: str, text: str) -> None:
        self.problems.setdefault(key, text)

    def get(self, path: str, expect=(200,), label: str | None = None):
        """GET path; the parsed JSON, or None when it failed (a problem is noted)."""
        label = label or path.split("?")[0]
        start = time.monotonic()
        status, body = 0, b""
        try:
            req = urllib.request.Request(BASE + path, headers={"User-Agent": "od-walker"})
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        except (OSError, ValueError) as e:
            ms = int((time.monotonic() - start) * 1000)
            self.calls.append({"path": label, "status": 0, "ms": ms, "bytes": 0})
            self.problem(f"down:{label}", f"{label}: no answer ({type(e).__name__}: {e})")
            return None
        ms = int((time.monotonic() - start) * 1000)
        self.calls.append({"path": label, "status": status, "ms": ms, "bytes": len(body)})
        if ms > SLOW_MS:
            self.problem(f"slow:{label}", f"{label}: took {ms / 1000:.1f}s")
        try:
            data = json.loads(body) if body else None
        except ValueError:
            self.problem(f"json:{label}", f"{label}: answer isn't JSON ({status})")
            return None
        if status not in expect:
            why = data.get("error") or data.get("reason") if isinstance(data, dict) else ""
            self.problem(f"http:{label}:{status}", f"{label}: HTTP {status} {why or ''}".strip())
            return None
        return data

    def guarded(self, name: str, fn, *args) -> None:
        """A check that crashed is the walker's bug, noted, never fatal."""
        try:
            fn(self, *args)
        except Exception as e:  # noqa: BLE001
            self.problem(f"walker:{name}", f"walker check {name} crashed: {type(e).__name__}: {e}")
            traceback.print_exc()


# -- processes (/proc) -------------------------------------------------------

def _proc(pid: int) -> dict | None:
    p = Path("/proc") / str(pid)
    try:
        status = (p / "status").read_text()
        stat = (p / "stat").read_text()
        fds = len(os.listdir(p / "fd"))
    except OSError:
        return None
    fields = stat[stat.rfind(")") + 2:].split()
    clk = os.sysconf("SC_CLK_TCK")
    boot = float(Path("/proc/stat").read_text().split("btime ")[1].split()[0])
    started = boot + int(fields[19]) / clk
    rss = re.search(r"VmRSS:\s+(\d+)", status)
    threads = re.search(r"Threads:\s+(\d+)", status)
    return {"pid": pid, "ppid": int(fields[1]), "rssMb": round(int(rss.group(1)) / 1024, 1) if rss else 0,
            "threads": int(threads.group(1)) if threads else 0, "fds": fds,
            "cpuS": round((int(fields[11]) + int(fields[12])) / clk, 1),
            "uptimeS": int(time.time() - started)}


def processes() -> dict:
    """The app, its recorders and its WebKit window processes, by role."""
    found: dict = {}
    rows = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            argv = (Path("/proc") / d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        argv = [a.decode(errors="replace") for a in argv if a]
        if argv:
            rows.append((int(d), argv))
    app = [pid for pid, a in rows if a[0].endswith("/OpenDashboard") and len(a) == 1]
    if app:
        found["app"] = app[0]
    for pid, a in rows:
        if a[0].endswith("/OpenDashboard") and len(a) > 1 and a[1] == "record":
            found["recorder-futures" if "--futures" in a else "recorder"] = pid
        elif "WebKitWebProcess" in a[0] or "WebKitNetworkProcess" in a[0]:
            info = _proc(pid)
            if info and info["ppid"] == found.get("app"):
                found["webkit-web" if "WebKitWebProcess" in a[0] else "webkit-net"] = pid
    return {role: info for role, pid in found.items() if (info := _proc(pid))}


# -- the checks --------------------------------------------------------------

def check_app(p: Pass, state: dict) -> None:
    procs = processes()
    p.notes["procs"] = procs
    if "app" not in procs:
        p.problem("app:not-running", "the app isn't running")
    about = p.get("/api/about")
    if about:
        p.notes["version"] = about.get("appVersion")
    app_pid = procs.get("app", {}).get("pid")
    if state.get("appPid") and app_pid and app_pid != state["appPid"]:
        p.events.append(f"app restarted (pid {state['appPid']} -> {app_pid})")
    if p.notes.get("version") and state.get("version") and p.notes["version"] != state["version"]:
        p.events.append(f"version {state['version']} -> {p.notes['version']}")
    lic = p.get("/api/license")
    if lic:
        p.notes["tier"] = lic.get("tier")
        if state.get("tier") and lic.get("tier") != state["tier"]:
            p.events.append(f"license {state['tier']} -> {lic.get('tier')}")
    mods = p.get("/api/modules") or []
    for m in mods:
        if m.get("locked") or m.get("missing"):
            p.problem(f"module:{m['name']}", f"tab {m.get('title')} locked={m.get('locked')} "
                                             f"missing={m.get('missing')}")
    conns = p.get("/api/connections")
    if conns and conns.get("problem"):
        p.problem("connections", f"connections: {conns['problem']}")


def check_recorder(p: Pass, state: dict) -> None:
    st = p.get("/api/m/recorder/status")
    if not st:
        return
    phase = stocks_phase(p.t)
    for name in ("job", "futures"):
        job = st.get(name)
        if not job:
            continue
        s = job.get("state")
        p.notes[f"recorder.{name}"] = s
        old = state.get(f"recorder.{name}")
        if old and old != s:
            p.events.append(f"recorder {name}: {old} -> {s} {job.get('detail') or ''}".strip())
        if s in ("restarting", "blocked"):
            p.problem(f"recorder:{name}:{s}", f"recorder {name} {s}: {job.get('detail')}")
        elif s == "off" and job.get("enabled"):
            p.problem(f"recorder:{name}:off", f"recorder {name} off: {job.get('detail')}")
        if s == "recording" and job.get("pid") and not Path(f"/proc/{job['pid']}").exists():
            p.problem(f"recorder:{name}:pid", f"recorder {name} says recording but pid {job['pid']} is gone")
        if name == "job" and phase == "regular" and s != "recording":
            p.problem("recorder:job:not-recording", f"stock recorder {s} during regular hours "
                                                    f"({job.get('detail') or 'no detail'}) - a holiday?")
        if name == "futures" and futures_open(p.t) and s not in ("recording", None):
            p.problem("recorder:futures:not-recording", f"futures recorder {s} while futures trade "
                                                        f"({job.get('detail') or 'no detail'})")


def check_gex_watch(p: Pass, state: dict) -> None:
    w = p.get("/api/m/gex/watch")
    if not w:
        return
    every = w.get("everyS") or 300
    combos = []
    for c in w.get("combos", []):
        if not c.get("active"):
            continue
        name = f"{c['symbol']}/{c['root']}"
        combos.append(c)
        if c.get("error"):
            p.problem(f"gexwatch:{name}:error", f"GEX background reading {name}: {c['error']}")
        # Readings stop while the market is closed, keeping the last one's
        # expiration: only judged while it trades, against its session's day.
        day = session_day(p.t, c["symbol"])
        is_open = trading(p.t, c["symbol"])
        if is_open and c.get("expiration") and c["expiration"] < day:
            p.problem(f"gexwatch:{name}:expired",
                      f"GEX background reading {name} still on {c['expiration']} (session {day})")
        a = age_s(c.get("lastMs"))
        if is_open and (a is None or a > 3 * every):
            p.problem(f"gexwatch:{name}:stale", f"GEX background reading {name} last "
                                                f"{'never' if a is None else f'{a / 60:.0f} min ago'}")
    p.notes["combos"] = [{"symbol": c["symbol"], "root": c["root"], "expiration": c.get("expiration")}
                         for c in combos]


def check_flow(p: Pass, state: dict) -> None:
    rec = p.get("/api/m/flow/recorded")
    if not rec:
        return
    phase = stocks_phase(p.t)
    fresh = {}
    for c in rec.get("combos", []):
        if c.get("recording") is False:  # stored tape only: not expected to be fresh
            continue
        q = f"symbol={_q(c['symbol'])}&root={_q(c['root'])}"
        s = p.get(f"/api/m/flow/sessions?{q}")
        if not s:
            continue
        # futures file 18:00-24:00 under the next day
        today = session_day(p.t, c["symbol"])
        day = next((x for x in s.get("sessions", []) if x.get("day") == today), None)
        a = age_s(day and day.get("lastMs"))
        fresh[c["symbol"]] = None if a is None else int(a)
        flowing = futures_open(p.t) if is_future(c["symbol"]) else phase == "regular"
        if flowing and (a is None or a > FLOW_STALE_S):
            p.problem(f"flow:{c['symbol']}:stale",
                      f"Flow {c['symbol']}: no recorded minute {'today' if a is None else f'for {a / 60:.0f} min'}")
    p.notes["flowAgeS"] = fresh


def check_storage(p: Pass, state: dict) -> None:
    s = p.get("/api/m/recorder/storage")
    if s:
        p.notes["tapeBytes"] = s.get("totalBytes")
    try:
        du = shutil.disk_usage(APP_DATA)
        p.notes["diskFreePct"] = round(100 * du.free / du.total, 1)
        if du.free / du.total < 0.10:
            p.problem("disk", f"disk {p.notes['diskFreePct']}% free")
    except OSError:
        pass
    p.notes["logBytes"] = sum(f.stat().st_size for f in (APP_DATA / "recorder/logs").glob("*.log")) \
        + sum(f.stat().st_size for f in (APP_DATA / "logs").glob("*"))


def check_logs(p: Pass, state: dict) -> None:
    """New warning and error lines in the app's and the recorder's logs since
    the last pass (state keeps where each file was read up to)."""
    pos = state.setdefault("logPos", {})
    lines: list[str] = []
    files = [APP_DATA / "logs/server.log"]
    today_log = APP_DATA / f"recorder/logs/{p.t.date().isoformat()}.log"
    files.append(today_log)
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        key = str(f)
        at, ino = pos.get(key, [None, None])
        if at is None:          # first sight: start from the end, not a day's backlog
            pos[key] = [st.st_size, st.st_ino]
            continue
        if ino != st.st_ino or st.st_size < at:     # rotated
            at = 0
        with open(f, "rb") as fh:
            fh.seek(at)
            chunk = fh.read(20_000_000)
        pos[key] = [at + len(chunk), st.st_ino]
        for raw in chunk.decode(errors="replace").splitlines():
            if f.name == "server.log":
                if " WARNING " in raw or " ERROR " in raw or "Traceback" in raw:
                    lines.append(raw)
            else:
                lag = re.search(r"lag p50 (\d+)ms", raw)
                if lag and int(lag.group(1)) > LAG_PROBLEM_MS:
                    p.problem("recorder:lag", f"recorder lag p50 {lag.group(1)} ms")
                if "contracts" not in raw and LOG_MARKERS.search(raw):
                    lines.append("[recorder] " + raw)
    for raw in lines:
        if " ERROR " in raw or "Traceback" in raw:
            p.problem(f"log:{normalize(raw)[:120]}", f"log error: {raw[:300]}")
    p.notes["logLines"] = lines[:200]


def visit(p: Pass, state: dict, combo: dict) -> None:
    """Open one symbol's tabs like a member: GEX, Chain, Flow, Chart,
    News and Insiders."""
    sym, root = combo["symbol"], combo["root"]
    exps = p.get(f"/api/expirations?symbol={_q(sym)}&root={_q(root)}", label="/api/expirations")
    today = p.t.date().isoformat()
    day = session_day(p.t, sym)
    listed = (exps or {}).get("expirations") or []
    if listed and listed[0] < day:
        p.problem(f"expirations:{sym}", f"{sym} expirations still start at {listed[0]} (session {day})")
    # The nearest listed one still to come, as the selection bar offers it;
    # not the background reading's, which stays on Friday's all weekend.
    exp = next((e for e in listed if e >= day), None)
    if not exp:
        return
    q = f"symbol={_q(sym)}&root={_q(root)}&expiration={exp}"
    is_open = trading(p.t, sym)

    r = p.get(f"/api/m/gex/refresh?{q}&withSnapshot=1", expect=(200, 502), label="/api/m/gex/refresh")
    snap = (r or {}).get("snapshot")
    if r and not r.get("ok"):
        p.problem(f"gex:{sym}:refused", f"GEX {sym} {exp}: {r.get('reason') or r.get('error')}")
    if snap:
        if not snap.get("strikes"):
            p.problem(f"gex:{sym}:empty", f"GEX {sym} {exp}: no strikes")
        spot, qs = snap.get("spot"), snap.get("quoteSpot")
        if not _finite(spot):
            p.problem(f"gex:{sym}:spot", f"GEX {sym}: spot is {spot}")
        elif _finite(qs) and abs(spot - qs) / spot > 0.02:
            p.problem(f"gex:{sym}:spot-gap", f"GEX {sym}: spot {spot} vs quote {qs}")
        for k in ("gammaFlip", "callWall", "putWall"):
            if snap.get(k) is not None and not _finite(snap[k]):
                p.problem(f"gex:{sym}:{k}", f"GEX {sym}: {k} is {snap[k]}")
        as_of = datetime.fromisoformat(snap["asOf"].replace("Z", "+00:00"))
        if (datetime.now(as_of.tzinfo) - as_of).total_seconds() > 300:
            p.problem(f"gex:{sym}:old", f"GEX {sym}: refreshed snapshot dated {snap['asOf']}")
    hist = p.get(f"/api/m/gex/gex-history?{q}")
    if hist is not None and is_open and not hist.get("points"):
        p.problem(f"gex:{sym}:history", f"GEX {sym} {exp}: no history points today")
    p.get(f"/api/m/gex/gex-sessions?symbol={_q(sym)}&root={_q(root)}")

    ch = p.get(f"/api/m/chain/chain?{q}")
    if ch is not None:
        strikes = ch.get("strikes") or []
        if not strikes:
            p.problem(f"chain:{sym}:empty", f"Chain {sym} {exp}: no strikes")
        crossed = sum(1 for s in strikes for side in ("call", "put")
                      if (o := s.get(side)) and o.get("bid") and o.get("ask") and o["bid"] > o["ask"])
        if strikes and crossed > max(3, len(strikes) // 10):
            p.problem(f"chain:{sym}:crossed", f"Chain {sym} {exp}: {crossed} quotes with bid above ask")

    p.get(f"/api/m/flow/minutes?{q}")
    p.get(f"/api/m/flow/flags?symbol={_q(sym)}&root={_q(root)}")
    p.get(f"/api/m/flow/by-expiration?symbol={_q(sym)}&root={_q(root)}&day={today}")
    p.get(f"/api/m/flow/volume-history?{q}")

    # A future trades around the clock: its bars are asked for with extended
    # hours, or the last regular-hours bar (15:55) reads as stale all night.
    bars = p.get(f"/api/chart/bars?symbol={_q(sym)}" + ("&ext=1" if is_future(sym) else ""),
                 label="/api/chart/bars")
    if bars is not None:
        b = bars.get("bars") or []
        if not b:
            p.problem(f"chart:{sym}:empty", f"Chart {sym}: no bars")
        elif (stocks_phase(p.t) == "regular" and not is_future(sym)) or (is_future(sym) and futures_open(p.t)):
            last = datetime.fromisoformat(b[-1]["t"]).replace(tzinfo=ET)
            if (p.t - last).total_seconds() > 30 * 60:
                p.problem(f"chart:{sym}:old", f"Chart {sym}: last bar {b[-1]['t']}")
    if not is_future(sym):
        p.get(f"/api/m/news/symbol?symbol={_q(sym)}")
        if sym not in ("SPX", "NDX", "RUT", "VIX", "XSP"):
            p.get(f"/api/m/insiders/trades?symbol={_q(sym)}")
    p.notes["visited"] = f"{sym} {root} {exp}"


def hourly(p: Pass, state: dict) -> None:
    p.get("/api/m/news/market")
    p.get("/api/m/news/earnings")
    p.get("/api/chart/settings")
    p.get("/api/chart/indicators")
    p.get("/api/m/recorder/uploaded")
    p.get("/api/connections/setup")


def insiders_market(p: Pass, state: dict) -> None:
    m = p.get("/api/m/insiders/market")
    if m is not None:
        p.notes["insidersMarket"] = {"buys": len(m.get("buys") or []), "sells": len(m.get("sells") or [])}


# -- helpers -----------------------------------------------------------------

def _q(s: str) -> str:
    return urllib.request.quote(s, safe="")


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)


def normalize(line: str) -> str:
    """A log line with its times and numbers taken out, so repeats group."""
    line = re.sub(r"^\S+ \S+ ", "", line)                  # server.log's date and time
    line = re.sub(r"\[\d\d:\d\d:\d\d ET\]", "", line)
    return re.sub(r"\d+(\.\d+)?", "N", line).strip()


# -- a pass, and the loop ----------------------------------------------------

def one_pass(n: int, state: dict, everything: bool = False) -> Pass:
    p = Pass(now_et())
    p.notes["n"] = n
    p.guarded("app", check_app, state)
    if "down:/api/about" in p.problems:
        # One line for "the app isn't answering", not one per endpoint.
        p.problems = {k: v for k, v in p.problems.items() if not k.startswith("down:")}
        p.problem("app:no-answer", f"the app isn't answering at {BASE}")
        state["day"] = p.t.date().isoformat()
        return p
    p.guarded("recorder", check_recorder, state)
    p.guarded("gex_watch", check_gex_watch, state)
    p.guarded("flow", check_flow, state)
    p.guarded("storage", check_storage, state)
    p.guarded("logs", check_logs, state)
    combos = p.notes.get("combos") or []
    if combos and (everything or n % VISIT_EVERY == 0):
        p.guarded("visit", visit, state, combos[(n // VISIT_EVERY) % len(combos)])
    if everything or n % HOURLY_EVERY == 0:
        p.guarded("hourly", hourly, state)
    if everything or n % INSIDERS_EVERY == 0:
        p.guarded("insiders_market", insiders_market, state)

    day = p.t.date().isoformat()
    if state.get("day") and state["day"] != day:
        p.events.append(f"new day {day} (was {state['day']})")
    procs = p.notes.get("procs", {})
    state.update({"day": day, "appPid": procs.get("app", {}).get("pid") or state.get("appPid"),
                  "version": p.notes.get("version") or state.get("version"),
                  "tier": p.notes.get("tier") or state.get("tier")})
    for k in ("recorder.job", "recorder.futures"):
        if k in p.notes:
            state[k] = p.notes[k]
    return p


def record(p: Pass) -> None:
    row = {"ts": int(p.t.timestamp()), "et": p.t.isoformat(timespec="seconds"), "calls": p.calls,
           "problems": p.problems, "events": p.events, **p.notes}
    with open(OUT / f"samples-{p.t.date().isoformat()}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")


def load_state() -> dict:
    try:
        return json.loads((OUT / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    tmp = OUT / "state.json.tmp"
    tmp.write_text(json.dumps(state))
    tmp.replace(OUT / "state.json")


def prune() -> None:
    """The walker's own files older than KEEP_DAYS; nothing of the app's."""
    cutoff = time.time() - KEEP_DAYS * 86400
    for f in OUT.glob("*-20??-??-??.*"):
        if f.stat().st_mtime < cutoff:
            f.unlink()


def run() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    state = load_state()
    n = state.get("n", 0)
    print(f"walker: {BASE}, writing to {OUT}, a pass every {PASS_S}s", flush=True)
    while True:
        started = time.monotonic()
        day_before = state.get("day")
        p = one_pass(n, state)
        record(p)
        state["n"] = n = n + 1
        save_state(state)
        if day_before and day_before != state["day"]:
            write_report(date.fromisoformat(day_before))
            prune()
        write_report(p.t.date())
        print(f"{p.t:%H:%M} pass {n}: {len(p.calls)} calls, {len(p.problems)} problems"
              + (f", events: {'; '.join(p.events)}" if p.events else ""), flush=True)
        time.sleep(max(5, PASS_S - (time.monotonic() - started)))


# -- the daily report --------------------------------------------------------

def read_day(d: date, kind: str = "samples") -> list[dict]:
    """A day's rows: "samples" (this file's passes) or "browser" (walker_browser.py)."""
    f = OUT / f"{kind}-{d.isoformat()}.jsonl"
    if not f.exists():
        return []
    rows = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def slope_per_hour(points: list[tuple[float, float]]) -> float | None:
    if len(points) < 12:
        return None
    xs, ys = [x / 3600 for x, _ in points], [y for _, y in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else None


def mb(b) -> str:
    return "-" if b is None else f"{b / 1e6:,.0f} MB"


def browser_section(brows: list[dict], d: date) -> list[str]:
    """The resident page's memory and the tours' tabs (walker_browser.py)."""
    if not brows:
        return []
    out = ["## Browser", ""]
    samples = [r for r in brows if r.get("kind") == "sample"]
    if samples:
        first, last = samples[0]["resident"], samples[-1]["resident"]
        heap = slope_per_hour([(r["ts"], r["resident"]["heapMb"]) for r in samples])
        nodes = slope_per_hour([(r["ts"], r["resident"]["nodes"]) for r in samples])
        out += [f"Resident page (never closed), open {last['openH']} h, {last['cycles']} cycles through "
                f"every tab, on {last['symbol']} now:", "",
                "| | First | Last | Trend |", "|---|---|---|---|",
                f"| JS heap | {first['heapMb']} MB | {last['heapMb']} MB | "
                f"{'-' if heap is None else f'{heap:+.2f} MB/h'} |",
                f"| DOM nodes | {first['nodes']} | {last['nodes']} | {'-' if nodes is None else f'{nodes:+.0f}/h'} |",
                f"| Listeners | {first['listeners']} | {last['listeners']} | |",
                f"| Documents | {first['documents']} | {last['documents']} | |", ""]
    tours = [r for r in brows if r.get("kind") == "tour"]
    if tours:
        names = list(tours[-1]["tabs"])
        out += [f"{len(tours)} fresh tours; screenshots of the last in screenshots/latest/, "
                f"tabs with a problem in screenshots/{d.isoformat()}/.", "",
                "Load: until the tab's requests went quiet; \"polls\" when they never did in 10 s.", "",
                "| Tab | Load p50 | max | Tours with a problem |", "|---|---|---|---|"]
        for n in names:
            got = [t["tabs"][n].get("ms") for t in tours if n in t.get("tabs", {})]
            ms = sorted(m for m in got if m is not None)
            p50 = f"{ms[len(ms) // 2] / 1000:.1f}s" if ms else "polls"
            top = "polls" if None in got else (f"{ms[-1] / 1000:.1f}s" if ms else "-")
            bad = sum(1 for t in tours if any(k.startswith(f"tab:{n}:") for k in t["problems"]))
            out.append(f"| {n} | {p50} | {top} | {bad or ''} |")
        out.append("")
    blocked = sorted({b for r in brows for b in r.get("blocked", [])})
    if blocked:
        out += ["Writes the page tried and the walker blocked: " + ", ".join(blocked), ""]
    return out


def write_report(d: date) -> Path | None:
    rows = read_day(d)
    if not rows:
        return None
    hm = lambda r: r["et"][11:16]   # noqa: E731
    out = [f"# Walker report {d.isoformat()}", ""]
    last = rows[-1]
    versions = sorted({r.get("version") for r in rows if r.get("version")})
    app = last.get("procs", {}).get("app")
    up = f"{app['uptimeS'] / 3600:.1f} h" if app else "not running"

    brows = read_day(d, "browser")
    problems: dict[str, dict] = {}
    for r in sorted(rows + brows, key=lambda r: r["ts"]):
        for k, text in r.get("problems", {}).items():
            e = problems.setdefault(k, {"text": text, "first": hm(r), "last": hm(r), "count": 0})
            e["last"], e["count"] = hm(r), e["count"] + 1
    still = set(last.get("problems", {}))
    for kind in ("sample", "tour"):     # the browser's latest of each
        latest = [r for r in brows if r.get("kind") == kind]
        if latest:
            still |= set(latest[-1].get("problems", {}))
    verdict = (f"**{len(problems)} problem(s)**, {len(still)} still present at the last pass"
               if problems else "**No problems.**")
    out += [f"{verdict}  ", f"{len(rows)} passes, {rows[0]['et'][11:16]} to {last['et'][11:16]} ET; "
            f"version {', '.join(versions) or '?'}; app up {up} at the last pass.", ""]

    if problems:
        out += ["## Problems", "", "| | Problem | First | Last | Passes |", "|---|---|---|---|---|"]
        for k, e in sorted(problems.items(), key=lambda kv: (kv[0] not in still, kv[1]["first"])):
            out.append(f"| {'now' if k in still else 'gone'} | {e['text'].replace('|', '/')} | "
                       f"{e['first']} | {e['last']} | {e['count']} |")
        out.append("")

    events = sorted((hm(r), e) for r in rows + brows for e in r.get("events", []))
    if events:
        out += ["## Events", ""] + [f"- {t} {e}" for t, e in events] + [""]

    out += ["## Processes", "", "| Process | RSS first | RSS last | min-max | trend | fds first-last | threads |",
            "|---|---|---|---|---|---|---|"]
    roles = sorted({role for r in rows for role in r.get("procs", {})})
    for role in roles:
        series = [(r["ts"], r["procs"][role]) for r in rows if role in r.get("procs", {})]
        rss = [s["rssMb"] for _, s in series]
        # Only the current process: a restart would read as a drop.
        pid = series[-1][1]["pid"]
        same = [(t, s["rssMb"]) for t, s in series if s["pid"] == pid]
        sl = slope_per_hour(same)
        trend = "-" if sl is None else f"{sl:+.1f} MB/h"
        out.append(f"| {role} | {rss[0]:.0f} MB | {rss[-1]:.0f} MB | {min(rss):.0f}-{max(rss):.0f} | {trend} | "
                   f"{series[0][1]['fds']}-{series[-1][1]['fds']} | {series[-1][1]['threads']} |")
    week = []
    for back in range(6, -1, -1):
        dd = d - timedelta(days=back)
        rr = read_day(dd) if back else rows
        if rr and (pr := rr[-1].get("procs")):
            week.append(f"{dd:%m-%d}: " + ", ".join(f"{k} {v['rssMb']:.0f}" for k, v in sorted(pr.items())))
    if len(week) > 1:
        out += ["", "Day-end RSS (MB), last 7 days:", ""] + [f"- {w}" for w in week]
    out.append("")

    out += browser_section(brows, d)
    out += ["## Disk", "",
            f"- tape {mb(rows[0].get('tapeBytes'))} -> {mb(last.get('tapeBytes'))}; logs "
            f"{mb(rows[0].get('logBytes'))} -> {mb(last.get('logBytes'))}; disk {last.get('diskFreePct', '?')}% free",
            ""]

    calls: dict[str, list] = {}
    for r in rows:
        for c in r.get("calls", []):
            calls.setdefault(c["path"], []).append(c)
    out += ["## Endpoints", "", "| Path | Calls | Failed | p50 | p95 | max |", "|---|---|---|---|---|---|"]
    for path, cs in sorted(calls.items()):
        ms = sorted(c["ms"] for c in cs)
        bad = sum(1 for c in cs if c["status"] != 200)
        out.append(f"| {path} | {len(cs)} | {bad or ''} | {ms[len(ms) // 2]} | "
                   f"{ms[min(len(ms) - 1, int(len(ms) * 0.95))]} | {ms[-1]} |")
    out.append("")

    logs: dict[str, dict] = {}
    for r in rows:
        for line in r.get("logLines", []):
            e = logs.setdefault(normalize(line)[:160], {"example": line[:240], "first": hm(r), "count": 0})
            e["count"] += 1
    if logs:
        out += ["## Log warnings", "", "| Times | First | Example |", "|---|---|---|"]
        for _, e in sorted(logs.items(), key=lambda kv: -kv[1]["count"])[:40]:
            out.append(f"| {e['count']} | {e['first']} | {e['example'].replace('|', '/')} |")
        out.append("")

    visited = [f"{hm(r)} {r['visited']}" for r in rows if r.get("visited")]
    if visited:
        out += ["## Visits", "", ", ".join(visited), ""]

    text = "\n".join(out)
    f = OUT / f"report-{d.isoformat()}.md"
    f.write_text(text, encoding="utf-8")
    if d == now_et().date():
        (OUT / "latest.md").write_text(text, encoding="utf-8")
    return f


def main(argv: list[str]) -> None:
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "run":
        run()
    elif cmd == "once":
        state = load_state()
        state.pop("logPos", None)       # don't move the service's place in the logs
        p = one_pass(0, state, everything=True)
        print(json.dumps({"et": p.t.isoformat(timespec="seconds"), "problems": p.problems,
                          "events": p.events, "calls": len(p.calls),
                          "failed": [c for c in p.calls if c["status"] != 200],
                          "procs": p.notes.get("procs"), "flowAgeS": p.notes.get("flowAgeS"),
                          "visited": p.notes.get("visited")}, indent=1))
    elif cmd == "report":
        d = date.fromisoformat(argv[2]) if len(argv) > 2 else now_et().date()
        print(write_report(d) or f"no samples for {d}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
