// The selection every tab follows: a symbol, its option root and an
// expiration, picked once in the shell's header.
//
// Modules read it with OpenDashboard.selection(), which is null until the
// first one is ready, and follow changes through the `od:selection` event on
// `document`, whose detail is the same {symbol, root, expiration}. A module
// whose scripts load after the first selection was announced finds it with
// the call, so both are needed: call once at start, then listen.
//
// Roots and expirations come from the option_chains capability (/api/roots,
// /api/expirations?root=), the expirations those of the chosen root: SPX's
// and the E-minis' morning-settled series expire months past the dailies.
// The defaults on a new symbol: a root ending in W when there is one (the
// weekly/daily series, almost always the one with a 0DTE), and today's
// expiration when listed, else the nearest still to come (never one already
// over: util.js pickExpiration). Changing root keeps the expiration if the
// new root lists it.
//
// Refresh (the bar's button, or by itself when New York's date changes with
// the page open) reloads the symbol's roots and expirations, keeping the root
// and expiration, except that yesterday's 0DTE, or any expiration now over,
// moves on to today's or the nearest. Its
// `od:selection` carries `refresh: true`: tabs that skip a selection they
// already show reload anyway.
//
// A change the user makes is a step for Back and Forward (js/history.js);
// OpenDashboard.restoreSelection puts an earlier one back.

