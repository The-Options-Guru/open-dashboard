"""The built-in indicators (web/indicators/), run under Node the way the
page's sandbox runs them (web/js/indicator-lib.js in front of their code),
checked against the same math written out here in Python. Skipped without
Node, which the app itself never needs.

These check the code does the math it says; "verified" in
web/indicators/index.json is for checking the values against another
platform's on real bars, which a person does.

    python -m unittest discover -s tests -t .
"""

import json
import math
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
NODE = shutil.which("node")

RUNNER = r"""
const fs = require("fs");
const job = JSON.parse(fs.readFileSync(0, "utf8"));
const src = fs.readFileSync(job.lib, "utf8") + "\n;\n" + fs.readFileSync(job.file, "utf8") +
  "\n;\nmodule.exports = { def: defined, ta: ta };";
const m = { exports: {} };
new Function("module", src)(m);
const def = m.exports.def;
const input = {};
for (const [k, v] of Object.entries(def.inputs || {})) input[k] = k in job.input ? job.input[k] : v.default;
process.stdout.write(JSON.stringify({ name: def.name, overlay: def.overlay !== false,
  plots: Object.keys(def.plots), out: def.calc(job.bars, input, m.exports.ta) }));
"""


def made_up_bars(n=120, days=3):
    """A wandering made-up series over a few sessions, with volume."""
    out, price = [], 100.0
    per_day = n // days
    for i in range(n):
        day, k = divmod(i, per_day)
        minute = 9 * 60 + 30 + 5 * k
        step = math.sin(i / 3.0) * 0.8 + math.cos(i / 7.0) * 0.5
        o = price
        c = round(price + step, 4)
        h = round(max(o, c) + 0.3 + (i % 4) * 0.1, 4)
        lo = round(min(o, c) - 0.25 - (i % 3) * 0.1, 4)
        out.append({"t": f"2030-01-{2 + day:02d}T{minute // 60:02d}:{minute % 60:02d}:00",
                    "o": o, "h": h, "l": lo, "c": c, "v": 1000 + (i * 37) % 500})
        price = c
    return out


def run(file, bars, **input):
    job = {"lib": str(WEB / "js" / "indicator-lib.js"), "file": str(WEB / "indicators" / file),
           "bars": bars, "input": input}
    res = subprocess.run([NODE, "-e", RUNNER], input=json.dumps(job), capture_output=True,
                         text=True, timeout=30)
    if res.returncode:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


# -- the same math, written out ------------------------------------------------

def sma(xs, n):
    return [None if i < n - 1 else sum(xs[i - n + 1:i + 1]) / n for i in range(len(xs))]


def smoothed(xs, n, alpha):
    """Seeded with the first n values' average, then alpha-weighted; values
    before the first n non-null are null (they're skipped, not zero)."""
    out, prev, seen = [], None, []
    for v in xs:
        if v is None:
            out.append(None)
            continue
        if prev is None:
            seen.append(v)
            if len(seen) == n:
                prev = sum(seen) / n
                out.append(prev)
            else:
                out.append(None)
            continue
        prev = alpha * v + (1 - alpha) * prev
        out.append(prev)
    return out


def ema(xs, n):
    return smoothed(xs, n, 2 / (n + 1))


def close(bars):
    return [b["c"] for b in bars]


