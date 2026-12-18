"""The walker's layer 2: the dashboard in a headless browser, the way a member
who never closes it uses it. Runs beside walker.py (layer 1), whose daily
report includes what this finds.

    venv/bin/python walker_browser.py run     # forever (its systemd user service)
    venv/bin/python walker_browser.py tour    # one fresh tour, printed, nothing written

Two pages:

- The resident page is opened once and kept open for as long as the service
  runs, like the app's own window. Every SAMPLE_S its memory (JS heap, DOM
  nodes, event listeners) is read, so a leak shows as a line that only goes
  up; and its polling, page errors and the day on its expiration list are
  checked. Every CYCLE_S it clicks through every tab and moves on to the
  next watched symbol, as someone who leaves it open still does. Cycles
  and tours alternate 15 min apart: on 2026-11-06, run close together and
  on top of the GEX background readings and the app window, they tripped
  tastytrade's rate limit (429).
- A tour every TOUR_S opens a fresh page, clicks every tab, waits for it to
  settle and notes console errors, failed requests, "Couldn't load" messages
  and blank panels, with a screenshot of each tab (screenshots/latest/; a
  tab with a problem is also kept under screenshots/DAY/).

Read-only like layer 1: every request other than GET, HEAD or OPTIONS is
blocked in the browser before it leaves, so nothing the page does can save
settings, change the recorder or start an AI call. Blocked writes are
counted, not treated as problems. The browser's profile is its own, apart
from the app window's.

Needs Playwright (pip install playwright; playwright install
chromium-headless-shell) in the walker's own venv, not the app's.
"""

import json
import re
import shutil
import sys
import time
import traceback
import urllib.request
from datetime import timedelta

from playwright.sync_api import Error as PWError, sync_playwright

from walker import BASE, OUT, normalize, now_et, session_day

SAMPLE_S = 300
CYCLE_S = 30 * 60         # each one opens every tab: GEX and Chain fetch chains
TOUR_S = 30 * 60          # 15 min after each cycle, so the two never stack (see run())
SETTLE_MS = 4000            # after a tab is shown, before it is judged
QUIET_MS = 10_000           # longest wait for its requests to finish
VIEWPORT = {"width": 1366, "height": 768}    # Mint's screen: members' narrow layout
KEEP_SCREENSHOT_DAYS = 7
SAFE = {"GET", "HEAD", "OPTIONS"}
# Answers the page expects and handles: the installed app has no source test
# (server/app.py), so the Recorder tab's /testing is a 404 that hides it.
EXPECTED = {(404, "/api/m/recorder/testing")}
FAILING = re.compile(r"couldn't|can't|could not|cannot|failed|error|unavailable|not connected", re.I)

# What a panel says on screen: status lines, notices and messages. A visible
# one that reads like a failure is a problem.
MESSAGES = """
(panel) => [...panel.querySelectorAll(
    '[class*="status"], [class*="message"], [class*="notice"], [class*="error"]')]
  .filter(e => e.offsetParent !== null && e.innerText.trim())
  .map(e => e.innerText.trim().slice(0, 200))
"""
SHAPE = """
(panel) => ({
  text: panel.innerText.trim().length,
  drawn: [...panel.querySelectorAll('canvas, svg')]
           .filter(c => c.getBoundingClientRect().width > 50).length,
  rows: panel.querySelectorAll('tr, li').length,
})
"""


class Watch:
    """A page's console errors, page errors and failed requests since last read."""

    def __init__(self, page, blocked: list):
        self.page, self.blocked = page, blocked
        self.console, self.errors, self.failed, self.api = [], [], [], 0
        self.expected = 0       # those answers' "Failed to load resource" console lines to skip
        self.crashed = False
        page.on("console", self._console)
        page.on("pageerror", lambda e: self.errors.append(str(e)[:300]))
        page.on("requestfailed", self._failed)
        page.on("response", self._response)
        page.on("crash", lambda *_: setattr(self, "crashed", True))

    def _console(self, msg):
        if msg.type != "error":
            return
        # A write the walker blocked shows up as a failed load: not the page's fault.
        if "ERR_FAILED" in msg.text and self.blocked:
            return
        if self.expected and "status of 404" in msg.text:
            self.expected -= 1
            return
        self.console.append(msg.text[:300])

    def _failed(self, req):
        if req.method not in SAFE:
            return
        self.failed.append(f"{req.method} {path(req.url)}: {req.failure}")

    def _response(self, res):
        if "/api/" in res.url:
            self.api += 1
        if res.status >= 400 and res.request.method in SAFE:
            if (res.status, path(res.url)) in EXPECTED:
                self.expected += 1
            else:
                self.failed.append(f"{res.status} {path(res.url)}")

    def take(self) -> dict:
        out = {"console": self.console, "pageErrors": self.errors, "failed": self.failed, "api": self.api}
        self.console, self.errors, self.failed, self.api = [], [], [], 0
        return out


