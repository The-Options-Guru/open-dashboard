// Runs one of the page's scripts under Node for a test: the scripts are
// plain IIFEs that hang what they offer on `window`, so they get a window
// with a small document (createElement and friends) and return it.
//
//   const { window } = load("web/js/util.js");
//   const util = window.OpenDashboard.util;
//
// A function among the files is called with the window at that point, to set
// up what the next script expects.
//
// For code that needs a real DOM, test it in the app instead.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO = path.resolve(__dirname, "..", "..");

function element(tag, ns) {
  const e = {
    tagName: tag, namespaceURI: ns || null, className: "", textContent: "", style: {}, attributes: {}, children: [],
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; },
    appendChild(c) { this.children.push(c); return c; },
  };
  return e;
}

function load(...files) {
  const window = {
    addEventListener() {}, removeEventListener() {},
    document: {
      createElement: (tag) => element(tag),
      createElementNS: (ns, tag) => element(tag, ns),
      getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
      addEventListener() {},
    },
    Intl, Date, Math, JSON, parseInt, parseFloat, isNaN, isFinite, Number, String, Object, Array, Error, Promise,
    console, setTimeout, clearTimeout,
    fetch: () => Promise.reject(new Error("no fetch under Node")),
  };
  window.window = window;
  window.document.defaultView = window;
  const context = vm.createContext(window);
  for (const f of files) {
    if (typeof f === "function") { f(window); continue; }
    vm.runInContext(fs.readFileSync(path.join(REPO, f), "utf8"), context, { filename: f });
  }
  return { window };
}

module.exports = { load };
