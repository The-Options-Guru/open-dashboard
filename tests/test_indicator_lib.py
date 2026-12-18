"""The indicator helpers named after Pine Script's ta.* (web/js/indicator-lib.js),
run under Node and checked against the same math written out here, the way
TradingView documents each. Skipped without Node.

    python -m unittest discover -s tests -t .
"""

import json
import subprocess
import unittest

from tests.test_indicators import NODE, WEB, made_up_bars

RUNNER = r"""
const fs = require("fs");
const job = JSON.parse(fs.readFileSync(0, "utf8"));
const m = { exports: {} };
new Function("module", fs.readFileSync(job.lib, "utf8") + "\n;\nmodule.exports = ta;")(m);
const ta = m.exports, bars = job.bars;
const out = {};
for (const [k, expr] of Object.entries(job.exprs)) out[k] = eval(expr);
process.stdout.write(JSON.stringify(out));
"""


def js(bars, **exprs):
    job = {"lib": str(WEB / "js" / "indicator-lib.js"), "bars": bars, "exprs": exprs}
    res = subprocess.run([NODE, "-e", RUNNER], input=json.dumps(job), capture_output=True,
                         text=True, timeout=30)
    if res.returncode:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


def sma(xs, n):
    return [None if i < n - 1 else sum(xs[i - n + 1:i + 1]) / n for i in range(len(xs))]


def rma(xs, n):
    out, prev, seen = [], None, []
    for v in xs:
        if v is None:
            out.append(None)
            continue
        if prev is None:
            seen.append(v)
            prev = sum(seen) / n if len(seen) == n else None
            out.append(prev)
            continue
        prev = (v + (n - 1) * prev) / n
        out.append(prev)
    return out


def wma(xs, n):
    out = []
    for i in range(len(xs)):
        window = xs[i - n + 1:i + 1] if i >= n - 1 else []
        if len(window) < n or any(v is None for v in window):
            out.append(None)
        else:
            out.append(sum(v * (k + 1) for k, v in enumerate(window)) / (n * (n + 1) / 2))
    return out


def true_range(bars):
    return [b["h"] - b["l"] if i == 0 else
            max(b["h"] - b["l"], abs(b["h"] - bars[i - 1]["c"]), abs(b["l"] - bars[i - 1]["c"]))
            for i, b in enumerate(bars)]


