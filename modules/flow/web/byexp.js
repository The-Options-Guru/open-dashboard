// Tape by expiration: every expiration recorded on one day, strikes x
// expiration, each cell the contracts bought minus sold over a time window,
// with each expiration's total in a strip underneath. The aggressor-flow
// chart (flow.js) shows one expiration over time; this shows all of them at
// once, so the busy ones stand out, and a click opens one there.
//
// It draws whatever day, symbol and source flow.js draws, by following its
// `gex:flow-combo` announcements; the expiration flow.js shows doesn't
// matter here. Data from /api/m/flow/by-expiration (server/tape.py
// read_by_expiration), which sums each expiration's recorded minutes in the
// window strike by strike, spread legs kept apart as flow.js needs them.
//
// Same rules as flow.js, and the same colours: green bullish (calls bought,
// puts sold), red bearish, mid prints never split, spread legs out by
// default. Contracts or premium (Measure): premium since 2026-10-27, so in
// Premium a minute an older recorder sent, without it, is left out and the
// hint says how many.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;

  var svg = document.getElementById("byExp");
  if (!svg) return;
  var card = document.getElementById("byExpCard");
  var placeholder = document.getElementById("byExpPlaceholder");
  var legend = document.getElementById("byExpLegend");
  var legendMin = document.getElementById("byExpLegendMin");
  var legendMax = document.getElementById("byExpLegendMax");
  var tooltip = document.getElementById("byExpTooltip");
  var hint = document.getElementById("byExpHint");
  var viewSelect = document.getElementById("byExpView");
  var windowSelect = document.getElementById("byExpWindow");
  var customField = document.getElementById("byExpCustom");
  var fromInput = document.getElementById("byExpFrom");
  var toInput = document.getElementById("byExpTo");
  var spreadsSelect = document.getElementById("byExpSpreads");
  var scaleSelect = document.getElementById("byExpScale");
  var measureSelect = document.getElementById("byExpMeasure");
  var MEASURE_KEY = "byExpMeasure";

  var MINUTE = 60000;
  var POLL_MS = 60000;
  var MAX_ROWS = 60;
  var ROW_VOLUME_SHARE = 0.92;
  var SPOT_ROWS = 15;     // traded strikes kept on each side of spot
  var COLOR_PERCENTILE = 0.98;
  // Expirations within this many days of the day shown get a full column;
  // later ones a NARROW share of one, so ~50 of them fit across.
  var FULL_WIDTH_DAYS = 14;
  var NARROW = 0.55;
  var ROW_GAP = 2;
  var COL_GAP = 2;
  var TOOLTIP_GAP = 14;
  var STRIP_LABELS = 3;   // the largest totals get a number; the rest hover

  var combo = null;       // {symbol, root, day, source, recorded}
  var data = null;        // the last /by-expiration answer for `combo`
  var dayLastMs = null;   // the day's last recorded minute, for "last N" on a past day
  var fetchSeq = 0;
  var pollTimer = null;
  var layout = null;

  // ---- formatting (as flow.js) -------------------------------------------

  function etParts(ms) {
    var out = {};
    new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date(ms)).forEach(function (p) { out[p.type] = p.value; });
    return out;
  }
  function etClock(ms) { var p = etParts(ms); return (p.hour % 24 < 10 ? "0" : "") + (p.hour % 24) + ":" + p.minute; }
  function etMinutes(ms) { var p = etParts(ms); return (parseInt(p.hour, 10) % 24) * 60 + parseInt(p.minute, 10); }
  function etDate(ms) { var p = etParts(ms); return p.year + "-" + p.month + "-" + p.day; }
  function isFutureSym(c) { return !!c && (c.symbol || "").charAt(0) === "/"; }
  // Today's tape day, as flow.js todayFor.
  function todayFor(c) {
    var now = Date.now();
    if (!isFutureSym(c)) return new Date(now).toISOString().slice(0, 10);
    return etDate(etMinutes(now) >= 18 * 60 ? now + 12 * 3600 * 1000 : now);
  }
  function isToday(c) { return !!c && c.day === todayFor(c); }
  /** "HH:MM" ET on a trading day -> epoch ms. A future's session starts the
   *  evening before, so its 18:00 and later are that evening's; a stock's
   *  day starts at 20:00 ET the evening before (overnight recording). */
  function etToMs(day, hhmm, future) {
    var d = day.split("-").map(Number), t = hhmm.split(":").map(Number);
    var back = t[0] >= (future ? 18 : 20) ? 1 : 0;
    var guess = Date.UTC(d[0], d[1] - 1, d[2] - back, t[0], t[1]) + 4 * 3600 * 1000;
    var diff = etMinutes(guess) - (t[0] * 60 + t[1]);
    if (diff > 720) diff -= 1440;
    if (diff < -720) diff += 1440;
    return guess - diff * MINUTE;
  }
  function expLabel(exp) { var p = exp.split("-"); return +p[1] + "/" + +p[2]; }
  function expLong(exp) {
    var d = new Date(exp + "T12:00:00Z");
    return d.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short", month: "short", day: "numeric", year: "numeric" });
  }
  function daysBetween(a, b) {
    return Math.round((Date.parse(b + "T12:00:00Z") - Date.parse(a + "T12:00:00Z")) / 86400000);
  }
  function fmtInt(n) { return Math.round(n).toLocaleString("en-US"); }
  function fmtSigned(n) { return (n > 0 ? "+" : n < 0 ? "−" : "") + fmtInt(Math.abs(n)); }
  function premium() { return !!measureSelect && measureSelect.value === "premium"; }
  function fmtVal(n) { return premium() ? "$" + fmtCompact(n) : fmtInt(n); }
  function fmtSignedVal(n) { return (n > 0 ? "+" : n < 0 ? "\u2212" : "") + fmtVal(Math.abs(n)); }
  function fmtCompactVal(n) { return (premium() ? "$" : "") + fmtCompact(n); }
  function fmtCompact(n) {
    var a = Math.abs(n);
    return a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? (a / 1e3).toFixed(1) + "K" : String(Math.round(a));
  }
  // ---- data shaping --------------------------------------------------------

  function columnIndex(cols) {
    var ix = {};
    cols.forEach(function (n, i) { ix[n] = i; });
    return ix;
  }
  function sides(row, ix) {
    return {
      cb: row[ix.callAsk] + row[ix.callNearAsk], cs: row[ix.callBid] + row[ix.callNearBid],
      cu: row[ix.callMid] + row[ix.callNone],
      pb: row[ix.putAsk] + row[ix.putNearAsk], ps: row[ix.putBid] + row[ix.putNearBid],
      pu: row[ix.putMid] + row[ix.putNone],
    };
  }
  function bullishSign(view) { return view === "puts" ? -1 : 1; }
  function viewValue(s, view) {
    if (view === "puts") return s.pb - s.ps;
    if (view === "tilt") return (s.cb - s.cs) - (s.pb - s.ps);
    return s.cb - s.cs;
  }
  function viewNoun(view) {
    return view === "puts" ? "Puts bought − sold" : view === "tilt" ? "Calls net − puts net" : "Calls bought − sold";
  }
  function spreadsMode() {
    var v = spreadsSelect ? spreadsSelect.value : "outright";
    return v === "all" || v === "spreads" ? v : "outright";
  }

  /** One expiration's rows for a Prints mode, as {strike: sides}. "all"
   *  adds the minutes recorded before spreads were separated; the other two
   *  can't use those, and the hint says how many were left out. */
  function expStrikes(e, ix, mode, prem) {
    var rows = prem ? { strikes: e.premStrikes || [], pkg: e.pkgPremStrikes || [], unsep: e.unsepPremStrikes || [] }
      : { strikes: e.strikes, pkg: e.pkgStrikes, unsep: e.unsepStrikes };
    var out = new Map();
    function add(rows, sign) {
      rows.forEach(function (r) {
        var s = sides(r, ix);
        var acc = out.get(r[0]);
        if (!acc) { acc = { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 }; out.set(r[0], acc); }
        for (var k in acc) acc[k] += sign * s[k];
      });
    }
    if (mode === "spreads") add(rows.pkg, 1);
    else {
      add(rows.strikes, 1);
      if (mode === "outright") add(rows.pkg, -1);
      else add(rows.unsep, 1);
    }
    out.forEach(function (acc) { for (var k in acc) if (acc[k] < 0) acc[k] = 0; });
    return out;
  }

  function strikeVolumes(maps) {
    var vol = new Map();
    maps.forEach(function (m) {
      m.forEach(function (s, k) { vol.set(k, (vol.get(k) || 0) + s.cb + s.cs + s.cu + s.pb + s.ps + s.pu); });
    });
    return vol;
  }

  /** Strikes to show, highest first: the SPOT_ROWS traded strikes nearest
   *  spot on each side, so spot is always on the grid, then the busiest of
   *  the rest until maxRows. Picked as one contiguous range by volume
   *  instead, deep cheap puts (many contracts, little premium) pulled spot
   *  off the grid; centred on spot alone, a big trade a few percent out fell
   *  off. Rows are only ever traded strikes, so the gaps are as before.
   *  With no spot, pickRows. */
  function spotRows(maps, maxRows, spot) {
    var vol = strikeVolumes(maps);
    var keys = Array.from(vol.keys()).filter(function (k) { return vol.get(k) > 0; });
    var above = keys.filter(function (k) { return k >= spot; }).sort(function (a, b) { return a - b; });
    var below = keys.filter(function (k) { return k < spot; }).sort(function (a, b) { return b - a; });
    var near = Math.min(SPOT_ROWS, Math.floor(maxRows / 2));
    var rows = new Set(above.slice(0, near).concat(below.slice(0, near)));
    keys.sort(function (a, b) { return vol.get(b) - vol.get(a); });
    for (var i = 0; i < keys.length && rows.size < maxRows; i++) rows.add(keys[i]);
    return Array.from(rows).sort(function (a, b) { return b - a; });
  }

  /** What the grid leaves out: the measure on strikes not shown, above and
   *  below spot. */
  function outside(maps, rows, spot) {
    var vol = strikeVolumes(maps), shown = new Set(rows), out = { above: 0, below: 0 };
    vol.forEach(function (v, k) {
      if (!shown.has(k)) out[k >= spot ? "above" : "below"] += v;
    });
    return out;
  }

  /** Strikes to show, highest first: the contiguous range holding most of
   *  the contracts over every expiration, trimmed at the quieter end. */
  function pickRows(maps, maxRows, share) {
    var vol = strikeVolumes(maps);
    var total = 0;
    vol.forEach(function (v) { total += v; });
    if (!total) return [];
    var byVol = Array.from(vol.keys()).sort(function (a, b) { return vol.get(b) - vol.get(a); });
    var acc = 0, lo = Infinity, hi = -Infinity;
    for (var i = 0; i < byVol.length && (acc < share * total || i === 0); i++) {
      acc += vol.get(byVol[i]);
      lo = Math.min(lo, byVol[i]);
      hi = Math.max(hi, byVol[i]);
    }
    var rows = Array.from(vol.keys()).filter(function (k) { return k >= lo && k <= hi; }).sort(function (a, b) { return a - b; });
    while (rows.length > maxRows) {
      if (vol.get(rows[0]) <= vol.get(rows[rows.length - 1])) rows.shift();
      else rows.pop();
    }
    return rows.reverse();
  }
  function colorCap(values, p) {
    var abs = values.filter(function (v) { return v !== 0; }).map(Math.abs).sort(function (a, b) { return a - b; });
    if (!abs.length) return 1;
    return Math.max(1, abs[Math.min(abs.length - 1, Math.floor(p * (abs.length - 1)))]);
  }
  function yOfPrice(price, rows, padT, rowH) {
    if (price == null || !rows.length || price > rows[0] || price < rows[rows.length - 1]) return null;
    for (var i = 0; i < rows.length - 1; i++) {
      var a = rows[i], b = rows[i + 1];
      if (price <= a && price >= b) return padT + (i + (a === b ? 0 : (a - price) / (a - b))) * rowH + rowH / 2;
    }
    return padT + rowH / 2;
  }

  // ---- the window ----------------------------------------------------------

  /** {from, to} in epoch ms (0 = no bound), or null when a past day's
   *  "last N minutes" needs its last recorded minute first. */
  function windowRange() {
    var w = windowSelect ? windowSelect.value : "day";
    if (w === "custom") {
      var a = fromInput && fromInput.value, b = toInput && toInput.value;
      if (!a || !b) return { from: 0, to: 0 };
      var from = etToMs(combo.day, a, isFutureSym(combo)), to = etToMs(combo.day, b, isFutureSym(combo));
      return to > from ? { from: from, to: to } : { from: from, to: 0 };
    }
    var n = parseInt(w, 10);
    if (!n) return { from: 0, to: 0 };
    var end = isToday(combo) ? Math.floor(Date.now() / MINUTE) * MINUTE : dayLastMs != null ? dayLastMs + MINUTE : null;
    if (end == null) return null;
    return { from: end - n * MINUTE, to: isToday(combo) ? 0 : end };
  }
  function windowLabel() {
    var w = windowSelect ? windowSelect.value : "day";
    if (w === "custom") return (fromInput.value || "?") + "–" + (toInput.value || "?") + " ET";
    if (w === "day") return "session so far";
    return "last " + w + " min";
  }

  // ---- fetching ------------------------------------------------------------

  // Regular hours only unless the app's Extended hours switch is on (js/hours.js):
  // the window clipped to 09:30-16:00 ET on the day shown.
  function inHours(range) {
    if (OpenDashboard.hours.extended()) return range;
    var future = isFutureSym(combo);
    var open = etToMs(combo.day, "09:30", future), close = etToMs(combo.day, "16:00", future);
    var from = Math.max(range.from || 0, open), to = range.to ? Math.min(range.to, close) : close;
    return { from: from, to: Math.max(to, from + 1) };
  }

  function query(range) {
    range = inHours(range);
    return "/api/m/flow/by-expiration?symbol=" + encodeURIComponent(combo.symbol) +
      "&root=" + encodeURIComponent(combo.root) + "&expiration=ALL&day=" + encodeURIComponent(combo.day) +
      (combo.source ? "&source=" + encodeURIComponent(combo.source) : "") +
      (range.from ? "&from=" + range.from : "") + (range.to ? "&to=" + range.to : "");
  }

  function load() {
    if (!combo || !combo.recorded || combo.pending) { render(); return; }
    var seq = ++fetchSeq;
    var c = combo;
    var range = windowRange();
    var first = range ? Promise.resolve(null)
      : fetch(query({ from: 0, to: 0 }), { cache: "no-store" }).then(function (r) { return r.json(); });
    first.then(function (whole) {
      if (seq !== fetchSeq) return null;
      if (whole) {
        dayLastMs = whole.lastMs;
        range = windowRange();
        if (!range || (!range.from && !range.to)) return whole;
      }
      return fetch(query(range), { cache: "no-store" }).then(function (r) { return r.json(); });
    }).then(function (res) {
      if (seq !== fetchSeq || !res || c !== combo) return;
      data = res;
      if ((windowSelect.value === "day") && res.lastMs != null) dayLastMs = res.lastMs;
      render();
    }).catch(function () {
      if (seq === fetchSeq && hint) hint.textContent = "couldn't load — retrying";
    });
  }

  function schedule() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    if (!combo || !isToday(combo)) return;
    pollTimer = setInterval(function () {
      if (document.visibilityState === "visible") load();
    }, POLL_MS);
  }

  // ---- rendering -----------------------------------------------------------

  function showEmpty(msg) {
    svg.style.display = "none";
    if (legend) legend.style.display = "none";
    if (placeholder) { placeholder.style.display = ""; placeholder.textContent = msg; }
    layout = null;
  }

  function render() {
    hideTooltip();
    if (!combo) return;
    if (combo.pending) { showEmpty("Loading…"); if (hint) hint.textContent = ""; return; }
    if (!combo.recorded) {
      if (hint) hint.textContent = "";
      showEmpty("Add " + combo.symbol + " on the Recorder tab, with “All expirations”, to see its tape here.");
      return;
    }
    if (!data || !data.columns) { showEmpty("Loading…"); return; }
    var exps = (data.expirations || []).filter(function (e) { return e.minutes > 0; });
    if (!exps.length) {
      if (hint) hint.textContent = "";
      showEmpty(isToday(combo) ? "No tape recorded yet in this window." : "No tape recorded for this day in this window.");
      return;
    }

    var ix = columnIndex(data.columns);
    var view = viewSelect ? viewSelect.value : "tilt";
    var mode = spreadsMode();
    var prem = premium();
    var unpriced = prem ? Math.max.apply(null, exps.map(function (e) { return e.unpriced || 0; })) : 0;
    if (prem && exps.every(function (e) { return (e.unpriced || 0) >= e.minutes; })) {
      if (hint) hint.textContent = "";
      showEmpty("Premium wasn\u2019t recorded in this window \u2014 it is from 0.8.50 on. Pick Contracts under Measure.");
      return;
    }
    var maps = exps.map(function (e) { return expStrikes(e, ix, mode, prem); });
    var rows = data.spot != null ? spotRows(maps, MAX_ROWS, data.spot) : pickRows(maps, MAX_ROWS, ROW_VOLUME_SHARE);
    if (!rows.length) {
      showEmpty(mode === "spreads" ? "No spread legs recorded in this window." : "No prints recorded in this window.");
      return;
    }
    var mostMinutes = Math.max.apply(null, exps.map(function (e) { return e.minutes; }));
    var unsep = Math.max.apply(null, exps.map(function (e) { return e.unseparated; }));
    var nets = maps.map(function (m) {
      var t = 0;
      m.forEach(function (s) { t += viewValue(s, view); });
      return t;
    });

    if (hint) {
      var left = data.spot != null ? outside(maps, rows, data.spot) : { above: 0, below: 0 };
      var noun = prem ? " premium" : " contracts";
      var off = [left.above ? fmtVal(left.above) + noun + " above spot" : "",
                 left.below ? fmtVal(left.below) + noun + " below spot" : ""]
        .filter(Boolean).join(", ");
      hint.textContent = exps.length + " expiration" + (exps.length === 1 ? "" : "s") + " · " + windowLabel() +
        (off ? " · quieter strikes left out: " + off : "") +
        (data.firstMs != null ? " · " + etClock(data.firstMs) + "–" + etClock(data.lastMs + MINUTE) + " ET" : "") +
        (mode !== "all" && unsep ? " · " + unsep + " min recorded before spreads were separated left out" : "") +
        (unpriced ? " · " + unpriced + " min recorded before premium was left out" : "") +
        (exps.length === 1 ? " · tick “All expirations” on the Recorder tab for the rest" : "");
    }

    // Colour caps: one for all (shared), or one per expiration, each at the
    // same percentile of its own cells.
    var each = scaleSelect && scaleSelect.value === "each";
    var colValues = maps.map(function (m) {
      var v = [];
      rows.forEach(function (k) { var s = m.get(k); if (s) v.push(viewValue(s, view)); });
      return v;
    });
    var shared = colorCap([].concat.apply([], colValues), COLOR_PERCENTILE);
    var caps = colValues.map(function (v) { return each ? colorCap(v, COLOR_PERCENTILE) : shared; });
    if (legendMin) legendMin.textContent = each ? "each expiration's busiest, bearish" : fmtCompactVal(shared) + "+ bearish";
    if (legendMax) legendMax.textContent = each ? "bullish" : fmtCompactVal(shared) + "+ bullish";

    var W = 960;
    var scale = (svg.getBoundingClientRect().width || card.getBoundingClientRect().width || W) / W;
    var tickFs = Math.max(10, Math.min(30, Math.round(11 / Math.max(scale, 0.01))));
    svg.style.setProperty("--tick-fs", tickFs + "px");
    var rowUnit = Math.max(12, Math.round(tickFs * 1.3));
    var padL = Math.max(56, Math.round(tickFs * 4)), padR = 12;
    var padT = Math.round(tickFs * 4.2);     // room for the slanted expiration labels
    var stripGap = Math.round(tickFs * 1.2);
    var stripH = Math.max(110, Math.round(tickFs * 10));
    var padB = Math.round(tickFs * 1.6);
    var gridH = rows.length * rowUnit;
    var H = padT + gridH + stripGap + stripH + padB;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var plotW = W - padL - padR;
    var rowH = rowUnit;

    // Column geometry: near expirations full width, later ones narrower.
    var weights = exps.map(function (e) { return daysBetween(combo.day, e.expiration) <= FULL_WIDTH_DAYS ? 1 : NARROW; });
    var unit = plotW / weights.reduce(function (a, b) { return a + b; }, 0);
    var xs = [], ws = [], x0 = padL;
    weights.forEach(function (w) { xs.push(x0); ws.push(w * unit); x0 += w * unit; });

    svg.innerHTML = "";
    var frag = document.createDocumentFragment();

    exps.forEach(function (e, ci) {
      var w = Math.max(0, ws[ci] - COL_GAP);
      frag.appendChild(svgEl("rect", { class: "agg-col-bg", x: xs[ci], y: padT, width: w, height: gridH - ROW_GAP }));
      if (e.partial || e.minutes < mostMinutes) {
        frag.appendChild(svgEl("rect", { class: "flow-gap-mark", x: xs[ci], y: padT - 4, width: w, height: 3, rx: 1.5, ry: 1.5 }));
      }
    });

    maps.forEach(function (m, ci) {
      rows.forEach(function (k, ri) {
        var s = m.get(k);
        if (!s) return;
        var v = viewValue(s, view);
        if (v === 0) return;
        var pct = Math.round(Math.min(1, Math.abs(v) / caps[ci]) * 100);
        frag.appendChild(svgEl("rect", {
          x: xs[ci], y: padT + ri * rowH, width: Math.max(0, ws[ci] - COL_GAP), height: Math.max(0, rowH - ROW_GAP),
          fill: "color-mix(in oklab, " + (v * bullishSign(view) > 0 ? "var(--bull)" : "var(--bear)") + " " + pct + "%, var(--diverge-mid))",
        }));
      });
    });

    // Strike labels.
    var labelEvery = Math.max(1, Math.ceil((tickFs * 1.4) / rowH));
    rows.forEach(function (k, ri) {
      if (ri % labelEvery !== 0) return;
      var t = svgEl("text", { class: "tick-label", x: padL - 8, y: padT + ri * rowH + rowH / 2 + tickFs * 0.35, "text-anchor": "end" });
      t.textContent = String(k);
      frag.appendChild(t);
    });

    // Expiration labels, slanted so narrow columns can each have one;
    // thinned where even that won't fit.
    var minGap = tickFs * 1.1, lastX = -Infinity;
    exps.forEach(function (e, ci) {
      var cx = xs[ci] + ws[ci] / 2;
      if (cx - lastX < minGap) return;
      lastX = cx;
      var t = svgEl("text", {
        class: "tick-label", x: cx, y: padT - 8, "text-anchor": "start",
        transform: "rotate(-50 " + cx + " " + (padT - 8) + ")",
      });
      t.textContent = expLabel(e.expiration);
      frag.appendChild(t);
    });

    // Spot across the grid.
    var sy = yOfPrice(data.spot, rows, padT, rowH);
    if (sy != null) {
      var d = "M" + padL + " " + sy.toFixed(1) + " L" + (padL + plotW) + " " + sy.toFixed(1);
      frag.appendChild(svgEl("path", { class: "flow-spot-halo", d: d }));
      frag.appendChild(svgEl("path", { class: "flow-spot-line byexp-spot", d: d }));
      var st = svgEl("text", { class: "tick-label byexp-spot-label", x: padL + plotW - 4, y: sy - 5, "text-anchor": "end" });
      st.textContent = "spot";
      frag.appendChild(st);
    }

    // Each expiration's total: bars up (bullish) or down (bearish) from a
    // centre line, the largest few labelled.
    var stripTop = padT + gridH + stripGap;
    var mid = stripTop + stripH / 2;
    var maxNet = Math.max(1, Math.max.apply(null, nets.map(Math.abs)));
    frag.appendChild(svgEl("line", { class: "byexp-zero", x1: padL, x2: padL + plotW, y1: mid, y2: mid }));
    var stLabel = svgEl("text", { class: "tick-label", x: padL - 8, y: mid + tickFs * 0.35, "text-anchor": "end" });
    stLabel.textContent = "total";
    frag.appendChild(stLabel);
    var top = nets.map(function (n, i) { return i; }).filter(function (i) { return nets[i] !== 0; })
      .sort(function (a, b) { return Math.abs(nets[b]) - Math.abs(nets[a]); }).slice(0, STRIP_LABELS);
    nets.forEach(function (n, ci) {
      if (!n) return;
      var h = Math.max(1, Math.abs(n) / maxNet * (stripH / 2 - tickFs * 1.2));
      var bull = n * bullishSign(view) > 0;
      var up = bull;
      var w = Math.max(1, ws[ci] - COL_GAP);
      frag.appendChild(svgEl("rect", {
        x: xs[ci], y: up ? mid - h : mid, width: w, height: h, rx: Math.min(2, w / 2), ry: Math.min(2, w / 2),
        fill: bull ? "var(--bull)" : "var(--bear)",
      }));
      if (top.indexOf(ci) >= 0) {
        var t = svgEl("text", {
          class: "tick-label byexp-total", x: xs[ci] + ws[ci] / 2,
          y: up ? mid - h - 4 : mid + h + tickFs, "text-anchor": "middle",
        });
        t.textContent = prem ? (n > 0 ? "+" : "\u2212") + "$" + fmtCompact(Math.abs(n)) : fmtSigned(n);
        frag.appendChild(t);
      }
    });

    var hover = svgEl("rect", { class: "agg-hover", x: 0, y: 0, width: 0, height: 0, visibility: "hidden" });
    frag.appendChild(hover);
    svg.appendChild(frag);
    svg.setAttribute("aria-label", "Tape by expiration, " + viewNoun(view).toLowerCase() + ", " + rows.length +
      " strikes by " + exps.length + " expirations, " + windowLabel());
    if (placeholder) placeholder.style.display = "none";
    svg.style.display = "";
    if (legend) legend.style.display = "";

    layout = { exps: exps, maps: maps, nets: nets, rows: rows, xs: xs, ws: ws, padL: padL, padT: padT, rowH: rowH,
               gridH: gridH, stripTop: stripTop, stripH: stripH, W: W, H: H, view: view, hover: hover,
               mostMinutes: mostMinutes };
  }

  // ---- hover and click -------------------------------------------------------

  function hideTooltip() {
    if (tooltip) tooltip.classList.remove("visible");
    if (layout && layout.hover) layout.hover.setAttribute("visibility", "hidden");
  }

  /** {ci, ri} under the pointer; ri -1 for the totals strip. */
  function cellAt(ev) {
    if (!layout) return null;
    var r = svg.getBoundingClientRect();
    var x = (ev.clientX - r.left) * (layout.W / r.width);
    var y = (ev.clientY - r.top) * (layout.H / r.height);
    var ci = -1;
    for (var i = 0; i < layout.xs.length; i++) {
      if (x >= layout.xs[i] && x < layout.xs[i] + layout.ws[i]) { ci = i; break; }
    }
    if (ci < 0) return null;
    if (y >= layout.stripTop && y < layout.stripTop + layout.stripH) return { ci: ci, ri: -1 };
    var ri = Math.floor((y - layout.padT) / layout.rowH);
    if (ri < 0 || ri >= layout.rows.length) return null;
    return { ci: ci, ri: ri };
  }

  function tipRow(label, value, cls) {
    var row = el("div", "row");
    row.appendChild(el("span", "key", label));
    row.appendChild(el("span", cls || "", value));
    return row;
  }
  function addSides(s) {
    tooltip.appendChild(tipRow("Calls bought / sold", fmtVal(s.cb) + " / " + fmtVal(s.cs)));
    tooltip.appendChild(tipRow("Puts bought / sold", fmtVal(s.pb) + " / " + fmtVal(s.ps)));
    tooltip.appendChild(tipRow("At mid (unclassified)", fmtVal(s.cu + s.pu)));
  }

  function onMove(ev) {
    var c = cellAt(ev);
    if (!c || !tooltip) { hideTooltip(); return; }
    var e = layout.exps[c.ci];
    var inStrip = c.ri < 0;
    layout.hover.setAttribute("x", layout.xs[c.ci]);
    layout.hover.setAttribute("y", inStrip ? layout.stripTop : layout.padT + c.ri * layout.rowH);
    layout.hover.setAttribute("width", Math.max(0, layout.ws[c.ci] - COL_GAP));
    layout.hover.setAttribute("height", inStrip ? layout.stripH : Math.max(0, layout.rowH - ROW_GAP));
    layout.hover.setAttribute("visibility", "visible");

    tooltip.innerHTML = "";
    var head = el("div", "row");
    head.appendChild(el("span", "strong", (inStrip ? "" : layout.rows[c.ri] + " · ") + "exp " + expLong(e.expiration)));
    tooltip.appendChild(head);
    var s;
    if (inStrip) {
      s = { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 };
      layout.maps[c.ci].forEach(function (x) { for (var k in s) s[k] += x[k]; });
    } else {
      s = layout.maps[c.ci].get(layout.rows[c.ri]) || { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 };
    }
    addSides(s);
    var net = viewValue(s, layout.view);
    var lean = net * bullishSign(layout.view);
    tooltip.appendChild(tipRow(viewNoun(layout.view) + (inStrip ? ", all strikes" : ""),
      fmtSignedVal(net) + (lean > 0 ? " · bullish" : lean < 0 ? " · bearish" : ""), "strong"));
    if (e.minutes < layout.mostMinutes) tooltip.appendChild(tipRow("Recorded", e.minutes + " of " + layout.mostMinutes + " min"));
    if (e.partial) tooltip.appendChild(tipRow("Partly recorded", e.partial + " min; counts are short"));
    tooltip.appendChild(tipRow("", "click to open it above"));
    tooltip.classList.add("visible");

    var cardRect = card.getBoundingClientRect();
    var w = tooltip.offsetWidth, h = tooltip.offsetHeight;
    var px = ev.clientX - cardRect.left, py = ev.clientY - cardRect.top;
    var x = px + TOOLTIP_GAP;
    if (x + w > cardRect.width) x = px - TOOLTIP_GAP - w;
    if (x < 0) x = Math.max(0, Math.min(px + TOOLTIP_GAP, cardRect.width - w));
    var y = py + TOOLTIP_GAP;
    if (y + h > cardRect.height) y = py - TOOLTIP_GAP - h;
    if (y < 0) y = Math.max(0, Math.min(py + TOOLTIP_GAP, cardRect.height - h));
    tooltip.style.left = x + "px";
    tooltip.style.top = y + "px";
  }

  // A click opens that expiration on that day in the aggressor-flow chart
  // (flow.js listens), and brings the chart into view.
  function onClick(ev) {
    var c = cellAt(ev);
    if (!c || !combo) return;
    document.dispatchEvent(new CustomEvent("flow:show-expiration", {
      detail: { day: combo.day, expiration: layout.exps[c.ci].expiration },
    }));
    var target = document.getElementById("aggFlowCard");
    if (target && target.scrollIntoView) target.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  svg.addEventListener("pointermove", onMove);
  svg.addEventListener("pointerleave", hideTooltip);
  svg.addEventListener("click", onClick);

  // ---- following the aggressor-flow chart -------------------------------------

  document.addEventListener("od:hours", function () { if (combo) { dayLastMs = null; load(); } });
  document.addEventListener("gex:flow-combo", function (ev) {
    var d = ev && ev.detail;
    if (!d) return;
    var next = { symbol: d.symbol, root: d.root, day: d.day, source: d.source || "",
                 recorded: d.recorded === true, pending: !!d.pending };
    var same = combo && combo.symbol === next.symbol && combo.root === next.root && combo.day === next.day &&
      combo.source === next.source && combo.recorded === next.recorded && combo.pending === next.pending;
    if (same) return;
    if (!combo || combo.symbol !== next.symbol || combo.root !== next.root || combo.day !== next.day ||
        combo.source !== next.source) {
      data = null;
      dayLastMs = null;
    }
    combo = next;
    load();
    schedule();
  });

  if (viewSelect) viewSelect.addEventListener("change", render);
  if (spreadsSelect) spreadsSelect.addEventListener("change", render);
  if (scaleSelect) scaleSelect.addEventListener("change", render);
  if (measureSelect) {
    try {
      var savedMeasure = localStorage.getItem(MEASURE_KEY);
      if (savedMeasure && measureSelect.querySelector('option[value="' + savedMeasure + '"]')) measureSelect.value = savedMeasure;
    } catch (e) { /* default stays */ }
    measureSelect.addEventListener("change", function () {
      try { localStorage.setItem(MEASURE_KEY, measureSelect.value); } catch (e) { /* not kept */ }
      render();
    });
  }
  if (windowSelect) windowSelect.addEventListener("change", function () {
    if (customField) customField.style.display = windowSelect.value === "custom" ? "" : "none";
    load();
  });
  [fromInput, toInput].forEach(function (inp) {
    if (inp) inp.addEventListener("change", function () { if (windowSelect.value === "custom") load(); });
  });
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && combo && isToday(combo)) load();
  });
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(render, 150);
  });
})();