def path(url: str) -> str:
    return url.replace(BASE, "").split("?")[0]


def new_page(browser, blocked: list):
    ctx = browser.new_context(viewport=VIEWPORT, timezone_id="America/New_York")

    def guard(route, request):
        if request.method in SAFE:
            route.continue_()
        else:
            blocked.append(f"{request.method} {path(request.url)}")
            route.abort()
    ctx.route("**/*", guard)
    page = ctx.new_page()
    watch = Watch(page, blocked)
    page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_selector("#tabs .tab", timeout=60_000)
    return ctx, page, watch


def tab_names(page) -> list[str]:
    return [t.get_attribute("id")[4:] for t in page.query_selector_all("#tabs .tab")]


def show(page, name: str) -> int | None:
    """Click a tab; how long until its requests went quiet (ms), None when
    they never did within QUIET_MS (a tab that keeps polling)."""
    start = time.monotonic()
    page.click(f"#tab-{name}")
    try:
        page.wait_for_load_state("networkidle", timeout=QUIET_MS)
        ms = int((time.monotonic() - start) * 1000)
    except PWError:
        ms = None
    page.wait_for_timeout(SETTLE_MS)
    return ms


def judge_tab(page, name: str, seen: dict, problems: dict) -> dict:
    panel = page.query_selector("#panels > :not([hidden])") or page.query_selector("#panels")
    shape = panel.evaluate(SHAPE)
    msgs = [m for m in panel.evaluate(MESSAGES) if FAILING.search(m)]
    sel = page.inner_text("#selectionStatus").strip()
    if sel and FAILING.search(sel):
        msgs.append(f"selection bar: {sel[:200]}")
    for m in msgs:
        problems.setdefault(f"tab:{name}:msg:{normalize(m)[:80]}", f"{name} tab says: {m}")
    if shape["text"] < 20 and not shape["drawn"]:
        problems.setdefault(f"tab:{name}:blank", f"{name} tab looks blank")
    for kind in ("pageErrors", "console"):
        for e in seen[kind]:
            problems.setdefault(f"tab:{name}:{kind}:{normalize(e)[:80]}", f"{name} tab {kind}: {e}")
    for f in seen["failed"]:
        problems.setdefault(f"tab:{name}:failed:{normalize(f)[:80]}", f"{name} tab request {f}")
    return {**shape, "messages": msgs, **{k: seen[k] for k in ("console", "pageErrors", "failed")}}


def tour(browser, shots: bool = True) -> dict:
    """A fresh page through every tab."""
    t = now_et()
    blocked: list = []
    problems: dict = {}
    tabs: dict = {}
    ctx, page, watch = new_page(browser, blocked)
    try:
        page.wait_for_timeout(SETTLE_MS)
        latest = OUT / "screenshots/latest"
        latest.mkdir(parents=True, exist_ok=True)
        for name in tab_names(page):
            try:
                ms = show(page, name)
            except PWError as e:
                problems[f"tab:{name}:click"] = f"{name} tab: couldn't open ({str(e)[:150]})"
                continue
            before = len(problems)
            tabs[name] = {"ms": ms, **judge_tab(page, name, watch.take(), problems)}
            if shots:
                shot = latest / f"{name}.png"
                page.screenshot(path=str(shot))
                if len(problems) > before:
                    keep = OUT / f"screenshots/{t.date().isoformat()}"
                    keep.mkdir(parents=True, exist_ok=True)
                    shutil.copy(shot, keep / f"{t:%H%M}-{name}.png")
    finally:
        ctx.close()
    return {"ts": int(t.timestamp()), "et": t.isoformat(timespec="seconds"), "kind": "tour",
            "problems": problems, "events": [], "tabs": tabs, "blocked": sorted(set(blocked))}


