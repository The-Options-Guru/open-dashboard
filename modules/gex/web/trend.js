// The GEX tab's session trend: the stored GEX readings over a session
// (/api/m/gex/gex-history), and the session picker it shares with the Flow
// tab.

(function () {
  "use strict";
  var sessionLabel = OpenDashboard.util.sessionLabel;

  var G = window.ODGex, S = G.state;
  var todayET = G.todayET,
      isFuture = G.isFuture,
      etClock = G.etClock,
      fmtCompact = G.fmtCompact,
      fmtNum = G.fmtNum,
      el = G.el,
      niceStep = G.niceStep,
      svgEl = G.svgEl,
      buildLineSegments = G.buildLineSegments,
      segmentsToPath = G.segmentsToPath,
      positionTooltipEl = G.positionTooltipEl,
      qs = G.qs,
      isMarketHoursET = G.isMarketHoursET;

  // Added 2026-09-20. Guarded at every use: a browser holding a cached
  // panel.html from before these existed must not throw here and take the
  // tab down with it.
  var gexHistorySvg = document.getElementById("gexHistoryChart");
  var gexHistoryTooltip = document.getElementById("gexHistoryTooltip");
  var gexHistoryPlaceholder = document.getElementById("gexHistoryPlaceholder");
  var gexHistoryLegend = document.getElementById("gexHistoryLegend");
  var gexHistorySession = document.getElementById("gexHistorySession");
  var gexHistoryHint = document.getElementById("gexHistoryHint");

  var latestGexHistory = null;
  // A past session on the session-trend chart (the shared session picker,
  // 2026-09-26). Kept apart from latestGexHistory, which describes the
  // current session.
  var trendSessions = [];      // [{session, readings, firstMs, lastMs}] newest first
  var trendSessionsKey = "";   // "SYMBOL:ROOT" the list belongs to
  var trendComboKey = "";      // the selection the pick belongs to
  var trendPick = "";          // picked session date; "" = the current session
  var trendAuto = false;       // showing the latest recorded day on our own
  var pastGexHistory = null;   // {session, points} for the shown past day

  /** Fetches the session's stored GEX series for one combo. Takes params by value
   *  (not S.params directly) because the selection can change while it's
   *  in flight — see the same caution on requestedQuery in refreshAndLoad. */
  function loadGexHistory(params) {
    syncTrendSelection(params);
    var query = qs(params);
    fetch("/api/m/gex/gex-history?" + query, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        if (qs(S.params) !== query) return; // selection moved on while this was in flight
        latestGexHistory = data && Array.isArray(data.points) ? data : null;
        renderGexHistoryChart();
      })
      .catch(function () {
        if (qs(S.params) !== query) return;
        latestGexHistory = null;
        renderGexHistoryChart();
      });
  }

  // ---- shared session picker (session trend + the Flow tab) ------------
  //
  // One control across the page: picking a day here moves the Flow tab's
  // aggressor-flow card, large orders and volume flow to it too, and the
  // reverse, through `gex:session-pick` (flow.js and volume.js dispatch and
  // listen to the same event).
  // Each chart lists the days *it* has — trend readings go back further than
  // the tape — and a picked day a chart lacks is shown as absent, never
  // substituted. A past day is that day's 0DTE, since that is the combo both
  // charts record every day.
  //
  // With nothing picked the chart shows the current session, except on a
  // weekend, when there is no current session worth drawing: then it shows
  // the latest recorded day and says so. Changing symbol, root or expiration
  // in the main selectors is a request to see that, and releases the pick.

  // A past session is drawn over the cash session only, 09:30-16:00 ET
  // (operator's call, 2026-09-26): its readings run on past the bell (the
  // session bucket is open-to-open, and SPX is quoted overnight), which left
  // a stretch of empty chart after the close. The live session is untouched.
  // A future's session is drawn whole: it trades through the night.
  var etMinuteFmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  function inCashSession(ms) {
    if (isFuture()) return true;
    var parts = etMinuteFmt.formatToParts(new Date(ms));
    var h = 0, m = 0;
    parts.forEach(function (p) {
      if (p.type === "hour") h = parseInt(p.value, 10) % 24;
      if (p.type === "minute") m = parseInt(p.value, 10);
    });
    var mins = h * 60 + m;
    return mins >= 9 * 60 + 30 && mins <= 16 * 60;
  }

  function isWeekendET() {
    var wd = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short" }).format(new Date());
    return wd === "Sat" || wd === "Sun";
  }

  /** The past session to draw, or "" for the current one. */
  function trendShownSession() {
    trendAuto = false;
    if (trendPick) return trendPick;
    // No live session to draw: a weekend, or for a future its own close.
    if ((isFuture() ? !isMarketHoursET() : isWeekendET()) && trendSessions.length) {
      trendAuto = true;
      return trendSessions[0].session;
    }
    return "";
  }

  function syncTrendSelection(params) {
    var comboKey = params.symbol + ":" + params.root + ":" + params.expiration;
    var key = params.symbol + ":" + params.root;
    if (comboKey !== trendComboKey) {
      // refreshAndLoad calls this on every auto-refresh; only a real change
      // of selection releases the pick.
      if (trendComboKey) trendPick = "";
      trendComboKey = comboKey;
    }
    if (key !== trendSessionsKey) {
      trendSessionsKey = key;
      trendSessions = [];
      pastGexHistory = null;
      fillTrendSessionSelect();
      fetch("/api/m/gex/gex-sessions?symbol=" + encodeURIComponent(params.symbol) + "&root=" + encodeURIComponent(params.root), { cache: "no-store" })
        .then(function (res) { return res.json(); })
        .catch(function () { return null; })
        .then(function (data) {
          if (key !== trendSessionsKey) return;
          trendSessions = ((data && data.sessions) || []).filter(function (s) { return /^\d{4}-\d{2}-\d{2}$/.test(s.session); });
          applyTrendSession();
        });
    } else {
      applyTrendSession();
    }
  }

  function fillTrendSessionSelect() {
    if (!gexHistorySession) return;
    gexHistorySession.innerHTML = "";
    var cur = document.createElement("option");
    cur.value = "";
    cur.textContent = trendAuto ? "Latest recorded" : "Current session";
    gexHistorySession.appendChild(cur);
    var today = todayET();
    var listed = false;
    trendSessions.forEach(function (s) {
      var o = document.createElement("option");
      o.value = s.session;
      o.textContent = sessionLabel(s.session) + (s.session === today ? " \u00b7 today" : "");
      gexHistorySession.appendChild(o);
      if (s.session === trendPick) listed = true;
    });
    // Picked from the flow card, a day this chart has no readings for: keep
    // it selectable and visible rather than silently showing something else.
    if (trendPick && !listed) {
      var extra = document.createElement("option");
      extra.value = trendPick;
      extra.textContent = sessionLabel(trendPick) + " \u00b7 no readings";
      gexHistorySession.appendChild(extra);
    }
    gexHistorySession.value = trendPick;
  }

  var trendDrawn = null;       // the session applyTrendSession last set up ("" = live)
  function applyTrendSession() {
    var shown = trendShownSession();
    trendDrawn = shown;
    fillTrendSessionSelect();
    if (!shown) {
      pastGexHistory = null;
      renderGexHistoryChart();
      return;
    }
    if (pastGexHistory && pastGexHistory.session === shown && pastGexHistory.key === trendSessionsKey) {
      renderGexHistoryChart();
      return;
    }
    var key = trendSessionsKey;
    var parts = key.split(":");
    var q = "symbol=" + encodeURIComponent(parts[0]) + "&root=" + encodeURIComponent(parts[1]) +
      "&expiration=" + encodeURIComponent(shown) + "&session=" + encodeURIComponent(shown);
    pastGexHistory = { session: shown, key: key, points: null }; // loading
    renderGexHistoryChart();
    var stillShown = function () { return key === trendSessionsKey && trendShownSession() === shown; };
    fetch("/api/m/gex/gex-history?" + q, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (!stillShown() || !pastGexHistory || pastGexHistory.session !== shown) return;
        pastGexHistory.points = (data && Array.isArray(data.points) ? data.points : [])
          .filter(function (p) { return typeof p.tsMs === "number" && inCashSession(p.tsMs); });
        renderGexHistoryChart();
      });
  }

  if (gexHistorySession) {
    gexHistorySession.addEventListener("change", function () {
      trendPick = gexHistorySession.value;
      applyTrendSession();
      document.dispatchEvent(new CustomEvent("gex:session-pick", { detail: { session: trendPick, from: "trend" } }));
    });
  }
  document.addEventListener("gex:session-pick", function (ev) {
    var d = ev && ev.detail;
    if (!d || d.from === "trend" || typeof d.session !== "string") return;
    trendPick = d.session;
    applyTrendSession();
  });

  // During market hours the live session is the default, including in a tab
  // left open (operator, 2026-09-26). At the open a picked day is released
  // and the day list re-read (it gains the day just finished); flow.js does
  // the same for its card. A pick made *during* the session stays put, so a
  // past day can be compared against today without being pulled back. The
  // weekend fallback ends on its own at midnight Monday — this also notices
  // that, redrawing only when what should be shown has actually changed.
  var trendMarketWasOpen = isMarketHoursET();
  setInterval(function () {
    var open = isMarketHoursET();
    var opened = open && !trendMarketWasOpen;
    trendMarketWasOpen = open;
    if (opened) {
      trendPick = "";
      if (trendSessionsKey) {
        trendSessionsKey = ""; // forces syncTrendSelection to re-read the day list
        syncTrendSelection({ symbol: S.params.symbol, root: S.params.root, expiration: S.params.expiration });
        return;
      }
    }
    if (trendDrawn !== null && trendShownSession() !== trendDrawn) applyTrendSession();
  }, 60000);

  // Session-trend chart: the stored GEX time series plotted over
  // the session, read via /api/m/gex/gex-history. The same data already fed the AI
  // persona's trend summary — this is the first user-facing
  // view of it.

  function showGexHistoryTooltip(ev, p) {
    if (!gexHistoryTooltip) return;
    gexHistoryTooltip.innerHTML = "";
    var strong = el("div", "row");
    strong.appendChild(el("span", "strong", etClock(p.tsMs) + " ET"));
    gexHistoryTooltip.appendChild(strong);

    function row2(labelText, value, decimals, dotColor) {
      if (value === null || value === undefined) return;
      var r = el("div", "row");
      var key = el("span", "key");
      if (dotColor) {
        var dot = el("span", "dot");
        dot.style.background = dotColor;
        key.appendChild(dot);
      }
      key.appendChild(document.createTextNode(labelText));
      r.appendChild(key);
      r.appendChild(el("span", "strong", fmtNum(value, decimals)));
      gexHistoryTooltip.appendChild(r);
    }
    row2("Spot", p.spot, 2, "var(--text-secondary)");
    row2("Gamma flip", p.gammaFlip, 2, "var(--good)");
    row2("Call wall", p.callWall, 0, "var(--pos)");
    row2("Put wall", p.putWall, 0, "var(--neg)");
    if (p.netGex !== null && p.netGex !== undefined) {
      var netRow = el("div", "row");
      netRow.appendChild(el("span", "key", "Net GEX"));
      netRow.appendChild(el("span", "strong", fmtCompact(p.netGex, { prefix: "$", forceSign: true })));
      gexHistoryTooltip.appendChild(netRow);
    }

    gexHistoryTooltip.classList.add("visible");
    positionTooltipEl(gexHistoryTooltip, ev);
  }
  function positionGexHistoryTooltip(ev) { positionTooltipEl(gexHistoryTooltip, ev); }
  function hideGexHistoryTooltip() {
    if (gexHistoryTooltip) gexHistoryTooltip.classList.remove("visible");
  }

  // A hole longer than this is drawn as a break in the line rather than
  // connected — matches the persona's own gap notice, and for the same
  // reason: snapshots are only recorded while somebody has the combo open, so
  // a combo watched 09:30-10:00 and again at 15:30 is two clusters and a
  // five-hour hole. Drawing a straight line across it would show a drift that
  // nobody observed.
  var GEX_HIST_GAP_MS = 15 * 60 * 1000;

  function renderGexHistoryChart() {
    if (!gexHistorySvg) return;
    gexHistorySvg.innerHTML = "";
    if (gexHistoryLegend) {
      gexHistoryLegend.innerHTML =
        '<span class="item"><span class="line-swatch" style="background:var(--text-secondary)"></span>Spot</span>' +
        '<span class="item"><span class="line-swatch" style="background:var(--good)"></span>Gamma flip</span>' +
        '<span class="item"><span class="line-swatch" style="background:var(--pos)"></span>Call wall</span>' +
        '<span class="item"><span class="line-swatch" style="background:var(--neg)"></span>Put wall</span>';
    }

    var past = trendShownSession();
    var source = past ? pastGexHistory : latestGexHistory;
    var points = source && Array.isArray(source.points) ? source.points : [];
    if (gexHistoryHint) {
      gexHistoryHint.textContent = past
        ? sessionLabel(past) + " 0DTE" + (trendAuto ? " \u00b7 latest recorded session" : "") + " \u00b7 lower pane: net GEX"
        : "this session \u00b7 lower pane: net GEX";
    }
    if (points.length === 0) {
      if (gexHistoryPlaceholder) {
        gexHistoryPlaceholder.style.display = "";
        gexHistoryPlaceholder.textContent = !past
          ? "No history yet for this session \u2014 check back after a few refreshes."
          : source && source.points === null ? "Loading " + sessionLabel(past) + "\u2026"
          : "No readings were recorded for " + sessionLabel(past) + ".";
      }
      return;
    }
    if (gexHistoryPlaceholder) gexHistoryPlaceholder.style.display = "none";

    var W = 960;
    var scale = (gexHistorySvg.getBoundingClientRect().width || W) / W;
    // As tall as the by-strike chart (strikes.js, 960 x 420), which it sits
    // beside from 1600px wide.
    var H = 420;
    gexHistorySvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var tickFs = Math.max(10, Math.min(30, Math.round(11 / scale)));
    gexHistorySvg.style.setProperty("--tick-fs", tickFs + "px");
    gexHistorySvg.style.setProperty("--marker-fs", tickFs + "px");

    var padL = Math.max(56, Math.round(tickFs * 3.6)), padR = 16, padT = 16;
    var padB = Math.max(24, Math.round(tickFs * 1.7));
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    // Net GEX gets its own pane, same idea as the price chart's volume pane:
    // dollars and index points share no axis, so a shared scale would flatten
    // one of them. Only reserved when at least one reading actually has it —
    // an older schema or a run of failed refreshes can leave it null.
    var hasNet = points.some(function (p) { return p.netGex !== null && p.netGex !== undefined; });
    var netGap = hasNet ? Math.round(tickFs * 0.7) : 0;
    var netH = hasNet ? Math.round(plotH * 0.22) : 0;
    var priceH = plotH - netH - netGap;
    var netTop = padT + priceH + netGap;
    var netMid = netTop + netH / 2;

    var t0 = points[0].tsMs, t1 = points[points.length - 1].tsMs;
    if (t1 === t0) t1 = t0 + 1;
    function xOf(tsMs) { return padL + ((tsMs - t0) / (t1 - t0)) * plotW; }

    var lo = Infinity, hi = -Infinity;
    ["spot", "gammaFlip", "callWall", "putWall"].forEach(function (key) {
      points.forEach(function (p) {
        var v = p[key];
        if (v === null || v === undefined) return;
        lo = Math.min(lo, v);
        hi = Math.max(hi, v);
      });
    });
    if (lo === Infinity) { lo = 0; hi = 1; }
    var pricePad = (hi - lo) * 0.08 || 1;
    lo -= pricePad; hi += pricePad;
    function yOf(v) { return padT + priceH - ((v - lo) / (hi - lo)) * priceH; }

    var step = niceStep((hi - lo) / 4);
    for (var v = Math.ceil(lo / step) * step; v <= hi; v += step) {
      var gy = yOf(v);
      gexHistorySvg.appendChild(svgEl("line", { class: "gridline", x1: padL, x2: W - padR, y1: gy, y2: gy }));
      var gLabel = svgEl("text", { class: "tick-label", x: padL - Math.round(tickFs * 0.8), y: gy + Math.round(tickFs / 3), "text-anchor": "end" });
      gLabel.textContent = fmtNum(v, 0);
      gexHistorySvg.appendChild(gLabel);
    }

    var xAxisY = (hasNet ? netTop + netH : padT + priceH) + Math.round(tickFs * 1.5);
    var labelEvery = Math.max(1, Math.ceil(points.length / 8));
    points.forEach(function (p, i) {
      if (i % labelEvery !== 0 && i !== points.length - 1) return;
      var lbl = svgEl("text", { class: "tick-label", x: xOf(p.tsMs), y: xAxisY, "text-anchor": "middle" });
      lbl.textContent = etClock(p.tsMs);
      gexHistorySvg.appendChild(lbl);
    });

    function drawSeries(pick, color) {
      var segs = buildLineSegments(points, pick, function (prev, cur) {
        return cur.tsMs - prev.tsMs >= GEX_HIST_GAP_MS;
      });
      segs.forEach(function (seg) {
        if (seg.length === 1) {
          gexHistorySvg.appendChild(svgEl("circle", {
            class: "series-point", cx: xOf(seg[0].item.tsMs), cy: yOf(seg[0].v), r: 3, fill: color,
          }));
          return;
        }
        var d = segmentsToPath([seg], function (p) { return xOf(p.tsMs); }, yOf);
        gexHistorySvg.appendChild(svgEl("path", { class: "series-line", d: d, stroke: color }));
      });
    }
    drawSeries(function (p) { return p.spot; }, "var(--text-secondary)");
    drawSeries(function (p) { return p.gammaFlip; }, "var(--good)");
    drawSeries(function (p) { return p.callWall; }, "var(--pos)");
    drawSeries(function (p) { return p.putWall; }, "var(--neg)");

    var band = points.length > 1 ? plotW / (points.length - 1) : plotW;
    if (hasNet) {
      gexHistorySvg.appendChild(svgEl("line", { class: "gridline", x1: padL, x2: W - padR, y1: netMid, y2: netMid }));
      var netMax = 0;
      points.forEach(function (p) {
        if (p.netGex !== null && p.netGex !== undefined) netMax = Math.max(netMax, Math.abs(p.netGex));
      });
      if (netMax === 0) netMax = 1;
      var netLabel = svgEl("text", { class: "tick-label", x: padL - Math.round(tickFs * 0.8), y: netTop + Math.round(tickFs / 3), "text-anchor": "end" });
      netLabel.textContent = fmtCompact(netMax, { prefix: "$" });
      gexHistorySvg.appendChild(netLabel);

      var barW = Math.max(1, Math.min(6, band - 1));
      points.forEach(function (p) {
        if (p.netGex === null || p.netGex === undefined) return;
        var h = Math.max(1, (Math.abs(p.netGex) / netMax) * (netH / 2));
        var up = p.netGex >= 0;
        gexHistorySvg.appendChild(svgEl("rect", {
          class: "vol-bar", x: xOf(p.tsMs) - barW / 2, y: up ? netMid - h : netMid,
          width: barW, height: h, fill: up ? "var(--pos)" : "var(--neg)",
        }));
      });
    }

    // One hit band per reading, spanning the full plot height (both panes),
    // showing everything from that one reading together. Snapping hover to a
    // single line would miss whichever series the pointer isn't directly
    // over; drawn last so it sits above the bars/lines it covers.
    points.forEach(function (p) {
      var x = xOf(p.tsMs);
      var hit = svgEl("rect", {
        x: Math.max(padL, x - band / 2), y: padT,
        width: Math.min(band, plotW), height: priceH + netGap + netH,
        fill: "transparent", tabindex: "0",
      });
      hit.addEventListener("pointerenter", function (ev) { showGexHistoryTooltip(ev, p); });
      hit.addEventListener("pointermove", positionGexHistoryTooltip);
      hit.addEventListener("pointerleave", hideGexHistoryTooltip);
      hit.addEventListener("focus", function (ev) { showGexHistoryTooltip(ev, p); });
      hit.addEventListener("blur", hideGexHistoryTooltip);
      gexHistorySvg.appendChild(hit);
    });
  }

  G.loadGexHistory = loadGexHistory;
  G.renderGexHistoryChart = renderGexHistoryChart;
})();
