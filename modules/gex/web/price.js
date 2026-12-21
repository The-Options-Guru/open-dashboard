// The GEX tab's price chart: the symbol's candles (/api/chart/bars), with
// the snapshot's spot, flip and walls drawn across them, on the shared chart
// (web/js/chart.js).
//
// The chart follows the user's chart settings, the same ones as the Chart
// tab: its timeframe picker and indicators are here too, and a change on
// either tab shows on both (server/charts.py, web/js/indicators.js).

(function () {
  "use strict";

  var G = window.ODGex, S = G.state;
  var box = document.getElementById("priceChart");
  var tools = document.getElementById("priceChartTools");
  var priceChartTitle = document.getElementById("priceChartTitle");
  var hint = document.getElementById("priceChartHint");
  if (!box || !window.ODChart) return;

  var chart = ODChart.create(box, { growPanes: true });
  var latest = null;    // the last /api/chart/bars answer
  var shown = null;     // "symbol|tf" on screen: a new one is zoomed to its end
  var seq = 0;
  var editable = false;

  function timeframe() {
    var s = ODChart.settings.current;
    return editable && s ? s.timeframe : "5m";
  }
  // The app's Extended hours switch (js/hours.js), as on the Chart tab.
  function extended() { return OpenDashboard.hours.extended(); }
  function overnight() { return extended(); }

  function loadPriceHistory(symbol) {
    if (!ODChart.settings.current) return;   // settings.load() below calls back
    var tf = timeframe(), mine = ++seq;
    fetch(ODChart.barsUrl(symbol, tf, extended(), overnight()), { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        // A reply that lands after the user has moved to another symbol or
        // timeframe must not overwrite the current one.
        if (mine !== seq || symbol !== S.params.symbol) return;
        latest = data.error || !data.bars || !data.bars.length ? null : data;
        renderPriceChart();
      })
      .catch(function () {
        if (mine !== seq || symbol !== S.params.symbol) return;
        latest = null;
        renderPriceChart();
      });
  }

  function renderPriceChart() {
    if (S.params.symbol) priceChartTitle.textContent = S.params.symbol + " — price";
    // The snapshot and the bars land from two independent requests, so the
    // snapshot can be a symbol ahead of the bars: SPX bars under NDX's
    // walls would scale the axis across both. Draw nothing until they agree.
    if (!latest || latest.symbol !== S.params.symbol) {
      chart.setBars({ bars: [], symbol: S.params.symbol || "" });
      chart.setLevels([]);
      shown = null;
      return;
    }
    var want = latest.symbol + "|" + latest.tf + "|" + !!latest.extended + "|" + !!latest.overnight;
    if (chart.bars() !== latest.bars) chart.setBars(latest);
    // 5-minute bars or smaller: the last two sessions, as this chart always
    // showed; longer ones, the last ~150 bars.
    var short = latest.intraday && /^[1-5]m$/.test(latest.tf);
    if (want !== shown) chart.showSessions(short ? 2 : null);
    shown = want;
    if (hint) {
      hint.textContent = (short ? "2 sessions shown, " : "") + latest.tf + (latest.overnight ? " with ext + overnight hours" : latest.extended ? " with ext hours" : "") +
        " · dashed lines: spot, gamma flip, call/put wall, daily/weekly expected move;" +
        " solid: the daily expected move fixed at the 09:30 open, the weekly at the week's last close";
    }
    var snap = S.snapshot;
    chart.setLevels(snap && snap.underlying === latest.symbol ? [
      { price: snap.spot, color: "--text-secondary", title: "Spot" },
      { price: snap.gammaFlip, color: "--good", title: "Flip" },
      { price: snap.callWall, color: "--pos", title: "Call wall" },
      { price: snap.putWall, color: "--neg", title: "Put wall" },
    ].concat(moveLevels(snap.moves || {}), openLevels(snap.openMoves || {})) : []);
  }

  // The same moves fixed at the start (server/open_moves.py), about the spot
  // then: held while the live ones above follow price. The daily is the
  // 09:30 ET open's; the weekly the last week's close (Friday's), or the
  // week's first open's when the app wasn't running at that close.
  function openLevels(moves) {
    var out = [];
    [["daily", "1D", "--accent-line"], ["weekly", "1W", "--serious"]].forEach(function (d) {
      var m = moves[d[0]];
      if (!m || !m.ivMove) return;
      var at = m.basis === "close" ? " EM close" : " EM open";
      out.push({ price: m.spot + m.ivMove, color: d[2], title: "+" + d[1] + at, solid: true },
               { price: m.spot - m.ivMove, color: d[2], title: "−" + d[1] + at, solid: true });
    });
    return out;
  }

  // Spot ± the daily and weekly IV moves (core/moves.py), each about its
  // own expiration's spot.
  function moveLevels(moves) {
    var out = [];
    [["daily", "1D", "--accent-line"], ["weekly", "1W", "--serious"]].forEach(function (d) {
      var m = moves[d[0]];
      if (!m || !m.ivMove) return;
      out.push({ price: m.spot + m.ivMove, color: d[2], title: "+" + d[1] + " EM" },
               { price: m.spot - m.ivMove, color: d[2], title: "−" + d[1] + " EM" });
    });
    return out;
  }

  var lastTf = null;
  function tfKey() { return timeframe() + "|" + extended() + "|" + overnight(); }
  document.addEventListener("chart:settings", function () {
    if (tfKey() === lastTf) return;
    lastTf = tfKey();
    if (S.params.symbol) loadPriceHistory(S.params.symbol);
  });
  document.addEventListener("od:hours", function () {
    lastTf = tfKey();
    if (S.params.symbol) loadPriceHistory(S.params.symbol);
  });

  ODChart.settings.load().then(function (s) {
    editable = !!(s && s.editable);
    if (editable && tools) {
      tools.hidden = false;
      ODChart.toolbar(tools);
      var inds = document.createElement("div");
      tools.parentNode.insertBefore(inds, tools.nextSibling);
      if (window.ODIndicators) ODIndicators.attach(chart, inds);
      var draws = document.createElement("div");
      inds.parentNode.insertBefore(draws, inds.nextSibling);
      if (window.ODDrawings) ODDrawings.attach(chart, draws);
    }
    lastTf = tfKey();
    if (S.params.symbol) loadPriceHistory(S.params.symbol);
  });

  G.loadPriceHistory = loadPriceHistory;
  G.renderPriceChart = renderPriceChart;
})();
