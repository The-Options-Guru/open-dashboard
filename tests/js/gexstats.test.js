// The Exposure tab's GEX, DEX, vanna and charm tiles (modules/gex/web/
// strikes.js): the open-interest total and the volume-weighted one under it,
// in each Sides mode.
//   node --test "tests/js/*.test.js"
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./load");

const OTHER = { net: 1e6, abs: 7e6, split: { call: 4e6, put: -3e6 } };

// The tiles renderStats draws for `snap` in a Sides mode, as texts: GEX, and all four.
function gexTile(mode, snap) {
  let row, G;
  load("web/js/util.js", (window) => {
    row = window.document.createElement("div");
    window.document.getElementById = (id) => (id === "statRow" ? row : null);
    const util = window.OpenDashboard.util;
    G = window.ODGex = {
      state: { gexMode: mode },
      el: util.el, fmtCompact: util.fmtCompact, fmtNum: (x) => String(x), fmtStrike: (x) => String(x),
      todayET: () => "2030-01-02", isMarketHoursET: () => false, isStalled: () => false,
      metricConfig: (key) => ({
        noun: key.toUpperCase(), unit: "unit",
        total: () => (key !== "gex" ? OTHER[mode] : mode === "split" ? { call: 3e9, put: 1e9 } : mode === "abs" ? 4e9 : 2e9),
      }),
    };
  }, "modules/gex/web/strikes.js");
  G.renderStats({
    asOf: "2030-01-02T15:00:00.000Z", spot: 100, gammaFlip: null, callWall: null, putWall: null,
    expiration: "2030-01-02", ...snap,
  });
  // An element's own text and its children's, as it reads on the page.
  const read = (e) => [e.textContent, ...e.children.map(read)].filter(Boolean).join(" ");
  const tiles = row.children.map((t) => t.children.map(read));
  return { texts: tiles[1], four: tiles.slice(1, 5), row };
}

const VOL = { totalGexVolume: -1e9, totalGexVolumeAbs: 5e9 };

test("net, total and split each show the volume figure the same way", () => {
  assert.deepEqual(gexTile("net", VOL).texts, ["Net GEX", "+$2.00B OI -$1.00B vol"]);
  assert.deepEqual(gexTile("abs", VOL).texts, ["Total GEX", "$4.00B OI $5.00B vol"]);
  // Calls 2B and puts 3B: net -1B, total 5B.
  assert.deepEqual(gexTile("split", VOL).texts,
    ["GEX (split)", "$3.00B / $1.00B OI $2.00B / $3.00B vol", "calls / puts"]);
});

test("DEX, vanna and charm have theirs too, a put's sign kept", () => {
  const e = { call: 5e6, put: -2e6, net: 3e6, abs: 8e6 };
  const snap = { ...VOL, exposuresVolume: { dex: e, vanna: { ...e, net: 7e6 }, charm: { ...e, net: -9e6 } } };
  assert.deepEqual(gexTile("net", snap).four.slice(1), [
    ["Net DEX", "+$1.00M OI +$3.00M vol", "unit"],
    ["Net VANNA", "+$1.00M OI +$7.00M vol", "unit"],
    ["Net CHARM", "+$1.00M OI -$9.00M vol", "unit"]]);
  assert.equal(gexTile("abs", snap).four[1][1], "$7.00M OI $8.00M vol");
  assert.equal(gexTile("split", snap).four[1][1], "$4.00M / -$3.00M OI $5.00M / -$2.00M vol");
});

test("a snapshot without volume totals shows OI alone", () => {
  assert.deepEqual(gexTile("net", {}).texts, ["Net GEX", "+$2.00B OI"]);
  // Volume GEX is older than the other three: a stored snapshot can have it alone.
  assert.deepEqual(gexTile("net", VOL).four[1], ["Net DEX", "+$1.00M OI", "unit"]);
});

test("the busiest strikes: calls and puts on one scale, none for an older snapshot", () => {
  const topVolume = { call: [{ strike: 6900, volume: 200000 }, { strike: 6910, volume: 50000 }], put: [{ strike: 6850, volume: 100000 }] };
  const cards = (snap) => gexTile("net", snap).row.children.filter((t) => t.className.includes("top-volume"));
  const [call, put] = cards({ topVolume });
  const lines = (t) => t.children.slice(1).map((l) =>
    [l.children[0].textContent, l.children[1].children[0].style.width, l.children[2].textContent]);
  assert.equal(call.children[0].textContent, "Top call volume");
  assert.deepEqual(lines(call), [["6900", "100.0%", "200.0K"], ["6910", "25.0%", "50.0K"]]);
  assert.deepEqual(lines(put), [["6850", "50.0%", "100.0K"]]);
  assert.equal(cards({ topVolume: { call: [], put: [] } })[0].children[1].textContent, "none traded");
  assert.equal(cards({}).length, 0);
});
