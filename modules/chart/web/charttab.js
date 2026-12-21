// The Chart tab: the shell's symbol at the member's timeframe, from
// /api/chart/bars (server/charts.py), drawn by the shared chart
// (web/js/chart.js). The toolbar's timeframe is the member's saved one,
// shared with the GEX tab's price chart.

(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var main = $("chartMain");
  if (!main || !window.ODChart) return;
  var panel = main.closest(".module-panel");
  var POLL_MS = 60000;

  var chart = ODChart.create(main);
  ODChart.toolbar($("chartTools"));
  if (window.ODIndicators) ODIndicators.attach(chart, $("chartIndicators"));
  if (window.ODDrawings) ODDrawings.attach(chart, $("chartDrawings"));

  var symbol = null;
  var shown = null;     // "symbol|tf" on screen: a new one is zoomed to its end
  var seq = 0;

  function tabShown() { return !panel || !panel.hidden; }
  function onScreen() { return tabShown() && document.visibilityState === "visible"; }
  function timeframe() { return (ODChart.settings.current || {}).timeframe || "5m"; }
  // The app's Extended hours switch (js/hours.js): on, pre-market, after hours
  // and a stock's overnight session; off, 09:30-16:00 ET (futures too).
  function extended() { return OpenDashboard.hours.extended(); }
  function overnight() { return extended(); }

  function etClock() {
    return new Date().toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false }) + " ET";
  }

  function load() {
    if (!symbol || !ODChart.settings.current) return;
    var tf = timeframe(), mine = ++seq, want = symbol + "|" + tf + "|" + extended() + "|" + overnight();
    if (want !== shown) $("chartStatus").textContent = "Loading " + symbol + " " + tf + "…";
    loading = true;
    fetch(ODChart.barsUrl(symbol, tf, extended(), overnight()), { cache: "no-store" })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok) throw new Error(body.error || body.detail || "HTTP " + r.status);
          return body;
        });
      })
      .then(function (body) {
        if (mine !== seq) return;
        chart.setBars(body);
        if (want !== shown) chart.showSessions(null);
        shown = want;
        $("chartTitle").textContent = body.symbol + " · " + body.tf + (body.overnight ? " · ext + overnight" : body.extended ? " · ext hours" : "");
        $("chartWhen").textContent = body.bars.length + " bars · from " + OpenDashboard.sourceName(body.source) +
          (body.base && body.base !== "daily" && body.base.replace("min", "m") !== body.tf ? ", built from " + body.base + " bars" : "") +
          " · " + etClock();
        $("chartStatus").textContent = body.bars.length ? "" : "No bars for " + body.symbol + ".";
      })
      .catch(function (err) {
        if (mine !== seq) return;
        // Keep the last chart: a stale one with a note beats an empty one.
        $("chartStatus").textContent = "Couldn't load " + symbol + " " + tf + ": " + err.message;
      })
      .then(function () { loading = false; }, function () { loading = false; });
  }

  function onSelection(s) {
    if (!s || s.symbol === symbol) return;
    symbol = s.symbol;
    if (tabShown()) load();
  }

  document.addEventListener("od:selection", function (ev) { onSelection(ev.detail); });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "chart") load();
  });
  document.addEventListener("visibilitychange", function () { if (onScreen()) load(); });
  // The timeframe or extended hours changed, here or on the GEX tab.
  var lastTf = null;
  function tfKey() { return timeframe() + "|" + extended() + "|" + overnight(); }
  document.addEventListener("chart:settings", function () {
    if (tfKey() === lastTf) return;
    lastTf = tfKey();
    if (tabShown()) load();
  });
  document.addEventListener("od:hours", function () {
    lastTf = tfKey();
    if (tabShown()) load();
  });
  // A load still out: skip the tick rather than stack another behind it
  // (a rate-limited fetch can outlast the interval; see gex/web/dashboard.js).
  var loading = false;
  setInterval(function () { if (onScreen() && !loading) load(); }, POLL_MS);

  // The selection may be announced before the settings arrive; load()
  // waits for both.
  ODChart.settings.load().then(function () {
    lastTf = tfKey();
    var s = window.OpenDashboard && window.OpenDashboard.selection();
    if (s) symbol = s.symbol;
    if (tabShown()) load();
  });
})();
