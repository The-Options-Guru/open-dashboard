// The order-flow arithmetic (modules/flow/web/orderflow-calc.js): bars from
// recorded minutes, cumulative delta, the bias, the signs of a turn and the
// footprint.   node --test "tests/js/*.test.js"
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./load");

const of = load("modules/flow/web/orderflow-calc.js").window.OpenDashboard.orderflow;
const COLS = ["price", "ask", "nearAsk", "mid", "nearBid", "bid", "none"];
const ix = of.columnIndex(COLS);
const MIN = 60000;
// The script runs in its own context (load.js), so its arrays aren't this
// one's: compare them as plain data.
const plain = (x) => JSON.parse(JSON.stringify(x));
const eq = (actual, expected) => assert.deepEqual(plain(actual), plain(expected));
const T0 = Date.UTC(2026, 10, 16, 14, 30);   // 09:30 ET

// One level: price, bought (at the ask), sold (at the bid), at mid.
const lv = (price, buy, sell, mid) => [price, buy, 0, mid || 0, 0, sell, 0];
const minute = (i, levels, last) => {
  const m = { minuteMs: T0 + i * MIN, levels, prints: levels.length };
  if (last !== undefined) m.last = last;
  return m;
};
// A quiet bar: `vol` split evenly at `price`, so delta 0.
const quiet = (i, price, vol) => minute(i, [lv(price, vol / 2, vol / 2)], price);

test("near the ask is bought, near the bid sold, mid and unquoted neither", () => {
  const bars = of.buildBars([{ minuteMs: T0, levels: [[100, 5, 2, 7, 3, 4, 9]], prints: 1 }], ix, 1);
  assert.equal(bars[0].buy, 7);
  assert.equal(bars[0].sell, 7);
  assert.equal(bars[0].unk, 16);
  assert.equal(bars[0].vol, 30);
  assert.equal(bars[0].delta, 0);
});

test("the server's column order is followed, not assumed", () => {
  const other = of.columnIndex(["price", "bid", "nearBid", "mid", "nearAsk", "ask", "none"]);
  const bars = of.buildBars([{ minuteMs: T0, levels: [[100, 1, 0, 0, 0, 9, 0]], prints: 1 }], other, 1);
  assert.equal(bars[0].buy, 9);
  assert.equal(bars[0].sell, 1);
});

test("minutes group into bars; delta accumulates; levels sum by price", () => {
  const mins = [
    minute(0, [lv(100, 10, 4)], 100), minute(1, [lv(100, 1, 1), lv(100.25, 6, 0)], 100.25),
    minute(5, [lv(100.5, 0, 9)], 100.5),
  ];
  const bars = of.buildBars(mins, ix, 5);
  assert.equal(bars.length, 2);
  eq([bars[0].delta, bars[0].cvd, bars[1].delta, bars[1].cvd], [12, 12, -9, 3]);
  eq(bars[0].levels.get(100), [11, 5, 0]);
  eq([bars[0].lo, bars[0].hi, bars[0].close], [100, 100.25, 100.25]);
  assert.equal(bars[1].open, 100.25);          // touching bars: the close before
});

test("delta's high and low within a bar, at each minute's end, from zero", () => {
  const bars = of.buildBars([minute(0, [lv(100, 0, 30)]), minute(1, [lv(100, 50, 0)]), minute(2, [lv(100, 0, 5)])], ix, 5);
  eq([bars[0].dLo, bars[0].dHi, bars[0].delta], [-30, 20, 15]);
  const up = of.buildBars([minute(0, [lv(100, 4, 0)])], ix, 1);
  eq([up[0].dLo, up[0].dHi], [0, 4]);
});

test("range bars carry the server's delta high and low, or the close's", () => {
  const r = { t0: T0, t1: T0, open: 1, close: 1, low: 1, high: 1, buy: 5, sell: 2, unk: 0, levels: [] };
  eq(of.fromRangeBars([Object.assign({ dHigh: 9, dLow: -4 }, r)]).map(b => [b.dLo, b.dHi]), [[-4, 9]]);
  eq(of.fromRangeBars([r]).map(b => [b.dLo, b.dHi]), [[0, 3]]);
});

test("the volume average covers the bar and those before it", () => {
  const bars = of.volumeAverage([10, 20, 30, 40].map(v => ({ vol: v })), 3);
  eq(bars.map(b => b.volAvg), [10, 15, 20, 30]);
  const quietFirst = of.volumeAverage([0, 0, 10, 0, 30].map(v => ({ vol: v })), 3);
  eq(quietFirst.map(b => b.volAvg), [0, 0, 10, 10, 20]);
});

