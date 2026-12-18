// The shared page helpers (web/js/util.js):  node --test "tests/js/*.test.js"
"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./load");

const util = load("web/js/util.js").window.OpenDashboard.util;

test("el makes an element with a class and text, never HTML", () => {
  const e = util.el("span", "hint", "<b>x</b>");
  assert.equal(e.tagName, "span");
  assert.equal(e.className, "hint");
  assert.equal(e.textContent, "<b>x</b>");
  assert.equal(util.el("div").className, "");
  assert.equal(util.el("div", null, null).textContent, "");
  assert.equal(util.el("div", "", 0).textContent, 0);   // a number shows
});

test("svgEl is in the SVG namespace with its attributes set", () => {
  const e = util.svgEl("rect", { x: 1, width: "2" });
  assert.equal(e.namespaceURI, "http://www.w3.org/2000/svg");
  assert.equal(e.getAttribute("x"), "1");
  assert.equal(e.getAttribute("width"), "2");
});

test("fmtCompact: thousands, millions, billions, signs and a prefix", () => {
  assert.equal(util.fmtCompact(0), "0");
  assert.equal(util.fmtCompact(999), "999");
  assert.equal(util.fmtCompact(1234), "1.2K");
  assert.equal(util.fmtCompact(1234567), "1.23M");
  assert.equal(util.fmtCompact(-2.5e9), "-2.50B");
  assert.equal(util.fmtCompact(1500, { forceSign: true, prefix: "$" }), "+$1.5K");
  assert.equal(util.fmtCompact(-1500, { prefix: "$" }), "-$1.5K");
  assert.equal(util.fmtCompact(3.14159, { decimals: 2 }), "3.14");
  assert.equal(util.fmtCompact(null), "—");
  assert.equal(util.fmtCompact(NaN), "—");
});

test("etClock and etDate are Eastern time, whatever the machine's zone", () => {
  // 2026-11-10T14:30:00Z is 09:30 EST (after the November change).
  const ms = Date.UTC(2026, 10, 10, 14, 30);
  assert.equal(util.etClock(ms), "09:30");
  assert.equal(util.etDate(ms), "2026-11-10");
  // 2026-07-01T13:30:00Z is 09:30 EDT.
  assert.equal(util.etClock(Date.UTC(2026, 6, 1, 13, 30)), "09:30");
  // Late evening UTC is still the same day in New York; early morning UTC is the day before.
  assert.equal(util.etDate(Date.UTC(2026, 10, 11, 3, 0)), "2026-11-10");
});

test("sessionLabel names the weekday and date, in no zone's favour", () => {
  assert.equal(util.sessionLabel("2026-11-10"), "Tue 11/10");
  assert.equal(util.sessionLabel("2026-01-02"), "Fri 1/2");
});

test("pickExpiration: the one kept, else today's, else the nearest still to come", () => {
  const listed = ["2026-11-11", "2026-11-13", "2026-11-16"];
  // NVDA on a Thursday: none today, and yesterday's still listed. Not the first listed.
  assert.equal(util.pickExpiration(listed, null, "2026-11-12"), "2026-11-13");
  assert.equal(util.pickExpiration(listed, null, "2026-11-11"), "2026-11-11");
  // The one the user was on stays while it is listed and not over.
  assert.equal(util.pickExpiration(listed, "2026-11-16", "2026-11-12"), "2026-11-16");
  assert.equal(util.pickExpiration(listed, "2026-11-11", "2026-11-12"), "2026-11-13");
  assert.equal(util.pickExpiration(listed, "2026-11-20", "2026-11-12"), "2026-11-13");
  // Every one past (a symbol whose options stopped): the last, and nothing from nothing.
  assert.equal(util.pickExpiration(listed, null, "2026-12-01"), "2026-11-16");
  assert.equal(util.pickExpiration([], null, "2026-11-12"), "");
});

test("getJSON rejects with the route's error text and its capability", async () => {
  const { window } = load("web/js/util.js");
  window.fetch = () => Promise.resolve({
    ok: false, status: 503,
    json: () => Promise.resolve({ error: "no quotes connection", capability: "quotes" }),
  });
  await assert.rejects(window.OpenDashboard.util.getJSON("/api/x"), (e) =>
    e.message === "no quotes connection" && e.capability === "quotes");
  window.fetch = () => Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({}) });
  await assert.rejects(window.OpenDashboard.util.getJSON("/api/x"), { message: "HTTP 500" });
  window.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ a: 1 }) });
  assert.deepEqual(await window.OpenDashboard.util.getJSON("/api/x"), { a: 1 });
});
