// Option volume: contracts traded and flow GEX (gamma × volume), by strike,
// by expiration, and as a rate over the session. Moved here from the GEX tab
// (gex/web/dashboard.js) on 2026-10-13, when volume became the Flow tab's;
// the charts and the rules below are the ones that grew up there.
//
// Data: /api/m/flow/option-volume is the volume part of the GEX tab's stored
// snapshot (core/snapshot.volume_view). When it is missing or older than
// STALE_MS this asks /api/m/gex/refresh to rebuild it (throttled server-side,
// so this and the GEX tab polling together still make one provider call),
// then reads it again. The rate chart reads /api/m/flow/volume-history, the
// per-strike readings stored with each snapshot, and draws spot over it
// from /api/m/gex/gex-history.
//
// It follows the shell's selection (web/js/selection.js): read once at start
// with OpenDashboard.selection(), then the `od:selection` event. It polls
// only while the Flow tab is on screen.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;
  var fmtCompact = OpenDashboard.util.fmtCompact;
  var etClock = OpenDashboard.util.etClock;
  var sessionLabel = OpenDashboard.util.sessionLabel;

  var chartSvg = document.getElementById("volChart");
  // Fresh JS against cached HTML: no section, nothing to do.
  if (!chartSvg) return;
  var panel = document.getElementById("panel-flow");
  var content = document.getElementById("volContent");
  var empty = document.getElementById("volEmpty");
  var subtitle = document.getElementById("volSubtitle");
  var statusEl = document.getElementById("volStatus");
  var statRow = document.getElementById("volStats");
  var allExpirationsCheck = document.getElementById("volAllExpirations");
  var strikeRangeSel = document.getElementById("volStrikeRange");
  var measureSel = document.getElementById("volMeasure");
  var sidesSel = document.getElementById("volSides");
  var strikeTitle = document.getElementById("volStrikeTitle");
  var legend = document.getElementById("volLegend");
  var tooltip = document.getElementById("volTooltip");
  var heatmapSvg = document.getElementById("volHeatmap");
  var heatmapPlaceholder = document.getElementById("volHeatmapPlaceholder");
  var heatmapLegend = document.getElementById("volHeatmapLegend");
  var heatmapLegendMax = document.getElementById("volHeatmapLegendMax");
  var heatmapTooltip = document.getElementById("volHeatmapTooltip");
  var flowSvg = document.getElementById("volFlow");
  var flowPlaceholder = document.getElementById("volFlowPlaceholder");
  var flowSideSel = document.getElementById("volFlowSide");
  var flowSessionSel = document.getElementById("volFlowSession");
  var flowHint = document.getElementById("volFlowHint");
  var flowTooltip = document.getElementById("volFlowTooltip");
  var flowLegend = document.getElementById("volFlowLegend");
  var flowLegendMin = document.getElementById("volFlowLegendMin");
  var flowLegendMax = document.getElementById("volFlowLegendMax");

  var REFRESH_MS = 15000;
  // Older than this, the snapshot is rebuilt: the GEX tab's own rule
  // (STALE_SNAPSHOT_MS there), so the two agree on when a refresh is due.
  var STALE_MS = 60000;
  var TOOLTIP_GAP = 14;

  var selection = null;
  var params = { symbol: "", root: "", expiration: "" };
  var latest = null;            // the volume view on screen
  var loadSeq = 0;
  var measure = "volume";       // "volume" | "gexVol"
  var sides = "net";            // "net" | "abs" | "split"
  var barsLayout = "vertical";  // "vertical" | "horizontal" (strikes down the side)
  var flowSide = "all";         // "all" | "calls" | "puts" | "net"
  var liveSpot = null;          // {points} from gex-history, the current session
  // The session picker. A past session is that day's 0DTE, the combo
  // recorded every day.
  var sessions = [];            // [{session, ...}] newest first
  var sessionsKey = "";         // "SYMBOL:ROOT" the list belongs to
  var comboKey = "";            // the selection the pick belongs to
  var pick = "";                // picked session; "" = the current one
  var auto = false;             // showing the latest recorded day on our own
  var past = null;              // {session, key, frames|null, points|null}
  var drawnSession = null;      // what applySession last set up ("" = live)

  // ---- formatting ------------------------------------------------------

  function etPart(parts, type) {
    for (var i = 0; i < parts.length; i++) if (parts[i].type === type) return parts[i].value;
    return "";
  }

  function isFuture() { return (params.symbol || "").charAt(0) === "/"; }

  // New York's date, never the viewer's; a future's day starts at 18:00 ET
  // the evening before (core/sessions.py).
  function todayET() {
    var fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour12: false,
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
    });
    var now = Date.now();
    var parts = fmt.formatToParts(new Date(now));
    if (isFuture() && parseInt(etPart(parts, "hour"), 10) % 24 >= 18) {
      parts = fmt.formatToParts(new Date(now + 12 * 3600 * 1000));
    }
    return etPart(parts, "year") + "-" + etPart(parts, "month") + "-" + etPart(parts, "day");
  }

  // Fits inside a heatmap cell: at most one decimal, none from 10 up. The
  // tier thresholds are 999.5 so a value that rounds up changes tier with it.
  function fmtCellValue(n) {
    if (n === null || n === undefined || isNaN(n)) return null;
    var abs = Math.abs(n);
    var sign = n < 0 ? "-" : "";
    function m(v) { return v >= 9.95 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toFixed(1); }
    if (abs >= 999.5e6) return sign + m(abs / 1e9) + "B";
    if (abs >= 999.5e3) return sign + m(abs / 1e6) + "M";
    if (abs >= 999.5) return sign + m(abs / 1e3) + "K";
    return sign + String(Math.round(abs));
  }

  function fmtNum(n, decimals) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    return n.toLocaleString(undefined, { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  }

  // Equities list 2.5- and 0.5-wide strikes; show a fraction only where
  // the strike has one.
  function fmtStrike(v) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    return fmtNum(v, Number.isInteger(v) ? 0 : Number.isInteger(v * 10) ? 1 : 2);
  }

  // ---- market clock ----------------------------------------------------

  function isMarketHoursET() {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date());
    var day = etPart(parts, "weekday");
    var minutes = (parseInt(etPart(parts, "hour"), 10) % 24) * 60 + parseInt(etPart(parts, "minute"), 10);
    if (isFuture()) {
      // Sunday 18:00 to Friday 17:00 ET, less 17:00-18:00 each day.
      if (day === "Sat" || (day === "Sun" && minutes < 18 * 60)) return false;
      if (day === "Fri" && minutes >= 17 * 60) return false;
      return minutes < 17 * 60 || minutes >= 18 * 60;
    }
    // Stocks: any weekday time, and Sunday from 20:00 (the overnight session).
    return day !== "Sat" && (day !== "Sun" || minutes >= 20 * 60);
  }

  function isWeekendET() {
    var wd = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short" }).format(new Date());
    return wd === "Sat" || wd === "Sun";
  }

  // Which readings are drawn, today and past days alike: regular hours,
  // 09:30-16:00 ET (the 16:00 reading included), unless the app's Extended
  // hours switch is on (js/hours.js). Futures too.
  function inHours(ms) { return OpenDashboard.hours.shows(ms, true); }

  // Its tab and its sub-tab (Option volume) both on screen.
  function onScreen() {
    return document.visibilityState === "visible" && !chartSvg.closest("[hidden]");
  }

  // ---- loading ---------------------------------------------------------

  function qs(p) {
    return "symbol=" + encodeURIComponent(p.symbol) +
      "&root=" + encodeURIComponent(p.root) +
      "&expiration=" + encodeURIComponent(p.expiration);
  }

  function isStale(view) {
    var asOf = view && view.asOf ? new Date(view.asOf).getTime() : 0;
    if (!asOf) return true;
    var age = Date.now() - asOf;
    return age >= 0 && age > STALE_MS;   // negative: the viewer's clock trails
  }

  /** The stored volume view, or null when there is none yet. */
  function fetchView(query) {
    return fetch("/api/m/flow/option-volume?" + query, { cache: "no-store" }).then(function (res) {
      if (res.status === 404) return null;
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (res.ok) return body;
        var e = new Error(body.error || body.reason || ("HTTP " + res.status));
        e.status = res.status;
        throw e;
      });
    });
  }

  /** Asks the GEX tab's route to rebuild the snapshot. Resolves to the
   *  reason it couldn't, or "". */
  function refresh(query) {
    return fetch("/api/m/gex/refresh?" + query, { cache: "no-store" })
      .then(function (res) {
        if (res.ok) return "";
        return res.json().catch(function () { return {}; }).then(function (b) {
          return b.reason || b.error || "HTTP " + res.status;
        });
      })
      .catch(function () { return "couldn't reach the server"; });
  }

  function setStatus(text, isError) {
    statusEl.textContent = text;
    statusEl.title = text;
    statusEl.classList.toggle("error", !!isError);
  }

  function showEmpty(msg) {
    content.style.display = "none";
    empty.style.display = "";
    empty.textContent = msg;
  }

  function load() {
    if (!params.expiration) return;
    var seq = ++loadSeq;
    var query = qs(params);
    var failure = "";
    if (!latest) setStatus("Loading…");
    fetchView(query)
      .then(function (view) {
        if (view && !isStale(view)) return view;
        return refresh(query).then(function (why) {
          failure = why;
          return fetchView(query);
        });
      })
      .then(function (view) {
        if (seq !== loadSeq) return;
        if (!view) {
          if (!latest) showEmpty(failure ? "Couldn't load option volume: " + failure : "No data for this selection yet.");
          setStatus(failure ? "Couldn't refresh: " + failure : "", !!failure);
          return;
        }
        render(view);
        setStatus(failure ? "Couldn't refresh: " + failure + " — showing the last stored snapshot" : "", !!failure);
      })
      .catch(function (err) {
        if (seq !== loadSeq) return;
        if (err.status === 503) {
          latest = null;
          showEmpty("Connect a provider for option chains (the Connections tab) to see option volume.");
          setStatus("");
          return;
        }
        var why = err instanceof TypeError ? "couldn't reach the server" : err.message;
        if (latest) setStatus("Couldn't refresh: " + why + " — showing cached data", true);
        else { showEmpty("Couldn't load option volume: " + why); setStatus(""); }
      });
    loadLiveSeries({ symbol: params.symbol, root: params.root, expiration: params.expiration });
  }

  /** The current session's readings and spot, for the rate chart. */
  var liveFrames = [];
  function loadLiveSeries(p) {
    syncSessions(p);
    var query = qs(p);
    fetch("/api/m/flow/volume-history?" + query, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (qs(params) !== query) return;   // the selection moved on
        liveFrames = parseReadings(data);
        renderFlow();
      });
    fetch("/api/m/gex/gex-history?" + query, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (qs(params) !== query) return;
        liveSpot = data && Array.isArray(data.points) ? data : null;
        if (liveFrames.length) renderFlow();
      });
  }

  /** Server readings -> [{tMs, byStrike: Map(strike -> {c, p})}], oldest first. */
  function parseReadings(data) {
    if (!data || !Array.isArray(data.readings)) return [];
    return data.readings
      .map(function (reading) {
        if (typeof reading.tsMs !== "number" || !Array.isArray(reading.strikes)) return null;
        var byStrike = new Map();
        reading.strikes.forEach(function (r) {
          if (typeof r.strike !== "number") return;
          byStrike.set(r.strike, { c: r.callVolume || 0, p: r.putVolume || 0 });
        });
        return byStrike.size ? { tMs: reading.tsMs, byStrike: byStrike } : null;
      })
      .filter(Boolean)
      .sort(function (a, b) { return a.tMs - b.tMs; });
  }

  // ---- the session picker ----------------------------------------------
  //
  // One picker across the page: a day picked here, on the aggressor-flow
  // card or on the GEX tab's session trend moves all three
  // (`gex:session-pick`). With nothing picked the rate chart shows the
  // current session, except when there is none (a weekend, or a future's
  // close): then the latest recorded day, and it says so. A new selection
  // in the shell releases the pick.

  function shownSession() {
    auto = false;
    if (pick) return pick;
    if ((isFuture() ? !isMarketHoursET() : isWeekendET()) && sessions.length) {
      auto = true;
      return sessions[0].session;
    }
    return "";
  }

  function syncSessions(p) {
    var ck = p.symbol + ":" + p.root + ":" + p.expiration;
    var key = p.symbol + ":" + p.root;
    if (ck !== comboKey) {
      if (comboKey) pick = "";   // a real change of selection, not a poll
      comboKey = ck;
    }
    if (key === sessionsKey) { applySession(); return; }
    sessionsKey = key;
    sessions = [];
    past = null;
    fillSessionSelect();
    fetch("/api/m/gex/gex-sessions?symbol=" + encodeURIComponent(p.symbol) + "&root=" + encodeURIComponent(p.root), { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (key !== sessionsKey) return;
        sessions = ((data && data.sessions) || []).filter(function (s) { return /^\d{4}-\d{2}-\d{2}$/.test(s.session); });
        applySession();
      });
  }

  function fillSessionSelect() {
    if (!flowSessionSel) return;
    flowSessionSel.innerHTML = "";
    var cur = el("option", "", auto ? "Latest recorded" : "Current session");
    cur.value = "";
    flowSessionSel.appendChild(cur);
    var today = todayET();
    var listed = false;
    sessions.forEach(function (s) {
      var o = el("option", "", sessionLabel(s.session) + (s.session === today ? " · today" : ""));
      o.value = s.session;
      flowSessionSel.appendChild(o);
      if (s.session === pick) listed = true;
    });
    // Picked elsewhere, a day with no readings here: keep it visible rather
    // than silently show something else.
    if (pick && !listed) {
      var extra = el("option", "", sessionLabel(pick) + " · no readings");
      extra.value = pick;
      flowSessionSel.appendChild(extra);
    }
    flowSessionSel.value = pick;
  }

  function applySession() {
    var shown = shownSession();
    drawnSession = shown;
    fillSessionSelect();
    if (!shown) { past = null; renderFlow(); return; }
    if (past && past.session === shown && past.key === sessionsKey) { renderFlow(); return; }
    var key = sessionsKey;
    var parts = key.split(":");
    var q = "symbol=" + encodeURIComponent(parts[0]) + "&root=" + encodeURIComponent(parts[1]) +
      "&expiration=" + encodeURIComponent(shown) + "&session=" + encodeURIComponent(shown);
    past = { session: shown, key: key, frames: null, points: null };
    var mine = past;
    renderFlow();
    fetch("/api/m/flow/volume-history?" + q, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (past !== mine) return;
        mine.frames = parseReadings(data);
        renderFlow();
      });
    fetch("/api/m/gex/gex-history?" + q, { cache: "no-store" })
      .then(function (res) { return res.json(); })
      .catch(function () { return null; })
      .then(function (data) {
        if (past !== mine) return;
        mine.points = (data && Array.isArray(data.points) ? data.points : [])
          .filter(function (p) { return typeof p.tsMs === "number"; });
        renderFlow();   // its spot line and close band come from this
      });
  }

  if (flowSessionSel) {
    flowSessionSel.addEventListener("change", function () {
      pick = flowSessionSel.value;
      applySession();
      document.dispatchEvent(new CustomEvent("gex:session-pick", { detail: { session: pick, from: "volume" } }));
    });
  }
  document.addEventListener("gex:session-pick", function (ev) {
    var d = ev && ev.detail;
    if (!d || d.from === "volume" || typeof d.session !== "string") return;
    pick = d.session;
    if (sessionsKey) applySession();
  });

  // At the open a picked day is released and the day list re-read, as on the
  // other two charts; a pick made during the session stays. This also
  // notices the weekend fallback ending at midnight Monday.
  var marketWasOpen = isMarketHoursET();
  setInterval(function () {
    var open = isMarketHoursET();
    var opened = open && !marketWasOpen;
    marketWasOpen = open;
    if (opened) {
      pick = "";
      if (sessionsKey) {
        sessionsKey = "";
        syncSessions({ symbol: params.symbol, root: params.root, expiration: params.expiration });
        return;
      }
    }
    if (drawnSession !== null && shownSession() !== drawnSession) applySession();
  }, 60000);

  // ---- tooltips ----------------------------------------------------------

  /** Beside the pointer and inside its own card: flip to the other side
   *  first (so it doesn't cover what it describes), clamp only when it fits
   *  on neither. Every measurement is read before any style is written. */
  function positionTooltipEl(tip, ev) {
    var card = tip.parentNode.getBoundingClientRect();
    var w = tip.offsetWidth;
    var h = tip.offsetHeight;
    var px = ev.clientX - card.left;
    var py = ev.clientY - card.top;
    var x = px + TOOLTIP_GAP;
    if (x + w > card.width) x = px - TOOLTIP_GAP - w;
    if (x < 0) x = Math.max(0, Math.min(px + TOOLTIP_GAP, card.width - w));
    var y = py + TOOLTIP_GAP;
    if (y + h > card.height) y = py - TOOLTIP_GAP - h;
    if (y < 0) y = Math.max(0, Math.min(py + TOOLTIP_GAP, card.height - h));
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }

  function tipRow(tip, labelText, valueText, dotColor) {
    var r = el("div", "row");
    var key = el("span", "key");
    if (dotColor) {
      var dot = el("span", "dot");
      dot.style.background = dotColor;
      key.appendChild(dot);
    }
    key.appendChild(document.createTextNode(labelText));
    r.appendChild(key);
    r.appendChild(el("span", "strong", valueText));
    tip.appendChild(r);
  }

  var hovered = null;
  function hover(tip, shape, ev, fill) {
    if (hovered) hovered.classList.remove("hovered");
    hovered = shape;
    shape.classList.add("hovered");
    tip.innerHTML = "";
    fill();
    tip.classList.add("visible");
    positionTooltipEl(tip, ev);
  }
  function unhover(tip) {
    tip.classList.remove("visible");
    if (hovered) { hovered.classList.remove("hovered"); hovered = null; }
  }
  function bindTip(shape, tip, fill) {
    shape.setAttribute("tabindex", "0");
    shape.addEventListener("pointerenter", function (ev) { hover(tip, shape, ev, fill); });
    shape.addEventListener("pointermove", function (ev) { positionTooltipEl(tip, ev); });
    shape.addEventListener("pointerleave", function () { unhover(tip); });
    shape.addEventListener("focus", function (ev) { hover(tip, shape, ev, fill); });
    shape.addEventListener("blur", function () { unhover(tip); });
  }

  // ---- by strike -------------------------------------------------------

  function filteredStrikes(view) {
    var n = parseInt(strikeRangeSel.value, 10);
    var rows = (view.strikes || []).slice();
    if (rows.length <= n) return rows;
    rows.sort(function (a, b) { return Math.abs(a.strike - view.spot) - Math.abs(b.strike - view.spot); });
    rows = rows.slice(0, n);
    rows.sort(function (a, b) { return a.strike - b.strike; });
    return rows;
  }

  /** What the by-strike chart draws. Volume is unsigned (contracts traded,
   *  not bought or sold), so neither measure can say direction; the caveat
   *  goes in the legend in every combination. */
  function metricConfig() {
    if (measure === "gexVol") {
      return {
        name: "Flow GEX", noun: "flow GEX", prefix: "$",
        caveat: "gamma × contracts traded today — activity, not net new positioning",
        callLabel: "Call γ × vol", putLabel: "Put γ × vol",
        getCall: function (r) { return r.callGexVolume || 0; },
        getPut: function (r) { return r.putGexVolume || 0; },
        // Summed server-side before the strike window is applied, so it
        // covers the whole chain; a sum over view.strikes would not.
        total: function (view) {
          var a = view.totalGexVolumeAbs, n = view.totalGexVolume;
          if (a === null || a === undefined || n === null || n === undefined) return null;
          if (sides === "abs") return a;
          if (sides === "net") return n;
          return { call: (a + n) / 2, put: (a - n) / 2 };
        },
      };
    }
    return {
      name: "Volume", noun: "volume", prefix: "",
      caveat: "raw contract count, not dollars — turnover, not direction: more traded ≠ more bought",
      callLabel: "Call volume", putLabel: "Put volume",
      getCall: function (r) { return r.callVolume || 0; },
      getPut: function (r) { return r.putVolume || 0; },
      total: null,
    };
  }

  function sideValue(cfg, r) {
    return sides === "abs" ? cfg.getCall(r) + cfg.getPut(r) : cfg.getCall(r) - cfg.getPut(r);
  }

  function renderStats(view) {
    statRow.innerHTML = "";
    function tile(label, value, delta) {
      var t = el("div", "stat-tile");
      t.appendChild(el("div", "label", label));
      t.appendChild(el("div", "value", value));
      if (delta) t.appendChild(el("div", "delta", delta));
      statRow.appendChild(t);
    }
    var cfg = metricConfig();
    if (cfg.total) {
      var t = cfg.total(view);
      if (t === null) tile("Total " + cfg.noun, "—", "not in this snapshot yet — refreshes within 5 min");
      else if (typeof t === "object") {
        tile("Total " + cfg.noun + " (split)", fmtCompact(t.call, { prefix: "$" }) + " / " + fmtCompact(t.put, { prefix: "$" }), "calls / puts");
      } else {
        tile((sides === "abs" ? "Total " : "Net ") + cfg.noun, fmtCompact(t, { prefix: "$", forceSign: sides === "net" }));
      }
    } else {
      // Volume has no chain-wide total in the payload; this sums the stored
      // window, and says so when that's not the whole chain.
      var sumCall = 0, sumPut = 0;
      (view.strikes || []).forEach(function (r) { sumCall += r.callVolume || 0; sumPut += r.putVolume || 0; });
      var stored = (view.strikes || []).length;
      var scope = view.strikesAvailable && view.strikesAvailable > stored
        ? "nearest " + stored + " of " + view.strikesAvailable + " strikes" : "all " + stored + " strikes";
      if (sides === "split") tile("Volume (split)", fmtNum(sumCall, 0) + " / " + fmtNum(sumPut, 0), "calls / puts · " + scope);
      else tile((sides === "abs" ? "Total" : "Net") + " volume",
        fmtCompact(sides === "abs" ? sumCall + sumPut : sumCall - sumPut, { forceSign: sides === "net" }), scope);
    }
    tile("Spot (parity-implied)", fmtNum(view.spot, 2));
  }

  function renderLegend() {
    var cfg = metricConfig();
    function item(color, text) {
      return '<span class="item"><span class="swatch" style="background:' + color + '"></span>' + text + "</span>";
    }
    if (sides === "split") legend.innerHTML = barsLayout === "horizontal"
      ? item("var(--pos)", "Calls (right)") + item("var(--neg)", "Puts (left)")
      : item("var(--pos)", "Calls (up)") + item("var(--neg)", "Puts (down)");
    else if (sides === "abs") legend.innerHTML = item("var(--pos)", cfg.name + " total (calls + puts)");
    // Which side is larger, never "bought": volume can't say who bought.
    else legend.innerHTML = item("var(--pos)", "More call " + cfg.noun) + item("var(--neg)", "More put " + cfg.noun);
    legend.innerHTML += '<span class="item hint">' + cfg.caveat + "</span>";
    strikeTitle.textContent = (sides === "abs" ? "Total " : sides === "split" ? "Split " : "Net ") + cfg.noun + " by strike";
  }

  function niceStep(roughStep) {
    var pow = Math.pow(10, Math.floor(Math.log10(roughStep)));
    var candidates = [1, 2, 2.5, 5, 10];
    var best = candidates[0] * pow;
    for (var i = 0; i < candidates.length; i++) {
      best = candidates[i] * pow;
      if (best >= roughStep) break;
    }
    return best;
  }

  function barPath(x, width, yBase, yEnd, radius) {
    var up = yEnd < yBase;
    var h = Math.abs(yBase - yEnd);
    var r = Math.min(radius, h, width / 2);
    if (r <= 0.5) {
      return "M" + x + "," + yBase + " L" + x + "," + yEnd + " L" + (x + width) + "," + yEnd + " L" + (x + width) + "," + yBase + " Z";
    }
    var s = up ? 1 : -1;   // corner rounding toward the base
    return "M" + x + "," + yBase + " L" + x + "," + (yEnd + s * r) +
      " Q" + x + "," + yEnd + " " + (x + r) + "," + yEnd +
      " L" + (x + width - r) + "," + yEnd +
      " Q" + (x + width) + "," + yEnd + " " + (x + width) + "," + (yEnd + s * r) +
      " L" + (x + width) + "," + yBase + " Z";
  }

  // barPath on its side: from xBase to xEnd, `height` tall from y.
  function hBarPath(y, height, xBase, xEnd, radius) {
    var w = Math.abs(xEnd - xBase);
    var r = Math.min(radius, w, height / 2);
    if (r <= 0.5) {
      return "M" + xBase + "," + y + " L" + xEnd + "," + y + " L" + xEnd + "," + (y + height) + " L" + xBase + "," + (y + height) + " Z";
    }
    var s = xEnd > xBase ? -1 : 1;   // corner rounding toward the base
    return "M" + xBase + "," + y + " L" + (xEnd + s * r) + "," + y +
      " Q" + xEnd + "," + y + " " + xEnd + "," + (y + r) +
      " L" + xEnd + "," + (y + height - r) +
      " Q" + xEnd + "," + (y + height) + " " + (xEnd + s * r) + "," + (y + height) +
      " L" + xBase + "," + (y + height) + " Z";
  }

  // The GEX tab's horizontal by-strike chart (gex/web/strikes.js): strikes
  // down the left, highest at the top, the value along the bottom.
  function renderChartHorizontal(view, rows, cfg, maxVal) {
    var isAbs = sides === "abs", isSplit = sides === "split";
    var n = rows.length;
    var W = 960;
    var padL = 56, padR = 72, padT = 8, padB = 24;
    var plotW = W - padL - padR;
    var plotH = Math.max(200, n * Math.max(3, Math.min(16, 960 / n)));
    var band = plotH / n;
    var H = padT + plotH + padB;
    chartSvg.setAttribute("viewBox", "0 0 " + W + " " + H);

    var xZero = isAbs ? padL : padL + plotW / 2;
    var xScale = isAbs ? plotW : plotW / 2;
    function xOf(v) { return xZero + (v / maxVal) * xScale; }
    var barH = Math.max(1, Math.min(14, band - 2));
    function yTop(i) { return padT + (n - 1 - i) * band + (band - barH) / 2; }
    function yCenter(i) { return padT + (n - 1 - i) * band + band / 2; }

    var step = niceStep(maxVal / 3);
    for (var v = 0; v <= maxVal; v += step) {
      [v].concat(v > 0 && !isAbs ? [-v] : []).forEach(function (gv) {
        var gx = xOf(gv);
        chartSvg.appendChild(svgEl("line", { class: "gridline", x1: gx, x2: gx, y1: padT, y2: padT + plotH }));
        var label = svgEl("text", { class: "tick-label", x: gx, y: H - padB + 14, "text-anchor": "middle" });
        label.textContent = isSplit ? fmtCompact(Math.abs(gv), { prefix: cfg.prefix })
          : fmtCompact(gv, { prefix: cfg.prefix, forceSign: gv !== 0 && !isAbs });
        chartSvg.appendChild(label);
      });
    }
    chartSvg.appendChild(svgEl("line", { class: "axis-line", x1: xZero, x2: xZero, y1: padT, y2: padT + plotH }));

    function addBar(r, i, value, color) {
      var path = svgEl("path", { class: "bar", d: hBarPath(yTop(i), barH, xZero, xOf(value), 4), fill: color });
      bindTip(path, tooltip, function () { fillBarTip(r, cfg); });
      chartSvg.appendChild(path);
    }
    rows.forEach(function (r, i) {
      if (isSplit) {
        addBar(r, i, cfg.getCall(r), "var(--pos)");
        addBar(r, i, -cfg.getPut(r), "var(--neg)");
        return;
      }
      var val = sideValue(cfg, r);
      addBar(r, i, val, isAbs || val >= 0 ? "var(--pos)" : "var(--neg)");
    });

    var labelEvery = Math.max(1, Math.ceil(14 / band));
    rows.forEach(function (r, i) {
      if (i % labelEvery !== 0) return;
      var label = svgEl("text", { class: "tick-label", x: padL - 8, y: yCenter(i) + 3, "text-anchor": "end" });
      label.textContent = fmtStrike(r.strike);
      chartSvg.appendChild(label);
    });

    var lo = rows[0].strike, hi = rows[n - 1].strike;
    function yOfStrike(value) {
      if (value <= lo) return yCenter(0);
      for (var i = 1; i < n; i++) {
        if (rows[i].strike >= value) {
          var prev = rows[i - 1].strike, cur = rows[i].strike;
          var t = cur === prev ? 0 : (value - prev) / (cur - prev);
          return yCenter(i - 1) + t * (yCenter(i) - yCenter(i - 1));
        }
      }
      return yCenter(n - 1);
    }
    var marks = [
      { value: view.spot, color: "var(--text-secondary)", text: "Spot" },
      { value: view.callWall, color: "var(--pos)", text: "Call wall" },
      { value: view.gammaFlip, color: "var(--good)", text: "Flip" },
      { value: view.putWall, color: "var(--neg)", text: "Put wall" },
    ].filter(function (m) {
      return m.value !== null && m.value !== undefined && m.value >= lo && m.value <= hi;
    });
    marks.forEach(function (m) { m.y = yOfStrike(m.value); m.labelY = m.y; });
    // Labels pushed down, top to bottom, so none overlap.
    marks.slice().sort(function (a, b) { return a.y - b.y; }).forEach(function (m, k, sorted) {
      if (k > 0 && m.labelY < sorted[k - 1].labelY + 12) m.labelY = sorted[k - 1].labelY + 12;
    });
    marks.forEach(function (m) {
      chartSvg.appendChild(svgEl("line", { class: "marker-line", x1: padL, x2: W - padR, y1: m.y, y2: m.y, stroke: m.color }));
      var label = svgEl("text", { class: "marker-label", x: W - padR + 6, y: m.labelY + 3, "text-anchor": "start", fill: m.color });
      label.textContent = m.text;
      chartSvg.appendChild(label);
    });
  }

  function renderChart(view) {
    var rows = filteredStrikes(view);
    chartSvg.innerHTML = "";
    if (!rows.length) return;
    var cfg = metricConfig();
    var isAbs = sides === "abs", isSplit = sides === "split";
    var W = 960, H = 420;
    var padL = 56, padR = 16, padT = 32, padB = 46;
    var plotW = W - padL - padR, plotH = H - padT - padB;

    var maxVal = 0;
    rows.forEach(function (r) {
      // Split shares one scale, so the two halves compare by height.
      maxVal = isSplit ? Math.max(maxVal, cfg.getCall(r), cfg.getPut(r))
        : Math.max(maxVal, Math.abs(sideValue(cfg, r)));
    });
    if (maxVal === 0) maxVal = 1;
    maxVal *= 1.15;

    if (barsLayout === "horizontal") { renderChartHorizontal(view, rows, cfg, maxVal); return; }
    chartSvg.setAttribute("viewBox", "0 0 " + W + " " + H);

    var yZero = isAbs ? padT + plotH : padT + plotH / 2;
    var yScale = isAbs ? plotH : plotH / 2;
    function yOf(v) { return yZero - (v / maxVal) * yScale; }
    var n = rows.length;
    var band = plotW / n;
    var barW = Math.max(1, Math.min(24, band - 2));
    function xOf(i) { return padL + i * band + (band - barW) / 2; }
    function xCenter(i) { return padL + i * band + band / 2; }

    var step = niceStep(maxVal / 3);
    for (var v = 0; v <= maxVal; v += step) {
      [v].concat(v > 0 && !isAbs ? [-v] : []).forEach(function (gv) {
        var gy = yOf(gv);
        chartSvg.appendChild(svgEl("line", { class: "gridline", x1: padL, x2: W - padR, y1: gy, y2: gy }));
        var label = svgEl("text", { class: "tick-label", x: padL - 8, y: gy + 3, "text-anchor": "end" });
        // Split draws two positive quantities in opposite directions: the
        // axis shows magnitudes, the legend the direction.
        label.textContent = isSplit ? fmtCompact(Math.abs(gv), { prefix: cfg.prefix })
          : fmtCompact(gv, { prefix: cfg.prefix, forceSign: gv !== 0 && !isAbs });
        chartSvg.appendChild(label);
      });
    }
    chartSvg.appendChild(svgEl("line", { class: "axis-line", x1: padL, x2: W - padR, y1: yZero, y2: yZero }));

    function addBar(r, i, value, color) {
      var path = svgEl("path", { class: "bar", d: barPath(xOf(i), barW, yZero, yOf(value), 4), fill: color });
      bindTip(path, tooltip, function () { fillBarTip(r, cfg); });
      chartSvg.appendChild(path);
    }
    rows.forEach(function (r, i) {
      if (isSplit) {
        addBar(r, i, cfg.getCall(r), "var(--pos)");
        addBar(r, i, -cfg.getPut(r), "var(--neg)");
        return;
      }
      var val = sideValue(cfg, r);
      addBar(r, i, val, isAbs || val >= 0 ? "var(--pos)" : "var(--neg)");
    });

    var labelEvery = Math.max(1, Math.ceil(n / 12));
    rows.forEach(function (r, i) {
      if (i % labelEvery !== 0) return;
      var label = svgEl("text", { class: "tick-label", x: xCenter(i), y: H - padB + 14, "text-anchor": "middle" });
      label.textContent = fmtStrike(r.strike);
      chartSvg.appendChild(label);
    });

    // Prices sit between strikes on a categorical axis, so they're placed by
    // interpolating between neighbouring strikes' bands, not across the
    // strike range (uneven strike spacing would put them bars off).
    var lo = rows[0].strike, hi = rows[n - 1].strike;
    function xOfStrike(value) {
      for (var i = 1; i < n; i++) {
        if (rows[i].strike >= value) {
          var prev = rows[i - 1].strike, cur = rows[i].strike;
          var t = cur === prev ? 0 : (value - prev) / (cur - prev);
          return xCenter(i - 1) + t * (xCenter(i) - xCenter(i - 1));
        }
      }
      return xCenter(n - 1);
    }
    function marker(value, color, text, labelY) {
      if (value === null || value === undefined || value < lo || value > hi) return;
      var x = value <= lo ? xCenter(0) : xOfStrike(value);
      chartSvg.appendChild(svgEl("line", { class: "marker-line", x1: x, x2: x, y1: padT, y2: H - padB, stroke: color }));
      var m = svgEl("text", { class: "marker-label", x: x, y: labelY, "text-anchor": "middle", fill: color });
      m.textContent = text;
      chartSvg.appendChild(m);
    }
    marker(view.spot, "var(--text-secondary)", "Spot", 12);
    marker(view.callWall, "var(--pos)", "Call wall", 26);
    marker(view.gammaFlip, "var(--good)", "Flip", H - padB + 28);
    marker(view.putWall, "var(--neg)", "Put wall", H - padB + 42);
  }

  function fillBarTip(r, cfg) {
    var head = el("div", "row");
    head.appendChild(el("span", "strong", "Strike " + fmtStrike(r.strike)));
    tooltip.appendChild(head);
    if (sides === "split") {
      tipRow(tooltip, cfg.callLabel, fmtCompact(cfg.getCall(r), { prefix: cfg.prefix }), "var(--pos)");
      tipRow(tooltip, cfg.putLabel, fmtCompact(cfg.getPut(r), { prefix: cfg.prefix }), "var(--neg)");
      tipRow(tooltip, "Net (calls − puts)", fmtCompact(cfg.getCall(r) - cfg.getPut(r), { prefix: cfg.prefix, forceSign: true }));
    } else {
      var v = sideValue(cfg, r);
      tipRow(tooltip, cfg.name + " (" + (sides === "abs" ? "total" : "net") + ")",
        fmtCompact(v, { prefix: cfg.prefix, forceSign: sides !== "abs" }),
        sides === "abs" || v >= 0 ? "var(--pos)" : "var(--neg)");
    }
    if (measure !== "volume") {
      tipRow(tooltip, "Call volume", fmtNum(r.callVolume, 0));
      tipRow(tooltip, "Put volume", fmtNum(r.putVolume, 0));
    }
  }

  // ---- heatmaps (shared) -----------------------------------------------

  var MAX_HEATMAP_ROWS = 60;
  // The gap between strikes is wider than the one between a strike's call
  // and put halves, so the halves read as one strike.
  var ROW_GAP = 3;
  var SPLIT_GAP = 1;
  var COL_GAP = 2;

  function cellColor(value, maxAbs, diverging, pole) {
    if (value === undefined || value === null) return "transparent";
    var pct = Math.round(Math.min(1, Math.abs(value) / maxAbs) * 100);
    return "color-mix(in oklab, " + poleFor(value, diverging, pole) + " " + pct + "%, var(--diverge-mid))";
  }

  function poleFor(value, diverging, pole) {
    return diverging ? (value >= 0 ? "var(--pos)" : "var(--neg)") : pole;
  }

  // Cells are painted with color-mix(), which the browser never hands back,
  // so a label's black-or-white is decided by redoing the mix from the theme
  // colours. Read off the chart itself: the tokens live on .viz-root.
  function palette(sourceEl) {
    var cs = getComputedStyle(sourceEl);
    return {
      "var(--pos)": parseCssColor(cs.getPropertyValue("--pos")),
      "var(--neg)": parseCssColor(cs.getPropertyValue("--neg")),
      mid: parseCssColor(cs.getPropertyValue("--diverge-mid")),
    };
  }

  function parseCssColor(s) {
    if (!s) return null;
    s = s.trim();
    var m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(s);
    if (m) {
      var h = m[1];
      if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
      return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
    }
    m = /^rgba?\(([^)]+)\)$/i.exec(s);
    if (m) {
      var parts = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat);
      if (parts.length >= 3 && parts.slice(0, 3).every(function (v) { return !isNaN(v); })) return parts.slice(0, 3);
    }
    return null;
  }

  function labelFill(value, maxAbs, pole, pal) {
    var p = pal[pole];
    if (!p || !pal.mid) return "var(--text-primary)";
    var t = Math.min(1, Math.abs(value) / maxAbs);
    var mixed = pal.mid.map(function (m, i) { return m + (p[i] - m) * t; });
    var c = mixed.map(function (v) {
      v = Math.min(255, Math.max(0, v)) / 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    // 0.1791: where white and black text have equal contrast.
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2] > 0.1791 ? "#101010" : "#ffffff";
  }

  // Strike rows highest at the top: row order is the y-axis direction, and
  // the rate chart's spot line has to rise when spot does.
  function rowOrder(view, rows) {
    var out = rows;
    if (out.length > MAX_HEATMAP_ROWS) {
      out = out.slice()
        .sort(function (a, b) { return Math.abs(a.strike - view.spot) - Math.abs(b.strike - view.spot); })
        .slice(0, MAX_HEATMAP_ROWS);
    }
    return out.slice().sort(function (a, b) { return b.strike - a.strike; });
  }

  function nearestIndex(rows, value) {
    if (!rows.length || value === null || value === undefined || isNaN(value)) return -1;
    var best = -1, bestD = Infinity;
    rows.forEach(function (r, i) {
      var d = Math.abs(r.strike - value);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best;
  }

  /** Row-centre y for a price, interpolated between neighbouring rows.
   *  Clamped to the ends unless `noClamp`, which gives null off the chart:
   *  a line over time must break there rather than claim spot sat on the
   *  edge strike. */
  function yOfStrike(value, rows, padT, rowH, noClamp) {
    if (value === null || value === undefined || isNaN(value) || !rows.length) return null;
    function centerOf(i) { return padT + i * rowH + (rowH - ROW_GAP) / 2; }
    var top = rows[0].strike, bottom = rows[rows.length - 1].strike;   // descending
    if (value >= top) return noClamp && value > top ? null : centerOf(0);
    if (value <= bottom) return noClamp && value < bottom ? null : centerOf(rows.length - 1);
    for (var i = 1; i < rows.length; i++) {
      var cur = rows[i].strike;
      if (cur <= value) {
        var prev = rows[i - 1].strike;
        var t = cur === prev ? 0 : (value - prev) / (cur - prev);
        return centerOf(i - 1) + t * (centerOf(i) - centerOf(i - 1));
      }
    }
    return centerOf(rows.length - 1);
  }

  function rowLabels(svg, rows, spotRow, padL, padT, rowH) {
    var every = Math.max(1, Math.ceil(rows.length / 25));
    rows.forEach(function (r, ri) {
      var isSpot = ri === spotRow;   // always labelled
      if (ri % every !== 0 && !isSpot) return;
      var label = svgEl("text", {
        class: "tick-label" + (isSpot ? " spot-row-label" : ""),
        x: padL - 8, y: padT + ri * rowH + (rowH - ROW_GAP) / 2 + 3, "text-anchor": "end",
      });
      label.textContent = fmtStrike(r.strike);
      svg.appendChild(label);
    });
  }

  function spotBand(svg, spotRow, padL, padT, plotR, rowH) {
    if (spotRow < 0) return;
    svg.appendChild(svgEl("rect", {
      class: "heatmap-spot-band", x: padL - 2, y: padT + spotRow * rowH - 1,
      width: plotR - padL + 4, height: rowH - ROW_GAP + 2, rx: 2.5, ry: 2.5,
    }));
  }

  // ---- volume by expiration -----------------------------------------------

  function renderHeatmap(view) {
    var hasData = view.byExpiration && view.byExpiration.length > 0;
    heatmapPlaceholder.style.display = hasData ? "none" : "";
    heatmapSvg.style.display = hasData ? "" : "none";
    heatmapLegend.style.display = hasData ? "" : "none";
    heatmapSvg.innerHTML = "";
    if (!hasData) return;

    var rows = rowOrder(view, filteredStrikes(view));
    var exps = view.byExpiration.map(function (e) { return e.expiration; });
    var maps = {};
    var maxAbs = 0;
    view.byExpiration.forEach(function (e) {
      var m = new Map();
      e.points.forEach(function (p) { m.set(p.strike, p); });
      maps[e.expiration] = m;
    });
    rows.forEach(function (r) {
      exps.forEach(function (exp) {
        var p = maps[exp].get(r.strike);
        if (p) maxAbs = Math.max(maxAbs, p.callVolume || 0, p.putVolume || 0);
      });
    });
    if (maxAbs === 0) maxAbs = 1;
    heatmapLegendMax.textContent = fmtCompact(maxAbs);

    var W = 960;
    // Two values a row: tall enough that the halves keep their numbers.
    var H = Math.max(220, Math.min(1600, rows.length * 28 + 70));
    heatmapSvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var padL = 68, padR = 16, padT = 22, padB = 30;
    var colW = (W - padL - padR) / exps.length;
    var rowH = (H - padT - padB) / rows.length;
    var today = todayET();
    var pal = palette(heatmapSvg);

    rows.forEach(function (r, ri) {
      exps.forEach(function (exp, ci) {
        var p = maps[exp].get(r.strike) || {};
        var x = padL + ci * colW, y = padT + ri * rowH;
        var w = Math.max(0, colW - COL_GAP);
        var half = Math.max(0, (rowH - ROW_GAP - SPLIT_GAP) / 2);
        [
          { value: p.callVolume, pole: "var(--pos)", y: y },
          { value: p.putVolume, pole: "var(--neg)", y: y + half + SPLIT_GAP },
        ].forEach(function (cell) {
          var rect = svgEl("rect", {
            class: "heatmap-cell", x: x, y: cell.y, width: w, height: half, rx: 1.5, ry: 1.5,
            fill: cellColor(cell.value, maxAbs, false, cell.pole),
          });
          bindTip(rect, heatmapTooltip, function () {
            var head = el("div", "row");
            head.appendChild(el("span", "strong", "Strike " + fmtStrike(r.strike)));
            heatmapTooltip.appendChild(head);
            tipRow(heatmapTooltip, "Expiration", exp, "var(--accent-line)");
            tipRow(heatmapTooltip, "Call volume (top half)", p.callVolume == null ? "no data" : fmtCompact(p.callVolume), "var(--pos)");
            tipRow(heatmapTooltip, "Put volume (bottom half)", p.putVolume == null ? "no data" : fmtCompact(p.putVolume), "var(--neg)");
          });
          heatmapSvg.appendChild(rect);
          // Numbers only where they fit legibly; zero stays blank.
          var fs = Math.floor(Math.min(11, half * 0.66));
          var text = cell.value ? fmtCellValue(cell.value) : null;
          if (text && fs >= 7 && text.length * fs * 0.62 + 4 <= w) {
            var label = svgEl("text", {
              class: "heatmap-value", "text-anchor": "middle", "dominant-baseline": "central", "font-size": fs,
              x: x + w / 2, y: cell.y + half / 2, fill: labelFill(cell.value, maxAbs, cell.pole, pal),
            });
            label.textContent = text;
            heatmapSvg.appendChild(label);
          }
        });
      });
    });

    exps.forEach(function (exp, ci) {
      var label = svgEl("text", { class: "tick-label", x: padL + ci * colW + colW / 2, y: padT - 8, "text-anchor": "middle" });
      label.textContent = exp.slice(5) + (exp === today ? "*" : "");
      heatmapSvg.appendChild(label);
    });

    var spotRow = nearestIndex(rows, view.spot);
    rowLabels(heatmapSvg, rows, spotRow, padL, padT, rowH);
    spotBand(heatmapSvg, spotRow, padL, padT, W - padR, rowH);
    var y = yOfStrike(view.spot, rows, padT, rowH);
    if (y !== null) {
      heatmapSvg.appendChild(svgEl("line", { class: "marker-line", x1: padL, x2: W - padR, y1: y, y2: y, stroke: "var(--text-secondary)" }));
    }
  }

  // ---- volume flow: the rate over the session ----------------------------
  //
  // The derivative of the charts above: where contracts are changing hands
  // now, not where volume has ended up. Three rules are load-bearing, and
  // each silently draws a plausible but wrong chart if undone:
  //
  // - Cells are contracts per RATE_WINDOW_MIN, not raw deltas. Readings are
  //   irregular, so a raw delta draws a five-hour hole as one colossal print.
  // - A pair straddling a session reset is dropped, not differenced. The
  //   reset is detected from the data (volume collapsing past
  //   SESSION_RESET_RATIO), never a clock: SPX resets at 20:15 ET.
  // - A strike missing from either reading is blank, not zero: the stored
  //   window slides with spot, so it has no baseline.

  // Under a minute, a rate extrapolates more than 5x from one observation;
  // readings are stored every 5 minutes (server/gex_refresh.py), so nothing
  // legitimate is lost.
  var MIN_INTERVAL_MS = 60000;
  var GAP_NOTICE_MS = 900000;   // three refresh cycles: flagged as a gap
  var RATE_WINDOW_MIN = 5;
  var RATE_UNIT = "/" + RATE_WINDOW_MIN + "min";
  var SESSION_RESET_RATIO = 0.5;

  function intervalsOf(frames) {
    var out = [];
    for (var i = 1; i < frames.length; i++) {
      var a = frames[i - 1], b = frames[i];
      var sa = 0, sb = 0;
      b.byStrike.forEach(function (nowV, strike) {
        var prevV = a.byStrike.get(strike);
        if (!prevV) return;
        sa += prevV.c + prevV.p;
        sb += nowV.c + nowV.p;
      });
      if (sa > 0 && sb < sa * SESSION_RESET_RATIO) continue;
      var dtMs = b.tMs - a.tMs;
      if (dtMs < MIN_INTERVAL_MS) continue;
      var windows = dtMs / 60000 / RATE_WINDOW_MIN;
      var rates = new Map();
      b.byStrike.forEach(function (nowV, strike) {
        var prevV = a.byStrike.get(strike);
        if (!prevV) return;
        var dc = Math.max(0, nowV.c - prevV.c), dp = Math.max(0, nowV.p - prevV.p);
        rates.set(strike, { c: dc / windows, p: dp / windows, dc: dc, dp: dp });
      });
      out.push({ t0: a.tMs, t1: b.tMs, dtMin: dtMs / 60000, rates: rates, gap: dtMs > GAP_NOTICE_MS });
    }
    return out;
  }

  function flowConfig() {
    if (flowSide === "calls") return { diverging: false, pole: "var(--pos)", get: function (v) { return v.c; } };
    if (flowSide === "puts") return { diverging: false, pole: "var(--neg)", get: function (v) { return v.p; } };
    if (flowSide === "net") return { diverging: true, pole: "var(--pos)", get: function (v) { return v.c - v.p; } };
    return { diverging: false, pole: "var(--flow-all)", get: function (v) { return v.c + v.p; } };
  }

  function flowLegendStops(cfg) {
    var s0 = document.getElementById("volFlowStop0");
    var s1 = document.getElementById("volFlowStop1");
    var s2 = document.getElementById("volFlowStop2");
    if (!s0 || !s1 || !s2) return;
    s0.setAttribute("stop-color", cfg.diverging ? "var(--neg)" : "var(--diverge-mid)");
    s1.setAttribute("offset", cfg.diverging ? "50%" : "0%");
    s1.setAttribute("stop-color", "var(--diverge-mid)");
    s2.setAttribute("stop-color", cfg.diverging ? "var(--pos)" : cfg.pole);
  }

  /** A past session's rows come from its own readings, centred on where it
   *  closed: the current snapshot describes another day. */
  function pastView(frames, points) {
    if (!frames.length) return null;
    var set = new Set();
    frames.forEach(function (f) { f.byStrike.forEach(function (_, k) { set.add(k); }); });
    var strikes = Array.from(set).sort(function (a, b) { return a - b; });
    var spot = null;
    for (var i = (points || []).length - 1; i >= 0 && spot === null; i--) {
      if (typeof points[i].spot === "number") spot = points[i].spot;
    }
    if (spot === null) spot = strikes[Math.floor(strikes.length / 2)];
    return { spot: spot, strikes: strikes.map(function (k) { return { strike: k }; }) };
  }

  function renderFlow() {
    var shown = shownSession();
    var frames, view, points;
    if (shown) {
      frames = past && past.session === shown && past.frames ? past.frames : [];
      points = past && past.session === shown ? past.points : null;
    } else {
      frames = liveFrames;
      points = liveSpot && liveSpot.points;
    }
    var allFrames = frames.length;
    frames = frames.filter(function (f) { return inHours(f.tMs); });
    if (points) points = points.filter(function (p) { return typeof p.tsMs !== "number" || inHours(p.tsMs); });
    view = shown ? pastView(frames, points) : latest;
    var rows = view ? rowOrder(view, filteredStrikes(view)) : [];
    var raw = intervalsOf(frames);
    // An interval where no displayed strike printed (the overnight lull) is
    // left out rather than drawn as a dead column; judged on c + p, so the
    // side picker never changes which columns appear.
    var intervals = raw.filter(function (iv) {
      return rows.some(function (r) { var v = iv.rates.get(r.strike); return v && v.c + v.p > 0; });
    });
    // Spot at each reading, joined by exact timestamp: the server writes the
    // spot and the volume reading from the same refresh.
    var spotByTs = new Map();
    (points || []).forEach(function (p) {
      if (p && typeof p.tsMs === "number" && typeof p.spot === "number") spotByTs.set(p.tsMs, p.spot);
    });

    var hasData = intervals.length > 0 && rows.length > 0;
    flowPlaceholder.style.display = hasData ? "none" : "";
    if (!hasData) {
      flowPlaceholder.textContent = allFrames > 1 && frames.length < 2
        ? "Nothing recorded in regular hours (9:30 am to 4 pm ET)" + (shown ? "" : " yet") +
          ". Turn on Extended hours at the top to see the readings outside them."
        : shown
        ? (past && past.session === shown && past.frames === null ? "Loading " + sessionLabel(shown) + "…"
          : "No volume readings were recorded for " + sessionLabel(shown) + ".")
        : !frames.length ? "No readings yet this session — check back after the next refresh."
        : frames.length === 1 ? "One reading so far this session. The first interval appears at the next refresh, within about 5 minutes."
        : raw.length ? "No printed volume yet this session — the chart fills in once contracts start trading."
        : "No usable interval yet — the readings held sit either side of a session reset.";
    }
    flowSvg.style.display = hasData ? "" : "none";
    flowLegend.style.display = hasData ? "" : "none";
    flowSvg.innerHTML = "";
    flowHint.textContent = hasData
      ? intervals.length + " interval" + (intervals.length === 1 ? "" : "s") +
        (shown ? " · " + sessionLabel(shown) + " 0DTE" + (auto ? " (latest recorded)" : "") : " this session") +
        " · " + etClock(intervals[0].t0) + "–" + etClock(intervals[intervals.length - 1].t1) + " ET" +
        (spotByTs.size ? " · line tracks spot" : "")
      : "";
    if (!hasData) return;

    var cfg = flowConfig();
    var W = 960;
    var H = Math.max(220, Math.min(1000, rows.length * 20 + 70));
    flowSvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var padL = 68, padR = 16, padT = 22, padB = 30;
    var colW = (W - padL - padR) / intervals.length;
    var rowH = (H - padT - padB) / rows.length;

    var maxAbs = 0;
    intervals.forEach(function (iv) {
      rows.forEach(function (r) {
        var v = iv.rates.get(r.strike);
        if (v) maxAbs = Math.max(maxAbs, Math.abs(cfg.get(v)));
      });
    });
    if (maxAbs === 0) maxAbs = 1;
    flowLegendMin.textContent = cfg.diverging ? "-" + fmtCompact(maxAbs) + RATE_UNIT : "0";
    flowLegendMax.textContent = fmtCompact(maxAbs, { forceSign: cfg.diverging }) + RATE_UNIT;
    flowLegendStops(cfg);

    // No numbers in the cells, on purpose: a rate grid's values cluster, so
    // any label rule prints a spreadsheet over the very pattern this chart is
    // for. The ramp, the legend and the tooltip carry the figures.
    rows.forEach(function (r, ri) {
      intervals.forEach(function (iv, ci) {
        var v = iv.rates.get(r.strike);
        var rect = svgEl("rect", {
          class: "heatmap-cell", x: padL + ci * colW, y: padT + ri * rowH,
          width: Math.max(0, colW - COL_GAP), height: Math.max(0, rowH - ROW_GAP), rx: 1.5, ry: 1.5,
          fill: cellColor(v ? cfg.get(v) : null, maxAbs, cfg.diverging, cfg.pole),
        });
        bindTip(rect, flowTooltip, function () { fillFlowTip(r.strike, iv, v, cfg, spotByTs); });
        flowSvg.appendChild(rect);
      });
    });

    var colEvery = Math.max(1, Math.ceil(intervals.length / 14));
    intervals.forEach(function (iv, ci) {
      if (iv.gap) {
        flowSvg.appendChild(svgEl("rect", {
          class: "flow-gap-mark", x: padL + ci * colW, y: padT - 4,
          width: Math.max(0, colW - COL_GAP), height: 3, rx: 1.5, ry: 1.5,
        }));
      }
      if (ci % colEvery !== 0 && ci !== intervals.length - 1) return;
      var label = svgEl("text", { class: "tick-label", x: padL + ci * colW + colW / 2, y: padT - 8, "text-anchor": "middle" });
      label.textContent = etClock(iv.t1);
      flowSvg.appendChild(label);
    });

    var spotRow = nearestIndex(rows, view.spot);
    rowLabels(flowSvg, rows, spotRow, padL, padT, rowH);
    spotBand(flowSvg, spotRow, padL, padT, W - padR, rowH);

    // Where spot was for each column, against iv.t1 (the time its label
    // shows). Broken across a flagged gap and off the chart: a line joined
    // across either would draw a move nobody observed. Stroked twice so it
    // reads over any cell colour.
    var d = "", open = false, tip = null;
    intervals.forEach(function (iv, ci) {
      var s = spotByTs.has(iv.t1) ? spotByTs.get(iv.t1) : null;
      var y = s === null ? null : yOfStrike(s, rows, padT, rowH, true);
      if (y === null || iv.gap) open = false;
      if (y === null) return;
      var x = padL + ci * colW + colW / 2;
      d += (open ? " L" : " M") + x + "," + y;
      open = true;
      tip = { x: x, y: y };
    });
    if (d) {
      flowSvg.appendChild(svgEl("path", { class: "flow-spot-halo", d: d.trim() }));
      flowSvg.appendChild(svgEl("path", { class: "flow-spot-line", d: d.trim() }));
      flowSvg.appendChild(svgEl("circle", { class: "flow-spot-tip", cx: tip.x, cy: tip.y, r: 3 }));
    }
  }

  function fillFlowTip(strike, iv, v, cfg, spotByTs) {
    var head = el("div", "row");
    head.appendChild(el("span", "strong", "Strike " + fmtStrike(strike)));
    flowTooltip.appendChild(head);
    tipRow(flowTooltip, "Window (ET)", etClock(iv.t0) + "–" + etClock(iv.t1), "var(--accent-line)");
    tipRow(flowTooltip, "Span", (Math.round(iv.dtMin * 10) / 10) + " min");
    // Spot when these contracts printed, not now: whether the strike was
    // above or below the money then.
    var s = spotByTs.has(iv.t1) ? spotByTs.get(iv.t1) : null;
    if (s !== null) {
      tipRow(flowTooltip, "Spot then", fmtNum(s, 2), "var(--text-secondary)");
      var off = strike - s;
      tipRow(flowTooltip, "This strike", (off >= 0 ? "+" : "") + fmtNum(off, 2) + " vs spot" +
        (Math.abs(off) < 1e-9 ? "" : off > 0 ? " (above)" : " (below)"));
    }
    if (!v) {
      tipRow(flowTooltip, "Rate", "no baseline", "var(--text-muted)");
      tipRow(flowTooltip, "", "strike entered or left the stored window");
    } else {
      var rate = cfg.get(v);
      tipRow(flowTooltip, "Rate", fmtCompact(rate, { forceSign: cfg.diverging }) + " " + RATE_UNIT,
        cfg.diverging ? (rate >= 0 ? "var(--pos)" : "var(--neg)") : cfg.pole);
      tipRow(flowTooltip, "Calls traded", fmtNum(Math.round(v.dc), 0), "var(--pos)");
      tipRow(flowTooltip, "Puts traded", fmtNum(Math.round(v.dp), 0), "var(--neg)");
    }
    if (iv.gap) tipRow(flowTooltip, "", "long gap — an average, not a live rate");
  }

  // ---- render and wiring -------------------------------------------------

  function render(view) {
    latest = view;
    empty.style.display = "none";
    content.style.display = "";
    var isAll = view.expiration === "ALL";
    var included = view.expirationsIncluded || [];
    subtitle.textContent = view.underlying + " · " + view.optionRoot + " · " +
      (isAll ? included.length + " expirations combined" : view.expiration + (view.expiration === todayET() ? " (0DTE)" : "")) +
      " — as of " + etClock(new Date(view.asOf).getTime()) + " ET";
    redraw();
  }

  function redraw() {
    if (!latest) return;
    renderLegend();
    renderStats(latest);
    renderChart(latest);
    renderHeatmap(latest);
    renderFlow();
  }

  // `force` (the selection bar's Refresh) loads again even for the same combo.
  function applySelection(force) {
    if (!selection) return;
    var next = {
      symbol: selection.symbol,
      root: selection.root,
      expiration: allExpirationsCheck.checked ? "ALL" : selection.expiration,
    };
    if (qs(next) === qs(params) && !force) return;
    params = next;
    // Another combo's numbers must not sit under this one's title.
    latest = null;
    liveFrames = [];
    liveSpot = null;
    if (onScreen()) load();
    else syncSessions(params);   // keeps the shared picker's state current
  }

  document.addEventListener("od:hours", function () { renderFlow(); });
  document.addEventListener("od:selection", function (ev) {
    selection = ev.detail;
    applySelection(!!(ev.detail && ev.detail.refresh));
  });
  allExpirationsCheck.addEventListener("change", function () { applySelection(); });

  strikeRangeSel.addEventListener("change", redraw);
  measureSel.addEventListener("change", function () { measure = measureSel.value; redraw(); });
  sidesSel.addEventListener("change", function () { sides = sidesSel.value; redraw(); });
  // Vertical or horizontal bars, kept per browser; a cached panel.html
  // without the picker stays vertical.
  var barsSel = document.getElementById("volBarsLayout");
  if (barsSel) {
    try { if (localStorage.getItem("volBarsLayout") === "horizontal") barsSel.value = "horizontal"; } catch (e) { /* vertical */ }
    barsLayout = barsSel.value;
    barsSel.addEventListener("change", function () {
      barsLayout = barsSel.value;
      try { localStorage.setItem("volBarsLayout", barsLayout); } catch (e) { /* not kept */ }
      if (latest) { renderLegend(); renderChart(latest); }
    });
  }
  flowSideSel.addEventListener("change", function () { flowSide = flowSideSel.value; renderFlow(); });

  // Loads when the tab comes up, and polls while it stays up in market
  // hours. The snapshot itself is kept fresh server-side only when someone
  // asks, so off screen this costs nothing.
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "flow" && onScreen() && params.expiration && (!latest || isStale(latest))) load();
  });
  document.addEventListener("visibilitychange", function () {
    if (onScreen() && params.expiration && (!latest || isStale(latest))) load();
  });
  setInterval(function () {
    if (onScreen() && isMarketHoursET()) load();
  }, REFRESH_MS);

  // Debounced: a drag fires resize continuously and each redraw rebuilds
  // every grid.
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () { resizeTimer = null; if (onScreen()) redraw(); }, 150);
  });

  selection = window.OpenDashboard && window.OpenDashboard.selection();
  applySelection();
})();