test("a hole is flagged, never drawn as quiet; a bar short of minutes says so", () => {
  const bars = of.buildBars([quiet(0, 100, 10), quiet(1, 100, 10), quiet(7, 101, 10)], ix, 1);
  eq(bars.map(b => b.gapBefore), [false, false, true]);
  assert.equal(bars[2].open, 101);             // not carried across the hole
  const five = of.buildBars([quiet(0, 100, 10), quiet(1, 100, 10)], ix, 5);
  assert.equal(five[0].short, true);
  assert.equal(five[0].n, 2);
});

test("a minute where nothing traded keeps its bar, with the recorded price", () => {
  const bars = of.buildBars([quiet(0, 100, 10), minute(1, [], 100.5)], ix, 1);
  assert.equal(bars[1].vol, 0);
  assert.equal(bars[1].lo, null);
  assert.equal(bars[1].close, 100.5);
  assert.equal(bars[1].cvd, 0);
});

test("without a recorded price the close is the minute's average traded price", () => {
  const bars = of.buildBars([minute(0, [lv(100, 10, 0), lv(101, 10, 0)])], ix, 1);
  assert.equal(bars[0].close, 100.5);
});

test("a thin print far from the market is trimmed from the drawn range only", () => {
  const bars = of.buildBars([minute(0, [lv(90, 1, 0), lv(100, 500, 500), lv(100.01, 400, 400)], 100)], ix, 1);
  assert.equal(bars[0].lo, 90);
  assert.equal(bars[0].loT, 100);
  assert.equal(bars[0].hiT, 100.01);
  assert.equal(bars[0].vol, 1801);             // still counted
});

test("tickOf: the smallest step between traded prices", () => {
  assert.equal(of.tickOf([minute(0, [lv(7444.75, 1, 0), lv(7445, 1, 0), lv(7446, 1, 0)])], ix), 0.25);
  assert.equal(of.tickOf([minute(0, [lv(278.83, 1, 0), lv(278.84, 1, 0)])], ix), 0.01);
  assert.equal(of.tickOf([minute(0, [lv(5, 1, 0)])], ix), 0.01);
});

test("autoShift: a share of the day before, else of the day itself, rounded", () => {
  assert.equal(of.autoShift(1871620, []), 10000);
  assert.equal(of.autoShift(0, [{ vol: 1000000 }, { vol: 880489 }]), 10000);
  assert.equal(of.autoShift(0, []), 0);
  assert.equal(of.roundNice(123456), 120000);
});

const cvdBars = (values) => values.map((cvd, i) => ({ cvd, t0: i }));

test("bias: undecided until delta moves the shift, then flips on the shift back", () => {
  const { bias, flips } = of.biasOf(cvdBars([2, 6, 11, 14, 9, 4, 3, 8, 14]), 10);
  eq(bias, [0, 0, 1, 1, 1, -1, -1, -1, 1]);
  eq(flips, [{ i: 2, dir: 1 }, { i: 5, dir: -1 }, { i: 8, dir: 1 }]);
});

test("bias measures from the extreme reached, not from where it flipped", () => {
  // Up at 10, on to 30; back 9 is not a flip, back 10 is.
  eq(of.biasOf(cvdBars([10, 30, 21]), 10).bias, [1, 1, 1]);
  eq(of.biasOf(cvdBars([10, 30, 20]), 10).bias, [1, 1, -1]);
});

test("bias is causal: later bars never change earlier ones", () => {
  const values = [3, -4, -12, -6, 2, 9, 1, -8, -15, -2, 11];
  const whole = of.biasOf(cvdBars(values), 10).bias;
  for (let n = 1; n <= values.length; n++) {
    eq(of.biasOf(cvdBars(values.slice(0, n)), 10).bias, whole.slice(0, n));
  }
  eq(of.biasOf(cvdBars(values), 0).bias, values.map(() => 0));   // no shift, no bias
});

// Ten quiet one-minute bars from 99.75 to 100.25, 100 a bar and delta 4,
// then the bar under test.
const history = () => Array.from({ length: 10 }, (_, i) =>
  minute(i, [lv(99.75, 2, 2), lv(100, 48, 44), lv(100.25, 2, 2)], 100));
const signsOf = (last) => of.findSigns(of.buildBars(history().concat([last]), ix, 1));

test("absorbed: heavy buying into a new high that price didn't follow", () => {
  const s = signsOf(minute(10, [lv(100, 20, 20), lv(100.5, 300, 20)], 100));
  eq(s, [{ i: 10, kind: "absorb", side: -1, at: 100.5 }]);
});

