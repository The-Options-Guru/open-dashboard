"""What the page accepts from an indicator (web/js/indicators.js checkDef and
checkPlots): the description and the numbers that come back from the
sandbox, checked before anything is drawn. Run under Node with a stand-in
window; skipped without Node.

    python -m unittest discover -s tests -t .
"""

import json
import subprocess
import unittest

from tests.test_indicators import NODE, WEB

RUNNER = r"""
const fs = require("fs");
const job = JSON.parse(fs.readFileSync(0, "utf8"));
global.window = { addEventListener() {}, ODChart: { el() {} } };
new Function(fs.readFileSync(job.file, "utf8"))();
const I = window.ODIndicators;
const out = [];
for (const c of job.cases) {
  try {
    const def = I.checkDef(c.def);
    out.push({ def, got: c.out ? I.checkPlots(def, c.out, c.n) : null });
  } catch (e) { out.push({ error: e.message }); }
}
process.stdout.write(JSON.stringify(out));
"""

BASE = {"name": "T", "calc": "function", "plots": {"x": {"type": "line"}}}


def check(*cases):
    job = {"file": str(WEB / "js" / "indicators.js"), "cases": list(cases)}
    res = subprocess.run([NODE, "-e", RUNNER], input=json.dumps(job), capture_output=True,
                         text=True, timeout=30)
    if res.returncode:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


def case(def_=None, out=None, n=3, **plots):
    d = dict(BASE, **(def_ or {}))
    if plots:
        d["plots"] = plots
    return {"def": d, "out": out, "n": n}


@unittest.skipUnless(NODE, "Node isn't installed")
class Checks(unittest.TestCase):
    def test_a_description_is_cleaned(self):
        [r] = check(case({"name": "  Thing  ", "short": "", "overlay": False,
                          "inputs": {"n": {"type": "int", "default": 2.7, "min": 1, "max": 10}},
                          "levels": [30, "x", 70]}))
        d = r["def"]
        self.assertEqual((d["name"], d["short"], d["overlay"], d["levels"]), ("Thing", "Thing", False, [30, 70]))
        self.assertEqual(d["inputs"][0]["default"], 3)

    def test_an_anchor_input_is_a_bar_time_or_none(self):
        [r] = check(case({"inputs": {"at": {"type": "anchor", "label": "Anchor", "default": "noon"}}}))
        inp = r["def"]["inputs"][0]
        self.assertEqual((inp["type"], inp["default"]), ("anchor", None))

    def test_refused(self):
        for bad, why in ((case({"calc": "undefined"}), "calc"), (case({"name": ""}), "name"),
                         (case({"plots": {}}), "draws nothing"),
                         (case({"inputs": {"a": {"type": "colour"}}}), "type"),
                         (case({"fills": [{"from": "x", "to": "m"}]}, m={"type": "markers"}, x={"type": "line"}), "no line")):
            [r] = check(bad)
            self.assertIn(why, r.get("error", ""), bad)

    def test_pine_shapes_and_unknown_colours(self):
        [r] = check(case(a={"type": "markers", "shape": "triangleUp", "position": "nowhere"},
                         b={"type": "markers", "shape": "labeldown"},
                         c={"type": "line", "color": "red"}))
        a, b, c = r["def"]["plots"]
        self.assertEqual((a["shape"], a["position"]), ("arrowUp", "aboveBar"))
        self.assertEqual(b["shape"], "arrowDown")
        self.assertEqual(c["color"], "#2a78d6")

    def test_a_fill_to_an_undeclared_value_makes_it_a_hidden_line(self):
        [r] = check(case({"fills": [{"key": "cloud", "from": "x", "to": "mid", "opacity": 7}]},
                         out={"x": [1, 2, 3], "mid": [0, 1, 2], "colors": {"cloud": ["#ff0000", None, "rgba(1, 2, 3, 0.5)"]}},
                         x={"type": "line"}))
        self.assertEqual([p["key"] for p in r["got"]["plots"]], ["x"])        # mid isn't drawn
        self.assertEqual([p["key"] for p in r["got"]["edges"]], ["mid"])
        fill = r["got"]["fills"][0]
        self.assertEqual((fill["from"], fill["to"], fill["opacity"]), ("x", "mid", 1))
        self.assertEqual(fill["colors"], ["#ff0000", None, "rgba(1, 2, 3, 0.5)"])

    def test_values_markers_offsets_and_colours(self):
        [r] = check(case(out={"line": [1, "2", None, 4],
                              "m": [True, False, 0, 5], "bg": [None, 1, True, "x"],
                              "colors": {"line": ["#00ff00", "javascript:x", "url(x)", "#12345678"]}},
                         n=4,
                         line={"type": "line", "offset": -1}, m={"type": "markers"},
                         bg={"type": "background", "opacity": 0.3}))
        line, m, bg = r["got"]["plots"]
        self.assertEqual(line["values"], [None, None, 4, None])     # 1, "2"->null, null, 4 moved a bar earlier
        self.assertEqual(line["colors"], [None, None, "#12345678", None])
        self.assertEqual(m["values"], [1, None, None, 1])
        self.assertEqual((bg["values"], bg["opacity"]), ([None, 1, 1, None], 0.3))

    def test_a_short_or_missing_series_is_refused(self):
        r = check(case(out={"x": [1, 2]}), case(out={}), case(out={"x": [1, 2, 3], "colors": {"x": ["#000000"]}}))
        self.assertIn("2 values for 3 bars", r[0]["error"])
        self.assertIn("no x", r[1]["error"])
        self.assertIn("colors.x", r[2]["error"])


if __name__ == "__main__":
    unittest.main()