class Resident:
    """The page that never closes."""

    def __init__(self, browser):
        self.blocked: list = []
        self.ctx, self.page, self.watch = new_page(browser, self.blocked)
        self.cdp = self.ctx.new_cdp_session(self.page)
        self.cdp.send("Performance.enable")
        self.opened = time.time()
        self.cycles = 0

    def metrics(self) -> dict:
        m = {x["name"]: x["value"] for x in self.cdp.send("Performance.getMetrics")["metrics"]}
        return {"heapMb": round(m.get("JSHeapUsedSize", 0) / 1e6, 1), "nodes": int(m.get("Nodes", 0)),
                "listeners": int(m.get("JSEventListeners", 0)), "documents": int(m.get("Documents", 0))}

    def cycle(self, symbols: list[str]) -> None:
        """Every tab, then the next watched symbol: someone who leaves it open."""
        for name in tab_names(self.page):
            show(self.page, name)
        self.page.click("#tab-gex")
        if symbols:
            sym = symbols[self.cycles % len(symbols)]
            self.page.fill("#symbolInput", sym)
            self.page.press("#symbolInput", "Enter")
            self.page.wait_for_timeout(SETTLE_MS)
        self.cycles += 1

    def sample(self) -> dict:
        t = now_et()
        problems: dict = {}
        seen = self.watch.take()
        if self.watch.crashed:
            problems["resident:crashed"] = "the resident page crashed"
        for e in seen["pageErrors"]:
            problems.setdefault(f"resident:pageError:{normalize(e)[:80]}", f"resident page error: {e}")
        for e in seen["console"]:
            problems.setdefault(f"resident:console:{normalize(e)[:80]}", f"resident console: {e}")
        for f in seen["failed"]:
            problems.setdefault(f"resident:failed:{normalize(f)[:80]}", f"resident request {f}")
        if seen["api"] == 0:
            problems["resident:quiet"] = "the resident page made no API request in the last pass (polling stopped?)"
        sym = self.page.input_value("#symbolInput").strip()
        exps = self.page.eval_on_selector_all("#expirationSelect option", "o => o.map(x => x.value)")
        # Against the session's day (stocks roll at the 09:30 open), with ten
        # minutes for the page's own day check to notice.
        day = session_day(t - timedelta(minutes=10), sym)
        dated = sorted(e for e in exps if re.fullmatch(r"\d{4}-\d\d-\d\d", e))
        if dated and dated[0] < day:
            problems["resident:old-day"] = (f"the never-closed page still lists {dated[0]} first for {sym} "
                                            f"(session {day})")
        sel = self.page.inner_text("#selectionStatus").strip()
        if sel and FAILING.search(sel):
            problems[f"resident:selection:{normalize(sel)[:80]}"] = f"resident selection bar: {sel[:200]}"
        return {"ts": int(t.timestamp()), "et": t.isoformat(timespec="seconds"), "kind": "sample",
                "problems": problems, "events": [], "resident": {**self.metrics(), "api": seen["api"],
                "openH": round((time.time() - self.opened) / 3600, 2), "symbol": sym,
                "cycles": self.cycles}, "blocked": sorted(set(self.blocked))}


def write(row: dict) -> None:
    day = row["et"][:10]
    with open(OUT / f"browser-{day}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")


def watched_symbols() -> list[str]:
    try:
        with urllib.request.urlopen(BASE + "/api/m/gex/watch", timeout=10) as r:
            return [c["symbol"] for c in json.load(r).get("combos", []) if c.get("active")]
    except (OSError, ValueError):
        return []


def prune_screenshots() -> None:
    cutoff = time.time() - KEEP_SCREENSHOT_DAYS * 86400
    for d in (OUT / "screenshots").glob("20??-??-??"):
        if d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def run() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"browser walker: {BASE}, writing to {OUT}", flush=True)
    with sync_playwright() as pw:
        while True:         # a browser that died is started again, and that is noted
            browser = pw.chromium.launch(args=["--enable-precise-memory-info"])
            resident = None
            try:
                resident = Resident(browser)
                write({**_now(), "kind": "event", "problems": {}, "events": ["resident page opened"]})
                # A tour now, a cycle 15 min later, then each every 30 min, never together.
                last_tour, last_cycle = 0.0, time.time() - CYCLE_S / 2
                while browser.is_connected():
                    if time.time() - last_tour >= TOUR_S:
                        r = tour(browser)
                        write(r)
                        last_tour = time.time()
                        prune_screenshots()
                        print(f"{r['et'][11:16]} tour: {len(r['tabs'])} tabs, {len(r['problems'])} problems",
                              flush=True)
                    resident.page.wait_for_timeout(SAMPLE_S * 1000)   # lets the page's events through
                    row = resident.sample()
                    write(row)
                    print(f"{row['et'][11:16]} resident {row['resident']}, {len(row['problems'])} problems",
                          flush=True)
                    if resident.watch.crashed:
                        break
                    if time.time() - last_cycle >= CYCLE_S:
                        resident.cycle(watched_symbols())
                        last_cycle = time.time()
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                write({**_now(), "kind": "event",
                       "problems": {"browser:crash": f"browser walker crashed: {type(e).__name__}: {str(e)[:200]}"},
                       "events": ["browser walker restarting its browser"]})
                time.sleep(60)
            finally:
                try:
                    browser.close()
                except PWError:
                    pass


def _now() -> dict:
    t = now_et()
    return {"ts": int(t.timestamp()), "et": t.isoformat(timespec="seconds")}


def main(argv: list[str]) -> None:
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "run":
        run()
    elif cmd == "tour":
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--enable-precise-memory-info"])
            r = tour(browser, shots="--shots" in argv)
            res = Resident(browser)
            res.page.wait_for_timeout(15_000)
            r["resident"] = res.sample()
            browser.close()
        print(json.dumps(r, indent=1)[:12000])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