test("absorbed at a low leans up", () => {
  const s = signsOf(minute(10, [lv(99.5, 20, 300), lv(100, 20, 20)], 100));
  eq(s, [{ i: 10, kind: "absorb", side: 1, at: 99.5 }]);
});

test("stepped in: heavy selling off a new high, price going with it", () => {
  const s = signsOf(minute(10, [lv(100.5, 20, 40), lv(99.75, 20, 300)], 99.75));
  assert.equal(s.length, 1);
  eq([s[0].kind, s[0].side], ["step", -1]);
});

test("dried up: a new high on a fraction of the usual volume", () => {
  const s = signsOf(minute(10, [lv(100.5, 10, 10)], 100.5));
  eq(s, [{ i: 10, kind: "dry", side: -1, at: 100.5 }]);
});

test("no sign away from a high or low, on a short bar, or without history", () => {
  eq(signsOf(minute(10, [lv(100, 400, 20)], 100)), []);                    // heavy, mid-range
  eq(signsOf(minute(10, [lv(100.5, 60, 50)], 100.5)), []);                 // a high, ordinary flow
  const few = history().slice(0, 5).concat([minute(5, [lv(100, 20, 20), lv(100.5, 300, 20)], 100)]);
  eq(of.findSigns(of.buildBars(few, ix, 1)), []);
  const short = of.buildBars(history().concat([minute(10, [lv(100.5, 300, 20)], 100)]), ix, 5);
  assert.equal(short[short.length - 1].short, true);
  eq(of.findSigns(short), []);
});

test("signs are causal: a later bar never adds or removes an earlier one", () => {
  const mins = history().concat([
    minute(10, [lv(100, 20, 20), lv(100.5, 300, 20)], 100), quiet(11, 100, 100), quiet(12, 101, 20),
  ]);
  const whole = of.findSigns(of.buildBars(mins, ix, 1));
  const before = of.findSigns(of.buildBars(mins.slice(0, 11), ix, 1));
  eq(whole.filter(s => s.i <= 10), before);
});

test("history doesn't reach back across a hole", () => {
  const mins = history().concat([minute(30, [lv(100, 20, 20), lv(100.5, 300, 20)], 100)]);
  eq(of.findSigns(of.buildBars(mins, ix, 1)), []);
});

test("footprint: cells per bar and price, the busiest price, the profile", () => {
  const bars = of.buildBars([
    minute(0, [lv(100, 5, 9), lv(100.25, 30, 10)], 100.25),
    minute(1, [lv(100.25, 4, 4), lv(100.5, 1, 2)], 100.5),
  ], ix, 1);
  const fp = of.footprint(bars, 0, 1, 0.25, 36);
  assert.equal(fp.step, 0.25);
  eq(fp.rows, [100.5, 100.25, 100]);
  eq(fp.cols[0].cells.get(100.25), [30, 10, 0]);
  assert.equal(fp.cols[0].poc, 100.25);
  eq(fp.profile.get(100.25), [34, 14, 0]);
  assert.equal(fp.maxCell, 40);
  assert.equal(fp.maxProfile, 48);
  assert.equal(fp.outside, 0);
});

test("footprint rows are grouped to fit, on round prices, losing nothing", () => {
  const levels = [];
  for (let p = 7400; p < 7410; p += 0.25) levels.push(lv(p, 3, 2));
  const bars = of.buildBars([minute(0, levels, 7405)], ix, 1);
  const fp = of.footprint(bars, 0, 0, 0.25, 12);
  assert.equal(fp.step, 1);                    // 40 ticks into 10 rows of four
  assert.equal(fp.rows.length, 10);
  eq(fp.cols[0].cells.get(7400), [12, 8, 0]);
  let total = 0;
  fp.profile.forEach(c => { total += c[0] + c[1] + c[2]; });
  assert.equal(total + fp.outside, bars[0].vol);
  const cents = of.buildBars([minute(0, [lv(278.83, 1, 0), lv(279.4, 1, 0)], 279)], ix, 1);
  assert.equal(of.footprint(cents, 0, 0, 0.01, 12).step, 0.1);      // 58 cents: fives would be 13 rows
});

test("footprint counts what it leaves out, and is null with nothing traded", () => {
  const bars = of.buildBars([minute(0, [lv(90, 1, 0), lv(100, 500, 500), lv(100.01, 400, 400)], 100)], ix, 1);
  const fp = of.footprint(bars, 0, 0, 0.01, 36);
  assert.equal(fp.outside, 1);
  eq(fp.rows, [100.01, 100]);
  assert.equal(of.footprint(of.buildBars([minute(0, [], 100)], ix, 1), 0, 0, 0.01, 36), null);
});

