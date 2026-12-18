// Order-book heatmap (Flow tab): resting size at each price over time, with
// the trades that hit it, in the manner of Bookmap. Data from
// /api/m/flow/book (server/book.py): IBKR depth-of-book snapshots recorded
// on this computer (recorder/ibkr_live.py) and the symbol's own prints.
//
// Rules that are easy to undo:
//
//  - **Hidden where no book is recorded.** The server says whether this
//    computer records one (`recorder`); without it the whole section stays
//    hidden, so a copy without IBKR depth never shows an empty card.
//  - **Colour is size against this window's own spread.** A cell's
//    brightness is its size over the window's 97th-percentile size (capped
//    at 1), on a square-root curve so mid-sized walls still show. The scale
//    moves with the window; the legend says what full brightness is.
//  - **The heatmap is dark in both themes**, as heatmaps of light on dark
//    read best; its lines and labels take the page's tokens.
//  - **Trades are circles** at their price and time slice, area by size,
//    green where more was bought (at the ask), red where more was sold;
//    a circle big enough carries its size as a number. Hovering one reads
//    it (size, prints, sides) with what rested at its price just before
//    and just after (2026-11-30: a 50-lot level hit showed only a bubble).
//  - **Traded by price:** the strip left of the prices sums every trade in
//    the window at each price row, bought green, sold red, other grey.
//  - **Live follows the clock** every POLL_MS while the Flow tab is on
//    screen; a past day shows its last recorded window.
//  - **Mouse zoom:** the wheel sets the window's length (10 s to 6 h, kept
//    like the Window menu); live stays pinned to now, anywhere else the
//    moment under the pointer stays put. Dragging moves the window back
//    (no polling until it's back at now). The wheel over the price axis
//    zooms prices around the latest bid/ask, not kept. Double-click resets.
//  - **Pause** (button, or space with the pointer on the heatmap) freezes
//    the window's end where it is, as a drag back does.
//  - **Height:** fills the window below the card's controls (at least
//    MIN_HEIGHT); dragging the handle under it sets a height of its own,
//    kept, and double-clicking the handle goes back to filling the window.
//    It was a fixed 460 px until 2026-12-16, which packed a busy /ES
//    window's prices into 2 px rows.
//  - **Remember levels** (off by default, kept): a price that moves out of
//    the 10 levels IBKR sends keeps its last seen size, faded, until it's
//    back inside them; only within this window, cleared at a gap.
(function () {
  "use strict";
  var section = document.getElementById("bookSection");
  if (!section) return;
  var canvas = document.getElementById("bookCanvas");
  var placeholder = document.getElementById("bookPlaceholder");
  var tooltip = document.getElementById("bookTooltip");
  var hint = document.getElementById("bookHint");
  var titleEl = document.getElementById("bookTitle");
  var windowSelect = document.getElementById("bookWindow");
  var legend = document.getElementById("bookLegend");
  var rememberBox = document.getElementById("bookRemember");
  var pauseBtn = document.getElementById("bookPause");

  var POLL_MS = 3000;
  var MIN_HEIGHT = 260, MAX_HEIGHT = 2400;
  var FIT_MARGIN = 120;   // the controls row, card padding, the handle and the legend
  var HEIGHT = 460;       // set by sizeHeight() before each draw
  var AXIS_W = 64, AXIS_H = 22;
  var PROFILE_W = 56;     // the traded-by-price strip, between the heatmap and the prices
  var LABEL_R = 8;        // circles at least this big carry their size
  // Dark to bright, the way depth heatmaps read: navy, blue, cyan, yellow, white.
  var RAMP = [[11, 15, 30], [22, 52, 120], [24, 140, 190], [120, 210, 120], [250, 220, 70], [255, 255, 235]];
  var BG = "rgb(11,15,30)";

  var MIN_SECS = 10, MAX_SECS = 6 * 3600;
  var ZOOM_STEP = 1.25;   // one wheel notch

  var target = null;      // { symbol, day }
  var data = null;
  var seq = 0;
  var timer = null;
  var view = null;        // geometry of the last draw, for the tooltip
  var secs = 1800;        // the window's length, seconds
  var endMs = null;       // the window's right edge; null = live (now)
  var priceZoom = 1;      // 1 = fit the prices shown; above 1 = closer in
  var drag = null;        // { x, end, span } while dragging the time back
  var loadSoon = null;
  var ownHeight = null;   // px set with the handle; null = fill the window

  function stored(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function keep(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* not kept */ } }
  function secsLabel(s) {
    if (s < 60) return s + " s";
    if (s < 3600) {
      var m = Math.floor(s / 60), rs = s % 60;
      return m + " min" + (rs ? " " + rs + " s" : "");
    }
    var h = Math.floor(s / 3600), r = Math.round((s % 3600) / 60);
    return h + (h === 1 ? " hour" : " hours") + (r ? " " + r + " min" : "");
  }
  /** A wheel step's length, rounded to what reads well. */
  function niceSecs(s) {
    var unit = s < 60 ? 1 : s < 600 ? 5 : s < 3600 ? 60 : 300;
    return Math.round(s / unit) * unit;
  }
  /** Show `secs` in the Window menu: its own option, or one made for it. */
  function syncSelect() {
    if (!windowSelect) return;
    var custom = windowSelect.querySelector("option[data-custom]");
    var v = String(secs);
    var fixed = windowSelect.querySelector('option[value="' + v + '"]:not([data-custom])');
    if (fixed) {
      if (custom) custom.remove();
    } else {
      if (!custom) {
        custom = document.createElement("option");
        custom.setAttribute("data-custom", "");
        windowSelect.appendChild(custom);
      }
      custom.value = v;
      custom.textContent = secsLabel(secs);
    }
    windowSelect.value = v;
  }
  (function () {
    var s = parseInt(stored("bookWindowSecs"), 10);
    var m = parseInt(stored("bookWindow"), 10);    // before 0.9.41: minutes
    if (s >= MIN_SECS && s <= MAX_SECS) secs = s;
    else if (m >= 1 && m * 60 <= MAX_SECS) secs = m * 60;
    else if (windowSelect) secs = parseInt(windowSelect.value, 10) || 1800;
    syncSelect();
  })();
  if (windowSelect) {
    windowSelect.addEventListener("change", function () {
      secs = parseInt(windowSelect.value, 10) || 1800;
      keep("bookWindowSecs", String(secs));
      syncSelect();
      load();
    });
  }
  var remember = stored("bookRemember") === "1";
  if (rememberBox) {
    rememberBox.checked = remember;
    rememberBox.addEventListener("change", function () {
      remember = rememberBox.checked;
      keep("bookRemember", remember ? "1" : "0");
      if (data && data.available) draw();
    });
  }

  // Pause freezes the window where it is (as dragging back does); going
  // live again is the same as a double-click.
  function canPause() { return !!(data && data.available && (data.live || endMs)); }
  function togglePause() {
    if (!canPause()) return;
    if (endMs) { endMs = null; load(); return; }
    endMs = (shown || data).end;
    soon();
  }
  function syncPause() {
    if (!pauseBtn) return;
    pauseBtn.textContent = endMs ? "Go live" : "Pause";
    pauseBtn.setAttribute("aria-pressed", endMs ? "true" : "false");
    pauseBtn.disabled = !canPause();
  }
  if (pauseBtn) pauseBtn.addEventListener("click", togglePause);
  var hovering = false;
  canvas.addEventListener("mouseenter", function () { hovering = true; });
  canvas.addEventListener("mouseleave", function () { hovering = false; });
  document.addEventListener("keydown", function (ev) {
    if (!hovering || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    var key = ev.code;
    if (key !== "Space" && key !== "ArrowLeft" && key !== "ArrowRight") return;
    if (key === "Space" && ev.repeat) return;
    var tag = (ev.target && ev.target.tagName) || "";
    if (/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(tag) || (ev.target && ev.target.isContentEditable)) return;
    ev.preventDefault();
    if (key === "Space") togglePause();
    // Arrows: a tenth of the window each press.
    else if (view) pan((key === "ArrowLeft" ? -1 : 1) * view.plotW / 10);
  });

  function soon() {
    preview();
    if (loadSoon) clearTimeout(loadSoon);
    loadSoon = setTimeout(function () { loadSoon = null; load(); }, 120);
  }

  function token(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v && v.trim()) || fallback;
  }
  function rampColor(t) {
    t = Math.max(0, Math.min(1, t));
    var x = t * (RAMP.length - 1), i = Math.min(RAMP.length - 2, Math.floor(x)), f = x - i;
    var a = RAMP[i], b = RAMP[i + 1];
    return "rgb(" + Math.round(a[0] + (b[0] - a[0]) * f) + "," + Math.round(a[1] + (b[1] - a[1]) * f) + "," +
      Math.round(a[2] + (b[2] - a[2]) * f) + ")";
  }
  var etFmt = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit",
                                                  hour12: false });
  var etFmtS = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit",
                                                   second: "2-digit", hour12: false });
  function fmtNum(n) { return Math.round(n).toLocaleString("en-US"); }
  /** A circle's label: 52, 1.2k, 15k. */
  function fmtShort(n) {
    return n >= 10000 ? Math.round(n / 1000) + "k" : n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(Math.round(n));
  }
  function unit() { return target && target.symbol.charAt(0) === "/" ? "contracts" : "shares"; }
  function decimals(tick) { var s = String(tick); return s.indexOf(".") < 0 ? 0 : s.length - s.indexOf(".") - 1; }

  // Its tab and its sub-tab (Order flow) both on screen; the section's own
  // `hidden` (no book recorded here) is onScreen's.
  function tabShown() { return !(section.parentElement && section.parentElement.closest("[hidden]")); }
  function onScreen() { return tabShown() && document.visibilityState === "visible" && !section.hidden; }

  // One request at a time: asked again while one is out, the card only
  // notes it and asks once, for the view as it stands then, when the
  // answer is in. A trackpad gesture would otherwise queue a dozen slow
  // long-window requests, and the browser's few connections with them.
  var inFlight = false;
  var again = false;
  var lastLoadAt = 0;
  var shown = null;       // what's on screen: `data`, or a preview made from it

  function load() {
    if (!target) return;
    if (inFlight) { again = true; return; }
    again = false;
    inFlight = true;
    lastLoadAt = Date.now();
    var sym = target.symbol, day = target.day;
    var cols = Math.max(60, Math.min(900, Math.floor((canvas.clientWidth || 900) - AXIS_W - PROFILE_W)));
    var url = "/api/m/flow/book?symbol=" + encodeURIComponent(sym) + "&seconds=" + secs +
      "&columns=" + cols + (endMs ? "&end=" + Math.round(endMs) : "") +
      (day ? "&day=" + encodeURIComponent(day) : "");
    function done() {
      inFlight = false;
      if (again) load();
    }
    fetch(url, { headers: { Accept: "application/json" } }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (res) {
      // Another symbol or view asked for meanwhile: that answer will come.
      if (!again && target.symbol === sym && target.day === day) {
        data = res;
        section.hidden = !res.recorder;
        if (res.recorder) draw();
      } else if (target.symbol === sym && target.day === day) {
        data = res;   // kept for previews, not drawn
      }
      done();
    }).catch(function () {
      if (hint && !again) hint.textContent = "couldn't load the order book — retrying";
      done();
    });
  }

  /** The view asked for (secs, endMs), drawn at once from what's loaded:
   * each column takes the loaded column at its time, unknown time is left
   * blank, until the request for it answers. */
  function preview() {
    if (!data || !data.available || !data.columns.length) return;
    var n = data.columns.length;
    var ow = (data.end - data.start) / n;
    var end = endMs || (data.live ? Math.max(data.end, Date.now()) : data.end);
    var start = end - secs * 1000, w = (end - start) / n;
    var cols = new Array(n), unknown = new Array(n);
    for (var i = 0; i < n; i++) {
      var j = Math.floor((start + (i + 0.5) * w - data.start) / ow);
      if (j >= 0 && j < n) cols[i] = data.columns[j];
      else { cols[i] = null; unknown[i] = true; }
    }
    var trades = [];
    data.trades.forEach(function (t) {
      var c = Math.floor((data.start + (t[0] + 0.5) * ow - start) / w);
      if (c >= 0 && c < n) trades.push([c, t[1], t[2], t[3], t[4], t[5] || 0]);
    });
    var res = {};
    for (var k in data) res[k] = data[k];
    res.start = start; res.end = end; res.width = w; res.columns = cols; res.trades = trades;
    res.unknown = unknown; res.preview = true; res.live = !endMs && data.live;
    draw(res);
  }

  function schedule() {
    if (timer) clearInterval(timer);
    timer = setInterval(function () {
      if (!onScreen() || !data) return;
      // Live: again once the last answer is in, and no sooner than a
      // column's width (24 s at 6 hours), since a column shows no more.
      if (data.live) {
        if (!inFlight && Date.now() - lastLoadAt >= Math.max(POLL_MS, data.width || 0)) load();
      }
      // Drawn while the tab was hidden (no width): draw again at its size.
      else if (data.available && view && Math.abs(view.plotW + AXIS_W - canvas.clientWidth) > 2) draw();
    }, POLL_MS);
  }

  /** Best bid and ask of a column, or nulls. */
  function best(col) {
    return { bid: col && col.bids.length ? col.bids[0][0] : null, ask: col && col.asks.length ? col.asks[0][0] : null };
  }

  function draw(res) {
    if (titleEl) titleEl.textContent = target.symbol + " order book";
    res = res || data;
    shown = res;
    // The view under the pointer changed: the old reading no longer applies.
    if (tooltip) tooltip.classList.remove("visible");
    if (!res.available) {
      canvas.style.display = "none";
      placeholder.style.display = "";
      placeholder.textContent = res.reason || "No order book in this window.";
      if (hint) hint.textContent = "";
      if (legend) legend.textContent = "";
      syncPause();
      return;
    }
    var cols = res.columns, n = cols.length, tick = res.tick || 0.25;
    // Price range: around the best bid/ask and the trades, padded.
    var lo = Infinity, hi = -Infinity;
    cols.forEach(function (c) {
      var b = best(c);
      if (b.bid !== null) { lo = Math.min(lo, b.bid); hi = Math.max(hi, b.bid); }
      if (b.ask !== null) { lo = Math.min(lo, b.ask); hi = Math.max(hi, b.ask); }
    });
    res.trades.forEach(function (t) { lo = Math.min(lo, t[1]); hi = Math.max(hi, t[1]); });
    if (remember) {
      // Remembered levels reach as far as the book ever did: fit them all.
      cols.forEach(function (c) {
        if (!c) return;
        if (c.bids.length) lo = Math.min(lo, c.bids[c.bids.length - 1][0]);
        if (c.asks.length) hi = Math.max(hi, c.asks[c.asks.length - 1][0]);
      });
    }
    if (!isFinite(lo)) { lo = 0; hi = 1; }
    var pad = Math.max(8 * tick, (hi - lo) * 0.15);
    lo = Math.floor((lo - pad) / tick) * tick;
    hi = Math.ceil((hi + pad) / tick) * tick;
    if (priceZoom !== 1) {
      // Zoomed prices stay centred on the latest best bid/ask, so live
      // follows the price.
      var center = (lo + hi) / 2;
      for (var j = n - 1; j >= 0; j--) {
        var bb = best(cols[j]);
        if (bb.bid !== null && bb.ask !== null) { center = (bb.bid + bb.ask) / 2; break; }
      }
      var half = Math.max(4 * tick, (hi - lo) / 2 / priceZoom);
      lo = Math.floor((center - half) / tick) * tick;
      hi = Math.ceil((center + half) / tick) * tick;
    }

    var dpr = window.devicePixelRatio || 1;
    var cssW = canvas.clientWidth || canvas.parentNode.clientWidth || 900;
    canvas.style.display = "";
    placeholder.style.display = "none";
    canvas.width = Math.round(cssW * dpr);
    sizeHeight();
    canvas.height = Math.round(HEIGHT * dpr);
    canvas.style.height = HEIGHT + "px";
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    var plotW = cssW - AXIS_W - PROFILE_W, plotH = HEIGHT - AXIS_H;
    // Rows: one per tick, or several ticks per row when they'd be under 2 px.
    var ticks = Math.round((hi - lo) / tick) + 1;
    var per = Math.max(1, Math.ceil(ticks / (plotH / 2)));
    var step = tick * per;
    var rows = Math.ceil(ticks / per);
    var rowH = plotH / rows, colW = plotW / n;
    function rowOf(p) { return Math.floor((hi - p) / step + 1e-9); }
    function yOf(p) { return (hi - p) / step * rowH + rowH / 2; }

    // Scale: the 97th percentile of the sizes shown.
    var sizes = [];
    var grid = new Array(n);
    cols.forEach(function (c, i) {
      if (!c) return;
      var m = new Map();
      c.bids.concat(c.asks).forEach(function (lv) {
        if (lv[0] < lo || lv[0] > hi) return;
        var r = rowOf(lv[0]);
        m.set(r, (m.get(r) || 0) + lv[1]);
      });
      m.forEach(function (v) { sizes.push(v); });
      grid[i] = m;
    });
    sizes.sort(function (a, b) { return a - b; });
    var full = sizes.length ? sizes[Math.min(sizes.length - 1, Math.floor(sizes.length * 0.97))] : 1;

    // Remembered levels: a row's last seen size, carried on while the row
    // is outside the levels IBKR sends (beyond the 10th bid or offer).
    // Inside them, a row that's missing is empty, so it's forgotten. A gap
    // in the recording forgets everything; the window's start knows nothing.
    var mem = new Array(n);
    if (remember) {
      var last = new Map();
      cols.forEach(function (c, i) {
        if (!c || !grid[i]) { last.clear(); return; }
        var bandLo = c.bids.length ? c.bids[c.bids.length - 1][0] : (c.asks.length ? c.asks[0][0] : null);
        var bandHi = c.asks.length ? c.asks[c.asks.length - 1][0] : (c.bids.length ? c.bids[0][0] : null);
        var here = new Map();
        last.forEach(function (v, r) {
          if (grid[i].has(r)) return;
          var top = hi - r * step, bottom = top - step;
          var inside = bandLo !== null && top >= bandLo && bottom < bandHi;
          if (inside) last.delete(r); else here.set(r, v);
        });
        grid[i].forEach(function (v, r) { last.set(r, v); });
        if (here.size) mem[i] = here;
      });
    }

    ctx.fillStyle = BG;
    ctx.fillRect(0, 0, plotW, plotH);
    var gapFill = "rgba(255,255,255,0.05)";
    for (var i = 0; i < n; i++) {
      var x = i * colW;
      if (!grid[i]) {
        if (res.unknown && res.unknown[i]) continue;   // a preview's not-yet-loaded time
        ctx.fillStyle = gapFill;
        ctx.fillRect(x, 0, Math.ceil(colW), plotH);
        continue;
      }
      grid[i].forEach(function (v, r) {
        ctx.fillStyle = rampColor(Math.sqrt(Math.min(1, v / full)));
        ctx.fillRect(x, r * rowH, Math.ceil(colW), Math.ceil(rowH));
      });
      if (mem[i]) {
        ctx.globalAlpha = 0.4;
        mem[i].forEach(function (v, r) {
          ctx.fillStyle = rampColor(Math.sqrt(Math.min(1, v / full)));
          ctx.fillRect(x, r * rowH, Math.ceil(colW), Math.ceil(rowH));
        });
        ctx.globalAlpha = 1;
      }
    }

    // Best bid and ask: step lines.
    function line(which, color) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      var drawing = false;
      for (var i = 0; i < n; i++) {
        var p = best(cols[i])[which];
        if (p === null || p < lo || p > hi) { drawing = false; continue; }
        var y = yOf(p);
        if (!drawing) { ctx.moveTo(i * colW, y); drawing = true; } else ctx.lineTo(i * colW, y);
        ctx.lineTo((i + 1) * colW, y);
      }
      ctx.stroke();
    }
    var bull = token("--bull", "#16a34a"), bear = token("--bear", "#dc2626");
    line("bid", bull);
    line("ask", bear);

    // Trades: smallest first, so a big circle's number stays on top.
    var maxT = 1;
    res.trades.forEach(function (t) { maxT = Math.max(maxT, t[2] + t[3] + t[4]); });
    var maxR = Math.max(6, Math.min(18, rowH * 6, colW * 6));
    var bubbles = [];
    res.trades.forEach(function (t) {
      var tot = t[2] + t[3] + t[4];
      if (t[1] < lo || t[1] > hi || !tot) return;
      bubbles.push({ x: (t[0] + 0.5) * colW, y: yOf(t[1]), r: Math.max(2, maxR * Math.sqrt(tot / maxT)), tot: tot, t: t });
    });
    bubbles.sort(function (a, b) { return a.tot - b.tot; });
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = "bold 10px system-ui, sans-serif";
    bubbles.forEach(function (b) {
      var t = b.t;
      ctx.beginPath();
      ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2);
      ctx.fillStyle = t[2] > t[3] ? bull : t[3] > t[2] ? bear : "rgba(200,200,200,0.8)";
      ctx.globalAlpha = 0.85;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.strokeStyle = "rgba(255,255,255,0.6)";
      ctx.lineWidth = 0.75;
      ctx.stroke();
      if (b.r >= LABEL_R) {
        ctx.lineWidth = 3;
        ctx.strokeStyle = "rgba(0,0,0,0.75)";
        ctx.strokeText(fmtShort(b.tot), b.x, b.y);
        ctx.fillStyle = "#fff";
        ctx.fillText(fmtShort(b.tot), b.x, b.y);
      }
    });
    ctx.textAlign = "left";

    // Traded by price: every trade in the window, per row.
    var profile = new Map(), maxP = 0;
    res.trades.forEach(function (t) {
      if (t[1] < lo || t[1] > hi) return;
      var r = rowOf(t[1]);
      var v = profile.get(r) || [0, 0, 0, 0];
      v[0] += t[2]; v[1] += t[3]; v[2] += t[4]; v[3] += t[5] || 0;
      profile.set(r, v);
      maxP = Math.max(maxP, v[0] + v[1] + v[2]);
    });
    ctx.fillStyle = BG;
    ctx.fillRect(plotW, 0, PROFILE_W, plotH);
    ctx.fillStyle = "rgba(255,255,255,0.25)";
    ctx.fillRect(plotW, 0, 1, plotH);
    var barW = PROFILE_W - 6, barH = Math.max(1, rowH - (rowH > 3 ? 1 : 0));
    profile.forEach(function (v, r) {
      var x = plotW + 3, y = r * rowH;
      [[v[0], bull], [v[1], bear], [v[2], "rgba(200,200,200,0.8)"]].forEach(function (part) {
        var w = maxP ? barW * part[0] / maxP : 0;
        if (w <= 0) return;
        ctx.fillStyle = part[1];
        ctx.fillRect(x, y, Math.max(1, w), barH);
        x += w;
      });
    });

    // Axes: prices right, times below.
    ctx.fillStyle = token("--surface-1", "#fff");
    ctx.fillRect(plotW + PROFILE_W, 0, AXIS_W, HEIGHT);
    ctx.fillRect(0, plotH, cssW, AXIS_H);
    ctx.fillStyle = token("--text-muted", "#888");
    ctx.font = "11px system-ui, sans-serif";
    ctx.textBaseline = "middle";
    var dec = decimals(tick);
    var labelEvery = Math.max(1, Math.ceil(16 / rowH));
    // Round prices: a label every `labelEvery` rows, on a multiple of it.
    for (var r = 0; r < rows; r++) {
      var price = hi - r * step;
      if (Math.round(price / step) % labelEvery) continue;
      ctx.fillText(price.toFixed(dec), plotW + PROFILE_W + 6, r * rowH + rowH / 2);
    }
    ctx.textBaseline = "top";
    var span = res.end - res.start;
    var marks = Math.max(2, Math.floor(plotW / 110));
    for (var k = 0; k <= marks; k++) {
      var tms = res.start + span * k / marks;
      var label = (span <= 600000 ? etFmtS : etFmt).format(new Date(tms));
      var lx = plotW * k / marks;
      ctx.textAlign = k === 0 ? "left" : k === marks ? "right" : "center";
      ctx.fillText(label, lx, plotH + 5);
    }
    ctx.textAlign = "left";

    view = { lo: lo, hi: hi, step: step, rowH: rowH, colW: colW, plotW: plotW, plotH: plotH, n: n, dec: dec,
             mem: mem, bubbles: bubbles, profile: profile, grid: grid };
    syncPause();
    if (hint) {
      var where = res.live ? "live"
        : endMs ? "paused at " + etFmtS.format(new Date(res.end)) + " ET · double-click or space for live"
        : "last recorded " + etFmt.format(new Date(res.end - 60000)) + " ET";
      if (priceZoom !== 1 && !endMs) where += " · double-click to reset";
      if (res.preview) where += " · loading…";
      hint.textContent = where + (res.tradeSource ? " · trades from " + res.tradeSource : "");
    }
    if (legend) {
      legend.textContent = "Brightest = " + fmtNum(full) + "+ resting" + (per > 1 ? " · " + per + " ticks a row" : "") +
        " · green line best bid, red best ask · circles: trades, green bought, red sold, the number is " +
        unit() + " traded (hover one for its prints and the size resting there before and after)" +
        " · strip by the prices: traded at each price in this window" +
        (remember ? " · faded: last seen size, outside the 10 levels IBKR sends (may have been pulled since)." : ".");
    }
  }

  /** Resting size at a price row in one column: { bid, ask }. */
  function restingAt(col, pHi, pLo) {
    var out = { bid: 0, ask: 0 };
    if (!col) return out;
    col.bids.forEach(function (l) { if (l[0] <= pHi && l[0] > pLo) out.bid += l[1]; });
    col.asks.forEach(function (l) { if (l[0] <= pHi && l[0] > pLo) out.ask += l[1]; });
    return out;
  }
  function restingText(r) {
    var parts = [];
    if (r.bid) parts.push(fmtNum(r.bid) + " bid");
    if (r.ask) parts.push(fmtNum(r.ask) + " offered");
    return parts.join(", ") || "nothing";
  }
  /** The nearest recorded column before (dir -1) or after (+1) column c. */
  function nearCol(cur, c, dir) {
    for (var i = c + dir, k = 0; i >= 0 && i < cur.columns.length && k < 30; i += dir, k++) {
      if (cur.columns[i]) return cur.columns[i];
    }
    return null;
  }
  function tradedLines(v) {
    var tot = v[0] + v[1] + v[2];
    var lines = ["Traded " + fmtNum(tot) + " " + unit() + (v[3] ? " in " + fmtNum(v[3]) + " print" + (v[3] === 1 ? "" : "s") : "")];
    var sides = ["bought " + fmtNum(v[0]), "sold " + fmtNum(v[1])];
    if (v[2]) sides.push("mid or unknown " + fmtNum(v[2]));
    lines.push(sides.join(" · "));
    return lines;
  }

  function showTip(ev) {
    var cur = shown || data;
    if (!view || !cur || !cur.available) return;
    var rect = canvas.getBoundingClientRect();
    var x = ev.clientX - rect.left, y = ev.clientY - rect.top;
    if (x < 0 || y < 0 || x >= view.plotW + PROFILE_W || y >= view.plotH) { tooltip.classList.remove("visible"); return; }
    var row = Math.floor(y / view.rowH);
    var pHi = view.hi - row * view.step, pLo = pHi - view.step + 1e-9;
    var colMs = (cur.end - cur.start) / cur.columns.length;
    var priceText = pHi.toFixed(view.dec) + (view.step > (cur.tick || 0) * 1.5 ? "-" + (pLo + 1e-9).toFixed(view.dec) : "");
    var lines;
    if (x >= view.plotW) {
      // The traded-by-price strip: this row over the whole window.
      var pv = view.profile.get(row);
      lines = [priceText + " · whole window"];
      lines = lines.concat(pv ? tradedLines(pv) : ["Nothing traded at this price"]);
    } else {
      // A circle under the pointer: the one drawn on top (the largest)
      // that it's inside, as the eye reads overlapping circles; else the
      // nearest within a few pixels of its edge.
      var hit = null, bestD = Infinity;
      view.bubbles.forEach(function (b) {
        var d = Math.hypot(b.x - x, b.y - y);
        if (d <= b.r) { hit = b; bestD = -1; }
        else if (bestD >= 0 && d <= b.r + 3 && d < bestD) { hit = b; bestD = d; }
      });
      if (hit) {
        var t = hit.t, c = t[0];
        var t0 = cur.start + c * colMs, t1 = t0 + colMs;
        var ph = t[1] + 1e-9, pl = t[1] - 1e-9;
        lines = [etFmtS.format(new Date(t0)) + "-" + etFmtS.format(new Date(t1)) + " ET · " + t[1].toFixed(view.dec)];
        lines = lines.concat(tradedLines([t[2], t[3], t[4], t[5] || 0]));
        var before = nearCol(cur, c, -1) || cur.columns[c], after = nearCol(cur, c, 1);
        lines.push("Resting at " + t[1].toFixed(view.dec) + ": before " + restingText(restingAt(before, ph, pl)) +
                   (after ? ", after " + restingText(restingAt(after, ph, pl)) : ", after: not yet recorded"));
      } else {
        var c2 = Math.floor(x / view.colW);
        var col = cur.columns[c2];
        var here = restingAt(col, pHi, pLo);
        var bought = 0, sold = 0;
        cur.trades.forEach(function (t) {
          if (t[0] === c2 && t[1] <= pHi && t[1] > pLo) { bought += t[2]; sold += t[3]; }
        });
        lines = [etFmtS.format(new Date(cur.start + c2 * colMs)) + " ET · " + priceText];
        if (!col) lines.push("not recorded");
        else {
          if (here.bid) lines.push("Resting bids " + fmtNum(here.bid));
          if (here.ask) lines.push("Resting offers " + fmtNum(here.ask));
          var seen = !here.bid && !here.ask && view.mem && view.mem[c2] && view.mem[c2].get(row);
          if (seen) lines.push("Last seen " + fmtNum(seen) + " resting (outside IBKR's 10 levels now)");
          else if (!here.bid && !here.ask) lines.push("Nothing resting");
        }
        if (bought || sold) lines.push("Traded: bought " + fmtNum(bought) + ", sold " + fmtNum(sold));
        var pv2 = view.profile.get(row);
        if (pv2) lines.push("This price, whole window: traded " + fmtNum(pv2[0] + pv2[1] + pv2[2]) + " " + unit());
      }
    }
    tooltip.textContent = "";
    lines.forEach(function (l, i) {
      var d = document.createElement("div");
      d.textContent = l;
      if (i === 0) d.style.fontWeight = "600";
      tooltip.appendChild(d);
    });
    tooltip.classList.add("visible");
    // Clear of the pointer arrow (about 12 x 20 px down and right of the
    // tip): to its right, or to its left near the right edge.
    var tw = tooltip.offsetWidth || 180, th = tooltip.offsetHeight || 60;
    var tx = x + 24 + tw <= rect.width ? x + 24 : Math.max(0, x - 16 - tw);
    tooltip.style.left = tx + "px";
    tooltip.style.top = Math.max(0, Math.min(y - 16, rect.height - th)) + "px";
  }
  canvas.addEventListener("mousemove", function (ev) { if (!drag) showTip(ev); });
  canvas.addEventListener("mouseleave", function () { tooltip.classList.remove("visible"); });

  // Mouse: the wheel zooms time around the pointer (live stays pinned to
  // now), or the prices over the price axis; dragging moves back in time;
  // a double-click returns to live and fitted prices.
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
  /** Move the window by `px` pixels of the plot (positive = later). */
  function pan(px) {
    if (!view || !data || !data.available) return;
    var cur = shown || data;
    var base = endMs || cur.end;
    var e = base + px / view.plotW * (cur.end - cur.start);
    endMs = target.day || e < Date.now() ? e : null;
    soon();
  }
  // Wheel deltas in pixels; a line is about 16 px, a page a plot's width.
  function px(d, mode) { return mode === 1 ? d * 16 : mode === 2 ? d * (view ? view.plotW : 800) : d; }
  var wheelAcc = 0;       // vertical movement not yet turned into a zoom step
  var WHEEL_STEP = 50;    // pixels per zoom step: a mouse notch, or a short trackpad swipe
  var ZOOM_GAP_MS = 150;
  var lastZoomAt = 0;
  canvas.addEventListener("wheel", function (ev) {
    if (!view || !data || !data.available || (!ev.deltaY && !ev.deltaX)) return;
    ev.preventDefault();
    var dx = px(ev.deltaX, ev.deltaMode), dy = px(ev.deltaY, ev.deltaMode);
    // Sideways (two-finger swipe, or Shift + wheel): through time.
    if (Math.abs(dx) > Math.abs(dy) || ev.shiftKey) {
      pan(Math.abs(dx) > Math.abs(dy) ? dx : dy);
      return;
    }
    // At most one zoom step per ZOOM_GAP_MS, movement in between dropped:
    // a trackpad's momentum after the fingers lift can't race to 6 hours.
    if (Date.now() - lastZoomAt < ZOOM_GAP_MS) { wheelAcc = 0; return; }
    wheelAcc += dy;
    if (Math.abs(wheelAcc) < WHEEL_STEP) return;
    var out = wheelAcc > 0;
    wheelAcc = 0;
    lastZoomAt = Date.now();
    var rect = canvas.getBoundingClientRect();
    var x = ev.clientX - rect.left;
    if (x >= view.plotW) {
      priceZoom = clamp(priceZoom * (out ? 1 / ZOOM_STEP : ZOOM_STEP), 0.5, 40);
      if (Math.abs(priceZoom - 1) < 0.05) priceZoom = 1;
      draw(shown);
      return;
    }
    var s = niceSecs(secs * (out ? ZOOM_STEP : 1 / ZOOM_STEP));
    if (s === secs) s = niceSecs(secs + (out ? 1 : -1) * (secs < 60 ? 1 : secs < 600 ? 5 : secs < 3600 ? 60 : 300));
    s = clamp(s, MIN_SECS, MAX_SECS);
    if (s === secs) return;
    if (endMs || !data.live) {
      // Keep the moment under the pointer where it is.
      var f = clamp(x / view.plotW, 0, 1);
      var cur = shown || data;
      var t = cur.start + f * (cur.end - cur.start);
      var e = t + (1 - f) * s * 1000;
      endMs = target.day || e < Date.now() ? e : null;
    }
    secs = s;
    keep("bookWindowSecs", String(secs));
    syncSelect();
    soon();
  }, { passive: false });
  canvas.addEventListener("mousedown", function (ev) {
    if (ev.button !== 0 || !view || !data || !data.available) return;
    var rect = canvas.getBoundingClientRect();
    if (ev.clientX - rect.left >= view.plotW) return;
    var cur = shown || data;
    drag = { x: ev.clientX, end: endMs || cur.end, span: cur.end - cur.start };
    canvas.style.cursor = "grabbing";
    tooltip.classList.remove("visible");
    ev.preventDefault();
  });
  window.addEventListener("mousemove", function (ev) {
    if (!drag || !view) return;
    var e = drag.end - (ev.clientX - drag.x) / view.plotW * drag.span;
    endMs = target.day || e < Date.now() ? e : null;
    soon();
  });
  window.addEventListener("mouseup", function () {
    if (!drag) return;
    drag = null;
    canvas.style.cursor = "";
  });
  // ---- height -------------------------------------------------------------
  (function () {
    var h = parseInt(stored("bookHeight"), 10);
    if (h >= MIN_HEIGHT && h <= MAX_HEIGHT) ownHeight = h;
  })();
  /** HEIGHT for the next draw: the handle's height, or the window's height
   *  less FIT_MARGIN, so scrolled to the card's controls the whole heatmap
   *  and its legend are on screen. */
  function sizeHeight() {
    var h = ownHeight === null ? window.innerHeight - FIT_MARGIN : ownHeight;
    HEIGHT = Math.round(clamp(h, MIN_HEIGHT, MAX_HEIGHT));
  }
  var handle = document.getElementById("bookResize");
  if (handle) {
    var resizing = null;   // { y, h } while dragging the handle
    handle.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0) return;
      resizing = { y: ev.clientY, h: HEIGHT };
      handle.setPointerCapture(ev.pointerId);
      handle.classList.add("active");
      ev.preventDefault();
    });
    handle.addEventListener("pointermove", function (ev) {
      if (!resizing) return;
      var h = Math.round(clamp(resizing.h + ev.clientY - resizing.y, MIN_HEIGHT, MAX_HEIGHT));
      if (h === ownHeight) return;
      ownHeight = h;
      if (data && data.available) draw();
    });
    function endResize() {
      if (!resizing) return;
      resizing = null;
      handle.classList.remove("active");
      if (ownHeight !== null) keep("bookHeight", String(ownHeight));
    }
    handle.addEventListener("pointerup", endResize);
    handle.addEventListener("pointercancel", endResize);
    handle.addEventListener("dblclick", function () {
      ownHeight = null;
      try { localStorage.removeItem("bookHeight"); } catch (e) { /* nothing kept */ }
      if (data && data.available) draw();
    });
  }

  canvas.addEventListener("dblclick", function () {
    endMs = null;
    priceZoom = 1;
    load();
  });
  window.addEventListener("resize", function () { if (data && data.available && !section.hidden) draw(); });
  // Drawn while another tab was showing, it had no width to go by.
  document.addEventListener("od:tab-shown", function (ev) {
    if (!(ev && ev.detail && ev.detail.name === "flow" && target) || !tabShown()) return;
    if (data && data.live) load(); else if (data && data.available) draw();
  });
  document.addEventListener("visibilitychange", function () { if (onScreen() && data && data.live) load(); });

  document.addEventListener("gex:flow-combo", function (ev) {
    var d = ev && ev.detail;
    if (!d || !d.symbol || d.pending) return;
    if (target && target.symbol === d.symbol && target.day === d.day) return;
    target = { symbol: d.symbol, day: /^\d{4}-\d{2}-\d{2}$/.test(d.day || "") ? d.day : "" };
    data = null;
    endMs = null;
    priceZoom = 1;
    load();
    schedule();
  });
})();
