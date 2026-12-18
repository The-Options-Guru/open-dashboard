// Runs one converted indicator the way the page does and evaluates its
// checks (tests/pine_samples/run.py hands the job in on stdin).
//
//   {lib, indicators, code, bars, checks: {name: expression}}  ->  {name: true|false|"error ..."}
//
// The code runs here under Node, not in the page's sandbox: these are the
// samples' own conversions, read before they're run.

const fs = require("fs");
const job = JSON.parse(fs.readFileSync(0, "utf8"));

// The page's own checks (web/js/indicators.js), with a stand-in window.
global.window = { addEventListener() {}, ODChart: { el() {} } };
new Function(fs.readFileSync(job.indicators, "utf8"))();
const I = window.ODIndicators;

const m = { exports: {} };
new Function("module", fs.readFileSync(job.lib, "utf8") + "\n;\n" + job.code +
             "\n;\nmodule.exports = { defined: defined, ta: ta };")(m);
const { defined, ta } = m.exports;
const bars = job.bars;

const result = {};
let def, got;
try {
  const described = JSON.parse(JSON.stringify(Object.assign({}, defined, { calc: typeof defined.calc })));
  def = I.checkDef(described);
  const out = defined.calc(bars, I.inputsOf(def, {}), ta);
  got = I.checkPlots(def, out, bars.length);
} catch (e) {
  result["runs"] = "error " + e.message;
  process.stdout.write(JSON.stringify(result));
  process.exit(0);
}
result["runs"] = true;

const close = ta.source(bars, "close"), high = ta.source(bars, "high"), low = ta.source(bars, "low");
const code = job.code;
const lines = got.plots.concat(got.edges).filter(p => p.type !== "markers" && p.type !== "background");
function plotsOf(type) { return got.plots.filter(p => p.type === type); }
function onAt(p) { return p.values.flatMap((v, i) => v ? [i] : []); }
function matches(series) {
  const at = series.flatMap((v, i) => v === null || !isFinite(v) ? [] : [i]);
  if (!at.length) return false;
  return lines.some(p => {
    const same = at.filter(i => p.values[i] !== null && Math.abs(p.values[i] - series[i]) <= 1e-6 * Math.max(1, Math.abs(series[i])));
    return same.length >= 0.95 * at.length;
  }) || (() => {
    // Split across plots (an up line and a down line): each bar on one of them.
    const same = at.filter(i => lines.some(p => p.values[i] !== null &&
      Math.abs(p.values[i] - series[i]) <= 1e-6 * Math.max(1, Math.abs(series[i]))));
    return same.length >= 0.95 * at.length;
  })();
}

for (const [name, expr] of Object.entries(job.checks)) {
  try { result[name] = eval(expr) === true; } catch (e) { result[name] = "error " + e.message; }
}
process.stdout.write(JSON.stringify(result));