test("zoomed prices: exactly the window, finer rows, the rest off screen not 'left out'", () => {
  const levels = [];
  for (let p = 7400; p < 7410; p += 0.25) levels.push(lv(p, 3, 2));
  const bars = of.buildBars([minute(0, levels, 7405)], ix, 1);
  const fp = of.footprint(bars, 0, 0, 0.25, 12, { lo: 7404, hi: 7406.5 });
  assert.equal(fp.step, 0.25);                 // 2.5 points: a tick a row fits
  assert.equal(fp.rows[0], 7406.5);
  assert.equal(fp.rows[fp.rows.length - 1], 7404);
  assert.equal(fp.outside, 0);
  eq([fp.fitLo, fp.fitHi], [7400, 7409.75]);   // the unzoomed range, for zooming back out
});

test("decimalsOf: prices print to the tick", () => {
  assert.equal(of.decimalsOf(0.25), 2);
  assert.equal(of.decimalsOf(0.01), 2);
  assert.equal(of.decimalsOf(1), 0);
  assert.equal(of.decimalsOf(0.0001), 4);
});

test("range choices: about a bar a minute, from the minutes' own ranges", () => {
  // 100 minutes each spanning 7000.00-7001.00 (4 ticks): 400 ticks of path.
  const mins = Array.from({ length: 100 }, (_, i) => minute(i, [lv(7000, 1, 1), lv(7001, 1, 1)], 7000));
  const rc = of.rangeChoices(mins, ix, 0.25);
  assert.equal(rc.auto, 4);
  assert.ok(rc.choices.includes(4));
  assert.ok(rc.choices.length >= 3);
  eq(rc.choices, rc.choices.slice().sort((a, b) => a - b));
});

test("range bars from the server read like time bars, cumulative delta running", () => {
  const bars = of.fromRangeBars([
    { t0: 1, t1: 5, open: 100, high: 101, low: 100, close: 101, buy: 7, sell: 2, unk: 1, off: 3,
      gapBefore: false, closed: true, levels: [[100, 2, 2, 1], [101, 5, 0, 0]] },
    { t0: 6, t1: 9, open: 101, high: 101, low: 100, close: 100, buy: 0, sell: 9, unk: 0, off: 0,
      gapBefore: true, closed: false, levels: [[100, 0, 9, 0]] },
  ]);
  eq(bars.map(b => [b.delta, b.cvd, b.vol, b.loT, b.hiT, b.range, b.closed, b.gapBefore]),
     [[5, 5, 10, 100, 101, true, true, false], [-9, -4, 9, 100, 101, true, false, true]]);
  eq(bars[0].levels.get(101), [5, 0, 0]);
  assert.equal(bars[0].off, 3);
  const fp = of.footprint(bars, 0, 1, 1, 36);
  eq(fp.rows, [101, 100]);
  eq(fp.profile.get(100), [2, 11, 1]);
});

test("orders are labelled by what they were, sizes offered around the auto one", () => {
  assert.equal(of.orderKind({ side: 1 }), "bought");
  assert.equal(of.orderKind({ side: -1 }), "sold");
  assert.equal(of.orderKind({ side: 0 }), "mid");
  assert.equal(of.orderKind({ side: 0, off: true }), "late");
  assert.equal(of.orderKind({ side: 0, auction: true }), "auction");
  assert.equal(of.orderKind({ side: 0, off: true, tag: "package" }), "package");
  assert.equal(of.orderKind({ side: 0, off: true, tag: "package", leg: null }), "package");
  assert.equal(of.orderKind({ side: 0, off: true, tag: "package", leg: { size: 2000 } }), "hedge");
  assert.equal(of.orderKind({ side: 0, off: true, tag: "avg" }), "avg");
  assert.equal(of.orderKind({ side: 0, off: true, tag: "nonsense" }), "late");
  assert.equal(of.orderKind({ side: -1, tag: "block" }), "sold");     // a block keeps its side
  assert.equal(of.contractName("SPY270917C00780000", "2027-09-17", "C", 780), "SPY 780C Sep 17 '27");
  assert.equal(of.contractName("QQQ270115C00700500", "2027-01-15", "C", 700.5), "QQQ 700.5C Jan 15 '27");
  eq(of.sizeChoices(100), [50, 100, 200, 500]);
  eq(of.sizeChoices(1), [1, 2, 5]);
  eq(of.sizeChoices(null), []);
});