@unittest.skipUnless(NODE, "Node isn't installed")
class BuiltIns(unittest.TestCase):
    def assertSeries(self, got, want, places=9):
        self.assertEqual(len(got), len(want))
        for i, (g, w) in enumerate(zip(got, want)):
            if w is None:
                self.assertIsNone(g, f"bar {i}")
            else:
                self.assertIsNotNone(g, f"bar {i}")
                self.assertAlmostEqual(g, w, places=places, msg=f"bar {i}")

    def setUp(self):
        self.bars = made_up_bars()

    def test_index_lists_every_file_once(self):
        index = json.loads((WEB / "indicators" / "index.json").read_text(encoding="utf-8"))["indicators"]
        ids = [e["id"] for e in index]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(i.startswith("od.") for i in ids))
        files = {p.name for p in (WEB / "indicators").glob("*.js")}
        self.assertEqual({e["file"] for e in index}, files)

    def test_sma(self):
        got = run("sma.js", self.bars, length=10)
        self.assertSeries(got["out"]["sma"], sma(close(self.bars), 10))

    def test_sma_of_another_source(self):
        hl2 = [(b["h"] + b["l"]) / 2 for b in self.bars]
        self.assertSeries(run("sma.js", self.bars, length=5, source="hl2")["out"]["sma"], sma(hl2, 5))

    def test_ema(self):
        got = run("ema.js", self.bars, length=9)
        want = ema(close(self.bars), 9)
        self.assertSeries(got["out"]["ema"], want)
        # Seeded with the simple average of the first 9.
        self.assertAlmostEqual(got["out"]["ema"][8], sum(close(self.bars)[:9]) / 9)

    def test_vwap_starts_over_each_session(self):
        got = run("vwap.js", self.bars)["out"]["vwap"]
        want, pv, vol, day = [], 0.0, 0.0, None
        for b in self.bars:
            if b["t"][:10] != day:
                pv, vol, day = 0.0, 0.0, b["t"][:10]
            pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
            vol += b["v"]
            want.append(pv / vol)
        self.assertSeries(got, want)
        first = self.bars[40]   # a session's first bar: its own typical price
        self.assertEqual(first["t"][11:16], "09:30")
        self.assertAlmostEqual(got[40], (first["h"] + first["l"] + first["c"]) / 3)

    def test_vwap_from_9_30_is_regular_hours_only(self):
        # A future's hourly bars, Sunday 18:00 to Tuesday 17:00 ET: the
        # session open starts over at 18:00, "9:30 ET" at each day's first bar
        # from 09:30 and is blank outside 09:30-16:00.
        bars, t = [], 0
        for day, hours in (("2030-01-06", range(18, 24)), ("2030-01-07", range(0, 24)),
                           ("2030-01-08", range(0, 18))):
            for h in hours:
                for m in (0, 30):
                    t += 1
                    c = 100 + math.sin(t / 4)
                    bars.append({"t": f"{day}T{h:02d}:{m:02d}:00", "o": c, "h": c + 0.5, "l": c - 0.5,
                                 "c": c, "v": 100 + t % 7 * 10})
        got = run("vwap.js", bars, start="9:30 ET")["out"]["vwap"]
        want, pv, vol, day = [], 0.0, 0.0, None
        for b in bars:
            hm = b["t"][11:16]
            if not "09:30" <= hm < "16:00":
                want.append(None)
                continue
            if b["t"][:10] != day:
                pv, vol, day = 0.0, 0.0, b["t"][:10]
            pv += b["c"] * b["v"]   # typical price: (c + 0.5 + c - 0.5 + c) / 3
            vol += b["v"]
            want.append(pv / vol)
        self.assertSeries(got, want)
        first = next(i for i, b in enumerate(bars) if b["t"] == "2030-01-08T09:30:00")
        self.assertAlmostEqual(got[first], bars[first]["c"])   # starts over at 9:30
        # The default still starts over at the session open, 18:00 the evening before.
        default = run("vwap.js", bars)["out"]["vwap"]
        evening = next(i for i, b in enumerate(bars) if b["t"] == "2030-01-07T18:00:00")
        self.assertAlmostEqual(default[evening], bars[evening]["c"])
        self.assertIsNotNone(default[evening - 1])

    def test_vwap_from_9_30_on_daily_bars_is_each_day(self):
        daily = [dict(b, t=b["t"][:10] + "T00:00:00") for b in self.bars[::40]]
        self.assertEqual(run("vwap.js", daily, start="9:30 ET")["out"]["vwap"],
                         run("vwap.js", daily)["out"]["vwap"])

    def test_vwap_is_blank_without_volume(self):
        bars = [dict(b, v=0) for b in self.bars]
        self.assertTrue(all(v is None for v in run("vwap.js", bars)["out"]["vwap"]))

    def test_bollinger_uses_population_deviation(self):
        got = run("bollinger.js", self.bars, length=20, mult=2)["out"]
        xs, mid = close(self.bars), sma(close(self.bars), 20)
        for i in range(len(xs)):
            if mid[i] is None:
                self.assertIsNone(got["upper"][i])
                continue
            window = xs[i - 19:i + 1]
            dev = math.sqrt(sum((x - mid[i]) ** 2 for x in window) / 20)
            self.assertAlmostEqual(got["mid"][i], mid[i])
            self.assertAlmostEqual(got["upper"][i], mid[i] + 2 * dev)
            self.assertAlmostEqual(got["lower"][i], mid[i] - 2 * dev)

    def test_rsi_is_wilders(self):
        got = run("rsi.js", self.bars, length=14)
        self.assertFalse(got["overlay"])
        xs = close(self.bars)
        ch = [None] + [xs[i] - xs[i - 1] for i in range(1, len(xs))]
        up = smoothed([None if d is None else max(d, 0) for d in ch], 14, 1 / 14)
        down = smoothed([None if d is None else max(-d, 0) for d in ch], 14, 1 / 14)
        want = [None if u is None else 100.0 if d == 0 else 100 - 100 / (1 + u / d) for u, d in zip(up, down)]
        self.assertSeries(got["out"]["rsi"], want)
        self.assertIsNone(got["out"]["rsi"][13])      # 14 changes need 15 bars
        self.assertIsNotNone(got["out"]["rsi"][14])
        self.assertTrue(all(0 <= v <= 100 for v in got["out"]["rsi"] if v is not None))

    def test_rsi_of_a_steady_climb_is_100(self):
        bars = [dict(b, c=100 + i) for i, b in enumerate(self.bars)]
        self.assertEqual(run("rsi.js", bars, length=14)["out"]["rsi"][-1], 100)

    def test_macd(self):
        got = run("macd.js", self.bars)["out"]
        xs = close(self.bars)
        fast, slow = ema(xs, 12), ema(xs, 26)
        macd = [None if f is None or s is None else f - s for f, s in zip(fast, slow)]
        signal = ema(macd, 9)
        hist = [None if m is None or s is None else m - s for m, s in zip(macd, signal)]
        self.assertSeries(got["macd"], macd)
        self.assertSeries(got["signal"], signal)
        self.assertSeries(got["hist"], hist)
        self.assertIsNotNone(got["macd"][25])
        self.assertIsNone(got["signal"][32])           # 9 MACD values from bar 25: bar 33
        self.assertIsNotNone(got["signal"][33])

    # -- anchored VWAP (avwap.js) ------------------------------------------------

    def avwap_from(self, bars, start, px=lambda b: (b["h"] + b["l"] + b["c"]) / 3):
        want, pv, vol = [], 0.0, 0.0
        for i, b in enumerate(bars):
            if i < start:
                want.append(None)
                continue
            pv += px(b) * b["v"]
            vol += b["v"]
            want.append(pv / vol)
        return want

    def test_avwap_from_a_clicked_bar(self):
        at = self.bars[50]["t"]
        got = run("avwap.js", self.bars, anchor=at)["out"]
        self.assertSeries(got["vwap"], self.avwap_from(self.bars, 50))
        self.assertEqual([i for i, m in enumerate(got["mark"]) if m], [50])
        self.assertTrue(all(v is None for v in got["up1"]))   # bands off by default

    def test_a_clicked_time_inside_a_bar_anchors_that_bar(self):
        # 10:37 on a 5-minute chart is the 10:35 bar: the anchor holds on any timeframe.
        t = self.bars[13]["t"]
        self.assertEqual(t[11:16], "10:35")
        got = run("avwap.js", self.bars, anchor=t[:14] + "37:00")["out"]["vwap"]
        self.assertSeries(got, self.avwap_from(self.bars, 13))

    def test_avwap_without_an_anchor_or_before_the_bars_draws_nothing(self):
        for anchor in (None, "2029-12-31T09:30:00"):
            got = run("avwap.js", self.bars, anchor=anchor)["out"]
            self.assertTrue(all(v is None for v in got["vwap"]), anchor)

    def test_avwap_bands_are_volume_weighted_deviations(self):
        at = self.bars[30]["t"]
        got = run("avwap.js", self.bars, anchor=at, bands=True, band1=1, band2=2.5)["out"]
        pv = pv2 = vol = 0.0
        for i, b in enumerate(self.bars[30:], start=30):
            p = (b["h"] + b["l"] + b["c"]) / 3
            pv += p * b["v"]; pv2 += p * p * b["v"]; vol += b["v"]
            mean = pv / vol
            sd = math.sqrt(max(0.0, pv2 / vol - mean * mean))
            self.assertAlmostEqual(got["up1"][i], mean + sd, places=6)
            self.assertAlmostEqual(got["dn2"][i], mean - 2.5 * sd, places=6)

    def test_avwap_from_the_highest_high_and_bars_ago(self):
        n = len(self.bars)
        top = max(range(n - 40, n), key=lambda i: (self.bars[i]["h"], i))
        got = run("avwap.js", self.bars, mode="Highest high", length=40)["out"]["vwap"]
        self.assertSeries(got, self.avwap_from(self.bars, top))
        got = run("avwap.js", self.bars, mode="Bars ago", length=10)["out"]["vwap"]
        self.assertSeries(got, self.avwap_from(self.bars, n - 1 - 10))

    def test_avwap_each_session_matches_the_session_vwap(self):
        got = run("avwap.js", self.bars, mode="Session")["out"]["vwap"]
        self.assertSeries(got, run("vwap.js", self.bars)["out"]["vwap"])

    def test_avwap_each_week(self):
        # Wed 2030-01-02, Thu 01-03, then (moved from Friday) Mon 01-07: a new week.
        bars = [dict(b, t=b["t"].replace("2030-01-04", "2030-01-07")) for b in self.bars]
        got = run("avwap.js", bars, mode="Week")["out"]["vwap"]
        monday = next(i for i, b in enumerate(bars) if b["t"].startswith("2030-01-07"))
        self.assertSeries(got[:monday], self.avwap_from(bars[:monday], 0))
        self.assertSeries(got[monday:], self.avwap_from(bars[monday:], 0))

    def test_a_futures_session_starts_at_six_in_the_evening(self):
        # /ES-like hourly bars from Monday 16:00 to Tuesday 12:00, with the
        # 17:00 break: Tuesday's session starts at Monday 18:00, not midnight.
        bars, price = [], 5000.0
        for t in ["2030-01-07T15:00:00", "2030-01-07T16:00:00", "2030-01-07T18:00:00",
                  "2030-01-07T22:00:00", "2030-01-08T00:00:00", "2030-01-08T03:00:00",
                  "2030-01-08T09:00:00", "2030-01-08T12:00:00"]:
            bars.append({"t": t, "o": price, "h": price + 2, "l": price - 2, "c": price + 1, "v": 100})
            price += 3
        got = run("vwap.js", bars)["out"]["vwap"]
        self.assertSeries(got[:2], self.avwap_from(bars[:2], 0))
        self.assertSeries(got[2:], self.avwap_from(bars[2:], 0))   # one session from 18:00 on

    def test_every_built_in_describes_itself(self):
        for p in sorted((WEB / "indicators").glob("*.js")):
            got = run(p.name, self.bars)
            self.assertTrue(got["name"], p.name)
            self.assertEqual(sorted(got["out"]), sorted(got["plots"]), p.name)
            for key in got["plots"]:
                self.assertEqual(len(got["out"][key]), len(self.bars), f"{p.name} {key}")


if __name__ == "__main__":
    unittest.main()