@unittest.skipUnless(NODE, "Node isn't installed")
class PineHelpers(unittest.TestCase):
    def setUp(self):
        self.bars = made_up_bars(150)
        self.close = [b["c"] for b in self.bars]

    def assertSeries(self, got, want, places=8):
        self.assertEqual(len(got), len(want))
        for i, (g, w) in enumerate(zip(got, want)):
            if w is None:
                self.assertIsNone(g, f"bar {i}")
            else:
                self.assertIsNotNone(g, f"bar {i}")
                self.assertAlmostEqual(g, w, places=places, msg=f"bar {i}")

    def test_atr_is_wilders_average_of_true_range(self):
        got = js(self.bars, atr="ta.atr(bars, 14)")["atr"]
        self.assertSeries(got, rma(true_range(self.bars), 14))

    def test_rsi_matches_the_built_in(self):
        got = js(self.bars, a="ta.rsi(ta.source(bars, 'close'), 14)")["a"]
        from tests.test_indicators import run
        self.assertSeries(got, run("rsi.js", self.bars, length=14)["out"]["rsi"])

    def test_cci(self):
        hlc3 = [(b["h"] + b["l"] + b["c"]) / 3 for b in self.bars]
        got = js(self.bars, cci="ta.cci(ta.source(bars, 'hlc3'), 20)")["cci"]
        mean = sma(hlc3, 20)
        want = []
        for i, m in enumerate(mean):
            if m is None:
                want.append(None)
                continue
            dev = sum(abs(x - m) for x in hlc3[i - 19:i + 1]) / 20
            want.append((hlc3[i] - m) / (0.015 * dev))
        self.assertSeries(got, want)

    def test_stoch(self):
        got = js(self.bars, k="ta.stoch(ta.source(bars, 'close'), ta.source(bars, 'high'), ta.source(bars, 'low'), 14)")["k"]
        want = []
        for i in range(len(self.bars)):
            if i < 13:
                want.append(None)
                continue
            hh = max(b["h"] for b in self.bars[i - 13:i + 1])
            ll = min(b["l"] for b in self.bars[i - 13:i + 1])
            want.append(100 * (self.close[i] - ll) / (hh - ll))
        self.assertSeries(got, want)

    def test_vwma_hma_linreg_roc_mom_sum(self):
        vols = [b["v"] for b in self.bars]
        got = js(self.bars,
                 vwma="ta.vwma(ta.source(bars, 'close'), ta.source(bars, 'volume'), 10)",
                 hma="ta.hma(ta.source(bars, 'close'), 9)",
                 linreg="ta.linreg(ta.source(bars, 'close'), 20, 0)",
                 roc="ta.roc(ta.source(bars, 'close'), 5)",
                 mom="ta.mom(ta.source(bars, 'close'), 5)",
                 sum="ta.sum(ta.source(bars, 'close'), 4)")
        pv = sma([c * v for c, v in zip(self.close, vols)], 10)
        vv = sma(vols, 10)
        self.assertSeries(got["vwma"], [None if p is None else p / v for p, v in zip(pv, vv)])
        half, full = wma(self.close, 4), wma(self.close, 9)
        diff = [None if h is None or f is None else 2 * h - f for h, f in zip(half, full)]
        self.assertSeries(got["hma"], wma(diff, 3))
        want = []
        for i in range(len(self.close)):
            if i < 19:
                want.append(None)
                continue
            ys = self.close[i - 19:i + 1]
            xs = list(range(20))
            mx, my = sum(xs) / 20, sum(ys) / 20
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
            want.append(my + slope * (19 - mx))
        self.assertSeries(got["linreg"], want)
        self.assertSeries(got["roc"], [None if i < 5 else 100 * (self.close[i] - self.close[i - 5]) / self.close[i - 5]
                                       for i in range(len(self.close))])
        self.assertSeries(got["mom"], [None if i < 5 else self.close[i] - self.close[i - 5]
                                       for i in range(len(self.close))])
        self.assertSeries(got["sum"], [None if i < 3 else sum(self.close[i - 3:i + 1]) for i in range(len(self.close))])

    def test_crosses_and_conditions(self):
        a = [1, 3, 2, 5, 4, 6, 2, 8, 8, 1]
        got = js([], over="ta.crossover(%s, 4)" % a, under="ta.crossunder(%s, 4)" % a,
                 both="ta.cross(%s, [0,0,0,0,0,0,0,0,9,9])" % a,
                 since="ta.barssince(ta.crossover(%s, 4))" % a,
                 when="ta.valuewhen(ta.crossover(%s, 4), %s, 1)" % (a, list(range(10))),
                 rising="ta.rising(%s, 2)" % a, falling="ta.falling(%s, 1)" % a)
        self.assertEqual([i for i, v in enumerate(got["over"]) if v], [3, 5, 7])   # 4 to 5 counts; 4 itself doesn't
        self.assertEqual([i for i, v in enumerate(got["under"]) if v], [6, 9])
        self.assertEqual([i for i, v in enumerate(got["both"]) if v], [8])
        self.assertEqual(got["since"], [None, None, None, 0, 1, 0, 1, 0, 1, 2])
        self.assertEqual(got["when"], [None, None, None, None, None, 3, 3, 5, 5, 5])
        self.assertEqual([i for i, v in enumerate(got["rising"]) if v], [3, 5, 7])
        self.assertEqual([i for i, v in enumerate(got["falling"]) if v], [2, 4, 6, 9])

    def test_pivots_are_reported_once_confirmed(self):
        xs = [1, 3, 2, 5, 4, 6, 2, 8, 8, 1, 0]
        got = js([], hi="ta.pivothigh(%s, 1, 1)" % xs, lo="ta.pivotlow(%s, 2, 2)" % xs)
        # 3 at bar 1 (known at bar 2), 5 at 3, 6 at 5, and the first of the two 8s.
        self.assertEqual(got["hi"], [None, None, 3, None, 5, None, 6, None, 8, None, None])
        self.assertEqual(got["lo"], [None, None, None, None, None, None, None, None, 2, None, None])

    def test_supertrend_follows_pines_rules(self):
        got = js(self.bars, st="ta.supertrend(bars, 3, 10)")["st"]
        atr = rma(true_range(self.bars), 10)
        line, direction = [None] * len(self.bars), [None] * len(self.bars)
        upper = lower = None
        for i, b in enumerate(self.bars):
            if atr[i] is None:
                continue
            src = (b["h"] + b["l"]) / 2
            up, lo = src + 3 * atr[i], src - 3 * atr[i]
            prev_close = self.bars[i - 1]["c"]
            prev_upper, prev_lower = upper or 0.0, lower or 0.0   # Pine's nz()
            lower = lo if lo > prev_lower or prev_close < prev_lower else prev_lower
            upper = up if up < prev_upper or prev_close > prev_upper else prev_upper
            if atr[i - 1] is None:
                d = 1
            elif line[i - 1] == prev_upper:
                d = -1 if b["c"] > upper else 1
            else:
                d = 1 if b["c"] < lower else -1
            direction[i], line[i] = d, lower if d == -1 else upper
        self.assertSeries(got["line"], line)
        self.assertEqual(got["direction"], direction)
        self.assertEqual(set(d for d in got["direction"] if d is not None), {1, -1})   # it turns

    def test_nz_and_change(self):
        got = js([], nz="ta.nz([null, 2, NaN, 4])", nz5="ta.nz([null, 1], 5)",
                 ch="ta.change([1, 4, 9, 16], 2)")
        self.assertEqual(got["nz"], [0, 2, 0, 4])
        self.assertEqual(got["nz5"], [5, 1])
        self.assertEqual(got["ch"], [None, None, 8, 12])


if __name__ == "__main__":
    unittest.main()