(function () {
  "use strict";

  var symbolInput = document.getElementById("symbolInput");
  var rootSelect = document.getElementById("rootSelect");
  var expirationSelect = document.getElementById("expirationSelect");
  var status = document.getElementById("selectionStatus");
  var presets = document.getElementById("symbolPresets");
  var refreshButton = document.getElementById("selectionRefresh");
  var RECENT_KEY = "od.recentSymbols";
  var RECENT_MAX = 5;
  var recentKept = false;   // the list is the user's, not index.html's
  var current = null;
  var requested = null;     // the symbol being loaded from the box, until it settles
  var loadSeq = 0;
  var listedDay = null;     // the date the expirations were labelled for
  var DAY_CHECK_MS = 60 * 1000;

  function copy(s) { return s && { symbol: s.symbol, root: s.root, expiration: s.expiration }; }

  window.OpenDashboard = window.OpenDashboard || {};
  window.OpenDashboard.selection = function () { return copy(current); };
  // A tab picking a symbol for every tab (the Insiders tab's whole-market
  // lists), as if typed in the Symbol box.
  window.OpenDashboard.selectSymbol = function (symbol) {
    symbolInput.value = String(symbol || "");
    onSymbol();
  };
  // Back or Forward (js/history.js): this symbol, root and expiration again,
  // the nearest expiration if that one has gone. Not a step of its own.
  window.OpenDashboard.restoreSelection = function (s) {
    symbolInput.value = s.symbol;
    return load(s.symbol, { root: s.root, expiration: s.expiration });
  };

  function hist() { return window.OpenDashboard.history; }

  // New York's date; for a future (/ES) its session's, which from 18:00 ET
  // is tomorrow's (core/sessions.py).
  function todayET(symbol) {
    var now = new Date();
    var hour = parseInt(now.toLocaleString("en-US", { timeZone: "America/New_York", hour: "2-digit", hour12: false }), 10) % 24;
    if (symbol && symbol.charAt(0) === "/" && hour >= 18) now = new Date(now.getTime() + 12 * 3600 * 1000);
    return now.toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  }

  function publish(refresh) {
    current = { symbol: current.symbol, root: rootSelect.value, expiration: expirationSelect.value };
    var detail = copy(current);
    if (refresh) detail.refresh = true;
    document.dispatchEvent(new CustomEvent("od:selection", { detail: detail }));
  }

  function fill(select, values, label) {
    select.innerHTML = "";
    values.forEach(function (v) {
      var opt = document.createElement("option");
      opt.value = v;
      opt.textContent = label ? label(v) : v;
      select.appendChild(opt);
    });
  }

  function json(r) { return r.json(); }

  // The Symbol box's list: the last symbols loaded, newest first, kept in
  // the page's storage. Until there are any, the ones in index.html.
  function showRecent() {
    var recent;
    try { recent = JSON.parse(localStorage.getItem(RECENT_KEY) || "null"); } catch (e) { recent = null; }
    if (!Array.isArray(recent) || !recent.length) return;
    recentKept = true;
    presets.innerHTML = "";
    recent.slice(0, RECENT_MAX).forEach(function (symbol) {
      var opt = document.createElement("option");
      opt.value = String(symbol);
      presets.appendChild(opt);
    });
  }

  function remember(symbol) {
    var recent = [symbol];
    Array.prototype.forEach.call(presets.options, function (o) {
      if (o.value !== symbol && recent.length < RECENT_MAX) recent.push(o.value);
    });
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(recent)); } catch (e) { /* not kept */ }
    showRecent();
  }

  function expirationsOf(symbol, root) {
    return fetch("/api/expirations?symbol=" + encodeURIComponent(symbol) +
                 "&root=" + encodeURIComponent(root)).then(json)
      .then(function (data) {
        var expirations = data.expirations || [];
        if (!expirations.length) {
          throw new Error(data.error || ("no expirations listed for " + symbol + " " + root));
        }
        return expirations;
      });
  }

  // Fill the expirations, keeping `keep` when listed and not over, else
  // today's, else the nearest still to come.
  function fillExpirations(symbol, expirations, keep) {
    var today = todayET(symbol);
    listedDay = today;
    fill(expirationSelect, expirations, function (d) { return d + (d === today ? " (0DTE)" : ""); });
    expirationSelect.value = window.OpenDashboard.util.pickExpiration(expirations, keep, today);
  }

  // A new symbol, or with `keep` ({root, expiration} to keep where still
  // listed) a refresh of the current one. `step`: the user's doing, a step
  // for Back. Resolves once loaded (or not).
  function load(symbol, keep, step) {
    var seq = ++loadSeq;
    status.textContent = "Loading…";
    var roots;
    return fetch("/api/roots?symbol=" + encodeURIComponent(symbol)).then(json)
      .then(function (data) {
        if (seq !== loadSeq) return null; // a newer symbol was typed meanwhile
        roots = data.roots && data.roots.length ? data.roots : [symbol];
        var root = keep && roots.indexOf(keep.root) >= 0 ? keep.root
          : roots.find(function (r) { return /W$/.test(r); }) || roots[0];
        return expirationsOf(symbol, root).then(function (expirations) {
          return { root: root, expirations: expirations };
        });
      })
      .then(function (got) {
        if (!got || seq !== loadSeq) return;
        fill(rootSelect, roots);
        rootSelect.value = got.root;
        fillExpirations(symbol, got.expirations, keep ? keep.expiration : null);
        status.textContent = "";
        current = { symbol: symbol };
        publish(!!keep);
        if (!keep) remember(symbol);
        if (step) hist().push();
      })
      .catch(function (err) {
        if (seq !== loadSeq) return;
        // The previous selection stays in force; put its symbol back so the
        // bar shows what the tabs are showing.
        status.textContent = "Couldn't load " + symbol + ": " + err.message;
        if (current) symbolInput.value = current.symbol;
      });
  }

  function refresh() {
    if (!current) return;
    // The day's 0DTE when the list was filled follows the date to today's.
    var followsToday = current.expiration === listedDay;
    load(current.symbol, { root: current.root, expiration: followsToday ? null : current.expiration });
  }

  function onSymbol() {
    // Letters, digits and dots; a future starts with a slash (/ES). An
    // exchange after a colon (/ES:XCME, as thinkorswim writes it) is dropped.
    var symbol = symbolInput.value.split(":")[0].trim().toUpperCase().replace(/[^A-Z0-9./]/g, "");
    symbol = (symbol.charAt(0) === "/" ? "/" : "") + symbol.replace(/\//g, "");
    if (symbol === "/") symbol = "";
    symbolInput.value = symbol;
    if (!symbol || symbol === requested || (current && symbol === current.symbol)) return;
    requested = symbol;
    // Done with the box: leaving it closes the list, which otherwise stays
    // open over the page. Its `change` on the way out finds `requested`.
    if (document.activeElement === symbolInput) symbolInput.blur();
    hist().mark();
    load(symbol, null, true).then(function () { if (requested === symbol) requested = null; });
  }

  // The list offers only what starts with the box's text, so the box is
  // emptied while in use (the symbol shown greyed) for the arrow to offer
  // them all; left empty, it gets the symbol back. One picked from the list
  // counts at once, without waiting for Enter.
  symbolInput.addEventListener("focus", function () {
    symbolInput.placeholder = symbolInput.value;
    symbolInput.value = "";
  });
  symbolInput.addEventListener("blur", function () {
    if (!symbolInput.value.trim()) symbolInput.value = current ? current.symbol : symbolInput.placeholder;
    symbolInput.placeholder = "";
  });
  symbolInput.addEventListener("input", function (ev) {
    if (!ev.inputType || ev.inputType === "insertReplacementText") onSymbol();
  });
  symbolInput.addEventListener("change", onSymbol);
  symbolInput.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { ev.preventDefault(); onSymbol(); }
  });
  rootSelect.addEventListener("change", function () {
    if (!current) return;
    var seq = ++loadSeq, symbol = current.symbol, root = rootSelect.value;
    status.textContent = "Loading…";
    hist().mark();
    expirationsOf(symbol, root)
      .then(function (expirations) {
        if (seq !== loadSeq) return;
        fillExpirations(symbol, expirations, current.expiration);
        status.textContent = "";
        publish();
        hist().push();
      })
      .catch(function (err) {
        if (seq !== loadSeq) return;
        status.textContent = "Couldn't load " + symbol + " " + root + ": " + err.message;
        rootSelect.value = current.root;   // the tabs still show the old root
      });
  });
  expirationSelect.addEventListener("change", function () {
    if (!current) return;
    hist().mark();
    publish();
    hist().push();
  });
  refreshButton.addEventListener("click", refresh);

  // A page left open overnight: refresh once New York's date (a future's
  // session date) moves on. Checked each minute and when the page comes back
  // into view, since timers sleep with the computer. A failed refresh leaves
  // the old date, so it is tried again next time.
  function checkDay() {
    if (current && listedDay && todayET(current.symbol) !== listedDay) refresh();
  }
  setInterval(checkDay, DAY_CHECK_MS);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) checkDay(); });

  // Start on the symbol last loaded, else index.html's.
  showRecent();
  if (recentKept) symbolInput.value = presets.options[0].value;
  load(symbolInput.value.trim().toUpperCase());
})();
