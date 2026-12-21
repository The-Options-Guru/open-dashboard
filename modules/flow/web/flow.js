// Aggressor flow: per-strike contracts bought at the ask minus sold at the bid,
// over time — the signed counterpart of the volume-flow chart. Coloured by
// direction, not by sign: green (--bull) for calls bought / puts sold, red
// (--bear) for calls sold / puts bought (bullishSign()). Data comes from
// the recorded tape through /api/m/flow/minutes. Spot comes from the same
// place when the tape carried it (each minute's `spot`, 2026-09-26), else
// from the GEX tab's readings, /api/m/gex/gex-history -- see
// mergeSpotPoints(). Without the GEX module that fallback is just absent.
//
// It follows the shell's selection (web/js/selection.js): read once at start
// with OpenDashboard.selection(), then the `od:selection` event.
//
// Three rules that are easy to undo:
//
//  - **A minute missing from the server means nothing was recording; an empty
//    one means nothing traded.** The tape feed sends an empty row for every
//    minute it was connected, so a bucket with no recorded minute
//    is drawn as a gap, never as neutral cells. Drawing an outage as a quiet
//    market is the one way this chart could state a falsehood. A minute the
//    recorder was connected for only part of (`partial`) is drawn, but marked
//    like a bucket missing minutes, so a half-lost minute doesn't read as a
//    slow one.
//  - **Mid and no-quote prints are shown, never split.** They are excluded
//    from bought/sold and reported as their own share in the summary and the
//    tooltip. Splitting them 50/50 would invent a direction.
//  - **Spread legs are taken out by default, and an unseparated minute is a
//    gap, not a guess.** A multi-leg spread prints as a buy at one strike and
//    a sell at another -- one hedged trade drawn as two opposite directional
//    ones. Each minute carries `pkgStrikes`, the part of its counts that were
//    spread legs, and the Prints selector removes them (the default), keeps
//    them, or shows them alone. A minute recorded before that separation
//    existed has no `pkgStrikes`; in the two views that need it, it is drawn
//    as unrecorded rather than as if it held no spreads.
//  - **Premium is the same tape in dollars, and a minute without it is a gap.**
//    Each minute carries `premStrikes` (and `pkgPremStrikes`) since
//    2026-10-27; one sent by an older recorder has none, and the Premium
//    measure draws it as unrecorded rather than as a minute where nothing
//    traded.
//  - **One hover handler on the SVG, not one per cell.** At 1-minute buckets
//    the grid can reach thousands of cells; per-cell listeners and tab stops
//    are what the volume-flow chart does at a tenth of this density.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;
  var etClock = OpenDashboard.util.etClock;
  var etDate = OpenDashboard.util.etDate;
  var sessionLabel = OpenDashboard.util.sessionLabel;

  var svg = document.getElementById("aggFlow");
  // Fresh JS against cached HTML: no card, nothing to do.
  if (!svg) return;
  var card = document.getElementById("aggFlowCard");
  var placeholder = document.getElementById("aggFlowPlaceholder");
  var legend = document.getElementById("aggFlowLegend");
  var legendMin = document.getElementById("aggFlowLegendMin");
  var legendMax = document.getElementById("aggFlowLegendMax");
  var tooltip = document.getElementById("aggFlowTooltip");
  var hint = document.getElementById("aggFlowHint");
  var summary = document.getElementById("aggFlowSummary");
  var viewSelect = document.getElementById("aggFlowView");
  var bucketSelect = document.getElementById("aggFlowBucket");
  var sessionSelect = document.getElementById("aggFlowSession");
  var sessionField = document.getElementById("aggFlowSessionField");
  var spreadsSelect = document.getElementById("aggFlowSpreads");
  var sourceSelect = document.getElementById("aggFlowSource");
  var sourceField = document.getElementById("aggFlowSourceField");
  var recordedNote = document.getElementById("aggFlowRecorded");
  var allField = document.getElementById("aggFlowAllField");
  var allCheck = document.getElementById("aggFlowAll");
  var measureSelect = document.getElementById("aggFlowMeasure");
  var SPREADS_KEY = "aggFlowSpreads";
  var MEASURE_KEY = "aggFlowMeasure";

  var MINUTE = 60000;
  var POLL_MS = 60000;
  // The tape feed re-sends its last 3 minutes on every push; re-fetch a little
  // more than that so corrected minutes replace what's held here.
  var REFETCH_MINUTES = 5;
  var MAX_ROWS = 60;
  // Share of volume the strike window aims to cover before the row cap.
  var ROW_VOLUME_SHARE = 0.92;
  var SPOT_ROWS = 15;     // traded strikes kept on each side of spot's path
  // Colour saturates at this percentile of |value|, so one block trade can't
  // wash out every other cell. The tooltip always carries the exact figure.
  var COLOR_PERCENTILE = 0.98;
  // Runs of unrecorded buckets longer than this collapse to one gap column.
  var MAX_GAP_COLUMNS = 2;
  // A spot reading is used for a bucket if it falls within this long before
  // the bucket's end; gex_series is written only on refreshes (~5 min).
  // Also how near a recorded minute must be for it to displace a GEX reading.
  var SPOT_LOOKBACK_MS = 10 * MINUTE;
  var ROW_GAP = 2;
  var COL_GAP = 1;
  var TOOLTIP_GAP = 14;

  var combo = null;          // {symbol, root, expiration, day} actually drawn
  var selected = null;       // the shell's selection
  var sessions = [];         // [{day, expiration, minutes, firstMs, lastMs}] newest day first
  var sessionsKey = "";      // "SYMBOL:ROOT" the list above belongs to
  var sessionsLoaded = false;
  var picked = "";           // day chosen in the session picker; "" = follow
  var pickedExp = "";        // with it, a later expiration that day; "" = the day's front
  var autoFallback = false;  // showing the last recorded session on our own
  var columns = null;        // column names from the server
  var minutes = new Map();   // minuteMs -> rows [[strike, 12 counts]]
  var pkgMinutes = new Map(); // minuteMs -> spread-leg rows; absent = not separated
  var premMinutes = new Map(); // minuteMs -> rows in premium dollars; absent = not sent
  var pkgPremMinutes = new Map(); // minuteMs -> spread-leg rows in dollars
  var partialMinutes = new Set(); // minuteMs recorded for only part of the minute
  var spotPoints = [];       // [{tsMs, spot}] -- mergeSpotPoints(tape, gex)
  var tapeSpot = new Map();  // minuteMs -> the tape's spot for that minute
  var pollTimer = null;
  var fetchSeq = 0;
  var layout = null;         // geometry of the last render, for hover lookup
  // Which connection's tape is drawn. "" lets the server choose (the one
  // serving trade_stream, else the newest); the Source picker sets it, and it
  // only appears when more than one connection has tape for the symbol.
  // Tape from two sources is never combined.
  var source = "";
  var sources = [];          // every source with tape for the symbol and root
  var drawnSource = "";      // the one the server read for what's on screen

  // ---- formatting ------------------------------------------------------

  function etMinutes(ms) {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date(ms));
    var h = 0, m = 0;
    parts.forEach(function (p) {
      if (p.type === "hour") h = parseInt(p.value, 10) % 24;
      if (p.type === "minute") m = parseInt(p.value, 10);
    });
    return h * 60 + m;
  }
  /** A future ("/ES"): its day is its session, 18:00 ET the evening before
   *  to 17:00 ET (core/sessions.py), and its past sessions are drawn whole. */
  function isFutureSym(c) { return !!c && (c.symbol || "").charAt(0) === "/"; }
  /** Today's trading day for `c`: a future's is tomorrow's from 18:00 ET;
   *  a stock's tape day is the UTC date, tomorrow's from 20:00 ET (19:00 in
   *  winter), so overnight recording is the next day's (core/sessions.py
   *  tape_day). */
  function todayFor(c) {
    var now = Date.now();
    if (!isFutureSym(c)) return new Date(now).toISOString().slice(0, 10);
    return etDate(etMinutes(now) >= 18 * 60 ? now + 12 * 3600 * 1000 : now);
  }
  function fmtInt(n) {
    return Math.round(n).toLocaleString("en-US");
  }
  function fmtSigned(n) {
    return (n > 0 ? "+" : n < 0 ? "−" : "") + fmtInt(Math.abs(n));
  }
  function fmtCompact(n) {
    var a = Math.abs(n);
    var s = a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? (a / 1e3).toFixed(1) + "K" : String(Math.round(a));
    return s;
  }
  // The same three in the measure shown: contracts, or premium dollars.
  function premium() { return !!measureSelect && measureSelect.value === "premium"; }
  function fmtVal(n) { return premium() ? "$" + fmtCompact(n) : fmtInt(n); }
  function fmtSignedVal(n) { return (n > 0 ? "+" : n < 0 ? "\u2212" : "") + fmtVal(Math.abs(n)); }
  function fmtCompactVal(n) { return (premium() ? "$" : "") + fmtCompact(n); }
  // ---- pure data shaping (kept free of the DOM so it can be tested) ----

  /** Column positions by name, so the server's order is never hard-coded. */
  function columnIndex(cols) {
    var ix = {};
    cols.forEach(function (name, i) { ix[name] = i; });
    return ix;
  }

  /** One strike row → the six numbers this chart uses. */
  function sides(row, ix) {
    return {
      cb: row[ix.callAsk] + row[ix.callNearAsk],
      cs: row[ix.callBid] + row[ix.callNearBid],
      cu: row[ix.callMid] + row[ix.callNone],
      pb: row[ix.putAsk] + row[ix.putNearAsk],
      ps: row[ix.putBid] + row[ix.putNearBid],
      pu: row[ix.putMid] + row[ix.putNone],
    };
  }

  /**
   * Which way a view's value leans: calls bought and puts sold are bullish,
   * calls sold and puts bought bearish. So a positive "puts bought − sold"
   * is bearish, while the other two views are bullish when positive. The
   * cell colour follows this, not the sign of the number shown.
   */
  function bullishSign(view) {
    return view === "puts" ? -1 : 1;
  }

  function viewValue(s, view) {
    if (view === "puts") return s.pb - s.ps;
    if (view === "tilt") return (s.cb - s.cs) - (s.pb - s.ps);
    return s.cb - s.cs;
  }

  /**
   * One minute's rows for a Prints mode: "all" as recorded, "outright" with
   * the spread legs subtracted, "spreads" the legs alone. Returns null when
   * the mode needs the separation and the minute doesn't have it (`pkg`
   * undefined) -- the caller draws that as unrecorded, never as "no spreads".
   * Subtraction floors at 0; the server refuses legs above the total, so
   * that only guards against a hand-edited row.
   */
  function minuteRows(rows, pkg, mode) {
    if (mode === "all") return rows;
    if (!pkg) return null;
    if (mode === "spreads") return pkg;
    var byStrike = new Map();
    pkg.forEach(function (r) { byStrike.set(r[0], r); });
    return rows.map(function (r) {
      var p = byStrike.get(r[0]);
      if (!p) return r;
      return r.map(function (v, i) { return i === 0 ? v : Math.max(0, v - p[i]); });
    });
  }

  /** The minute map a mode draws, plus how many minutes it had to leave
   *  out for want of separation. */
  function viewMinutes(minuteMap, pkgMap, mode) {
    var out = new Map();
    var missing = 0;
    minuteMap.forEach(function (rows, m) {
      var r = minuteRows(rows, pkgMap.get(m), mode);
      if (r) out.set(m, r);
      else missing++;
    });
    return { minutes: out, missing: missing };
  }

  /**
   * Minutes → time buckets. Every bucket from the first recorded minute to the
   * last is returned, with `recorded` = how many of its minutes the server
   * has; a bucket with 0 recorded minutes was not observed at all.
   */
  function buildBuckets(minuteMap, ix, bucketMs, fromMs) {
    var keys = Array.from(minuteMap.keys()).filter(function (m) { return m >= fromMs; }).sort(function (a, b) { return a - b; });
    if (!keys.length) return [];
    var first = Math.floor(keys[0] / bucketMs) * bucketMs;
    var last = Math.floor(keys[keys.length - 1] / bucketMs) * bucketMs;
    var byStart = new Map();
    for (var t = first; t <= last; t += bucketMs) {
      byStart.set(t, { t0: t, t1: t + bucketMs, recorded: 0, partial: 0, strikes: new Map() });
    }
    keys.forEach(function (m) {
      var b = byStart.get(Math.floor(m / bucketMs) * bucketMs);
      b.recorded++;
      if (partialMinutes.has(m)) b.partial++;
      minuteMap.get(m).forEach(function (row) {
        var s = sides(row, ix);
        var acc = b.strikes.get(row[0]);
        if (!acc) { acc = { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 }; b.strikes.set(row[0], acc); }
        acc.cb += s.cb; acc.cs += s.cs; acc.cu += s.cu;
        acc.pb += s.pb; acc.ps += s.ps; acc.pu += s.pu;
      });
    });
    return Array.from(byStart.values());
  }

  /** How many of the shown minutes were recorded for only part of the minute. */
  function partialCount(minuteMap) {
    var n = 0;
    minuteMap.forEach(function (_, m) { if (partialMinutes.has(m)) n++; });
    return n;
  }

  /**
   * Drop runs of unrecorded buckets down to at most `maxRun` columns, marking
   * the bucket after a collapsed run so the axis can show the jump.
   */
  function compactGaps(buckets, maxRun) {
    var out = [];
    var run = 0;
    buckets.forEach(function (b) {
      if (b.recorded === 0) {
        run++;
        if (run <= maxRun) out.push(b);
        return;
      }
      if (run > maxRun) b.afterCollapsed = true;
      run = 0;
      out.push(b);
    });
    return out;
  }

  function strikeVolumes(buckets) {
    var vol = new Map();
    buckets.forEach(function (b) {
      b.strikes.forEach(function (s, k) {
        vol.set(k, (vol.get(k) || 0) + s.cb + s.cs + s.cu + s.pb + s.ps + s.pu);
      });
    });
    return vol;
  }

  /**
   * Strikes to show, highest first, as byexp.js spotRows picks them but
   * around spot's path, since spot moves across this chart: every traded
   * strike between its low and high first (nearest its middle if even they
   * overflow), then up to SPOT_ROWS traded strikes beyond each, as many as
   * fit, then the busiest of the rest until maxRows. Picked as one
   * contiguous range by volume instead, deep cheap puts pulled spot to the
   * grid's edge under Contracts (/ES overnight, 2026-11-03); with the
   * beyond rows taken first, a 200-point day cut the path's own ends
   * (/ES 7495-7515 hidden, 7500 the day's busiest there, 2026-11-04).
   * With no spot, pickRows.
   */
  function spotRows(buckets, maxRows, lo, hi) {
    var vol = strikeVolumes(buckets);
    var keys = Array.from(vol.keys()).filter(function (k) { return vol.get(k) > 0; });
    var mid = (lo + hi) / 2;
    var rows = new Set(keys.filter(function (k) { return k >= lo && k <= hi; })
      .sort(function (a, b) { return Math.abs(a - mid) - Math.abs(b - mid); })
      .slice(0, maxRows));
    var above = keys.filter(function (k) { return k > hi; }).sort(function (a, b) { return a - b; });
    var below = keys.filter(function (k) { return k < lo; }).sort(function (a, b) { return b - a; });
    // Beyond each side in turn, nearest first, so a short side leaves its
    // share to the other.
    for (var n = 0; n < SPOT_ROWS && rows.size < maxRows && (n < above.length || n < below.length); n++) {
      if (n < above.length) rows.add(above[n]);
      if (n < below.length && rows.size < maxRows) rows.add(below[n]);
    }
    keys.sort(function (a, b) { return vol.get(b) - vol.get(a); });
    for (var i = 0; i < keys.length && rows.size < maxRows; i++) rows.add(keys[i]);
    return Array.from(rows).sort(function (a, b) { return b - a; });
  }

  /**
   * Indexes into `rows` (highest first) after which traded strikes are left
   * out, so the grid can mark the jump instead of drawing the two rows as
   * neighbours.
   */
  function skippedAfter(buckets, rows) {
    var vol = strikeVolumes(buckets);
    var shown = new Set(rows);
    var traded = Array.from(vol.keys()).filter(function (k) { return vol.get(k) > 0 && !shown.has(k); });
    var out = new Set();
    for (var i = 0; i + 1 < rows.length; i++) {
      var hi = rows[i], lo = rows[i + 1];
      if (traded.some(function (k) { return k < hi && k > lo; })) out.add(i);
    }
    return out;
  }

  /**
   * Strikes to show, highest first: the contiguous range holding most of the
   * volume, trimmed from whichever end is quieter until it fits MAX_ROWS.
   */
  function pickRows(buckets, maxRows, share) {
    var vol = strikeVolumes(buckets);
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

  /** The p-th percentile of the non-zero |values|, at least 1. */
  function colorCap(values, p) {
    var abs = values.filter(function (v) { return v !== 0; }).map(Math.abs).sort(function (a, b) { return a - b; });
    if (!abs.length) return 1;
    return Math.max(1, abs[Math.min(abs.length - 1, Math.floor(p * (abs.length - 1)))]);
  }

  /**
   * One spot series out of two sources. The tape's per-minute spot is
   * the underlying as streamed; gex_series' is a parity estimate written
   * every ~5 minutes at best. Recorded minutes win: a GEX reading survives
   * only where no recorded minute is within `windowMs` of it -- days
   * recorded before the tape carried spot, or a stretch where its feed
   * dropped. Mixing the two inside one stretch would draw the line hopping
   * between two slightly different measures of the same price.
   *
   * A recorded minute's point sits at the minute's last millisecond: its
   * spot is the last second recorded in it, so it describes the minute's
   * end, and a 1-minute bucket's lookup (spotForBucket at the bucket end)
   * lands on it.
   */
  function mergeSpotPoints(tape, gex, windowMs) {
    var tapePts = [];
    tape.forEach(function (spot, minuteMs) { tapePts.push({ tsMs: minuteMs + MINUTE - 1, spot: spot }); });
    tapePts.sort(function (a, b) { return a.tsMs - b.tsMs; });
    var j = 0;
    var kept = gex.filter(function (p) {
      while (j < tapePts.length && tapePts[j].tsMs < p.tsMs - windowMs) j++;
      return !(j < tapePts.length && tapePts[j].tsMs <= p.tsMs + windowMs);
    });
    return tapePts.concat(kept).sort(function (a, b) { return a.tsMs - b.tsMs; });
  }

  /** Spot for a bucket: the latest reading within SPOT_LOOKBACK_MS of its end. */
  function spotForBucket(points, t1) {
    var best = null;
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (p.tsMs <= t1 && p.tsMs > t1 - SPOT_LOOKBACK_MS) best = p.spot;
      if (p.tsMs > t1) break;
    }
    return best;
  }

  /**
   * y for a price against rows listed highest strike first, interpolating
   * between row centres. Outside the shown strikes it returns null rather
   * than clamping: a clamped point would claim spot sat on the edge strike.
   */
  function yOfPrice(price, rows, padT, rowH) {
    if (price == null || !rows.length) return null;
    if (price > rows[0] || price < rows[rows.length - 1]) return null;
    for (var i = 0; i < rows.length - 1; i++) {
      var a = rows[i], b = rows[i + 1];
      if (price <= a && price >= b) {
        var f = a === b ? 0 : (a - price) / (a - b);
        return padT + (i + f) * rowH + rowH / 2;
      }
    }
    return padT + rowH / 2;
  }

  // ---- fetching --------------------------------------------------------

  // The combos the recorder records, and those with stored tape it no longer
  // does, "SYMBOL:ROOT" -> true, from settings.toml [recorder] and the tape
  // via /api/m/flow/recorded. Nothing is decided until it arrives.
  var RECORDED = {};
  // "SYMBOL:ROOT" -> true when the Recorder records every expiration of it,
  // so the "All expirations" view has more than the front one to combine.
  var ALL_RECORDED = {};
  var recordedLoaded = false;
  var recordedLabel = "";    // "SPX (SPXW), SPY, ..." for the notes

  function supported(c) {
    return !!c && RECORDED[c.symbol + ":" + c.root] === true &&
      (/^\d{4}-\d{2}-\d{2}$/.test(c.expiration) || c.expiration === "ALL");
  }

  function isToday(c) {
    return c && c.day === todayFor(c);
  }

  // Regular hours, 09:30-16:00 ET: whether the market is open now (cashOpenNow).
  // Which minutes are drawn is the app's Extended hours switch (js/hours.js).
  var etMinuteFmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  /** Minute starts 09:30 through 15:59 — the minute that begins at 16:00 is
   *  after the bell. */
  function inCashSession(ms) {
    var parts = etMinuteFmt.formatToParts(new Date(ms));
    var h = 0, m = 0;
    parts.forEach(function (p) {
      if (p.type === "hour") h = parseInt(p.value, 10) % 24;
      if (p.type === "minute") m = parseInt(p.value, 10);
    });
    var mins = h * 60 + m;
    return mins >= 9 * 60 + 30 && mins < 16 * 60;
  }


  function marketish(c) {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date());
    var get = function (t) { return (parts.find(function (p) { return p.type === t; }) || {}).value; };
    var wd = get("weekday");
    if (isFutureSym(c || combo)) {
      // Sunday 18:00 to Friday 17:00 ET, less 17:00-18:00 each day.
      var mins = etMinutes(Date.now());
      if (wd === "Sat" || (wd === "Sun" && mins < 18 * 60) || (wd === "Fri" && mins >= 17 * 60)) return false;
      return mins < 17 * 60 || mins >= 18 * 60;
    }
    // Weekdays, and Sunday evening from 20:00 ET: Monday's overnight hours.
    return (wd !== "Sat" && wd !== "Sun") || (wd === "Sun" && etMinutes(Date.now()) >= 20 * 60);
  }

  function sourceParam() {
    return source ? "&source=" + encodeURIComponent(source) : "";
  }

  function query(c, extra) {
    return "symbol=" + encodeURIComponent(c.symbol) + "&root=" + encodeURIComponent(c.root) +
      "&expiration=" + encodeURIComponent(c.expiration) + "&day=" + encodeURIComponent(c.day) +
      sourceParam() + (extra || "");
  }

  function load(full) {
    if (!supported(combo)) { render(); return; }
    var seq = ++fetchSeq;
    var c = combo;
    var since = 0;
    if (!full && minutes.size) {
      since = Math.max.apply(null, Array.from(minutes.keys())) - REFETCH_MINUTES * MINUTE;
    }
    Promise.all([
      fetch("/api/m/flow/minutes?" + query(c, since ? "&since=" + since : ""), { cache: "no-store" }).then(function (r) { return r.json(); }),
      fetch("/api/m/gex/gex-history?" + query(c, isToday(c) ? "" : "&session=" + encodeURIComponent(c.day)), { cache: "no-store" }).then(function (r) { return r.json(); }).catch(function () { return null; }),
    ]).then(function (res) {
      if (seq !== fetchSeq) return; // a newer combo's fetch owns the chart now
      var flow = res[0], hist = res[1];
      if (flow && Array.isArray(flow.columns)) columns = flow.columns;
      if (flow) { sources = flow.sources || []; drawnSource = flow.source || ""; fillSourceSelect(); }
      if (full) {
        minutes = new Map(); pkgMinutes = new Map(); partialMinutes = new Set(); tapeSpot = new Map();
        premMinutes = new Map(); pkgPremMinutes = new Map();
        outsideHours = 0;
      }
      ((flow && flow.minutes) || []).forEach(function (m) {
        // Regular hours only unless the Extended hours switch is on (js/hours.js).
        if (!OpenDashboard.hours.shows(m.minuteMs)) { outsideHours++; return; }
        minutes.set(m.minuteMs, m.strikes);
        // Same last-version-wins rule as spot: a re-read minute without
        // pkgStrikes has lost its separation.
        if (Array.isArray(m.pkgStrikes)) pkgMinutes.set(m.minuteMs, m.pkgStrikes);
        else pkgMinutes.delete(m.minuteMs);
        if (Array.isArray(m.premStrikes)) premMinutes.set(m.minuteMs, m.premStrikes);
        else premMinutes.delete(m.minuteMs);
        if (Array.isArray(m.pkgPremStrikes)) pkgPremMinutes.set(m.minuteMs, m.pkgPremStrikes);
        else pkgPremMinutes.delete(m.minuteMs);
        if (m.partial === true) partialMinutes.add(m.minuteMs);
        else partialMinutes.delete(m.minuteMs);
        // A re-read minute replaces its spot too, including dropping one.
        if (typeof m.spot === "number") tapeSpot.set(m.minuteMs, m.spot);
        else tapeSpot.delete(m.minuteMs);
      });
      var gexPoints = ((hist && hist.points) || [])
        .filter(function (p) { return typeof p.tsMs === "number" && typeof p.spot === "number"; })
        .sort(function (a, b) { return a.tsMs - b.tsMs; });
      spotPoints = mergeSpotPoints(tapeSpot, gexPoints, SPOT_LOOKBACK_MS);
      render();
      // flags.js wants the same series for "spot then"; handing it over saves
      // every viewer a second /api/m/gex/gex-history request a minute.
      document.dispatchEvent(new CustomEvent("gex:spot-points", {
        detail: { symbol: c.symbol, root: c.root, expiration: c.expiration, day: c.day, points: spotPoints },
      }));
    }).catch(function () {
      if (seq === fetchSeq && hint) hint.textContent = "couldn't load flow — retrying";
    });
  }

  function schedule() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    if (!supported(combo) || !isToday(combo)) return;
    pollTimer = setInterval(function () {
      if (document.visibilityState === "visible" && marketish()) load(false);
    }, POLL_MS);
  }

  // ---- which session is drawn -----------------------------------------
  //
  // A session is one trading day of tape, on that day's front expiration:
  // the 0DTE, or for a stock with none that day (AAPL on a Tuesday) the
  // nearest listed one, which the recorder records in its place. A day also
  // lists the later expirations recorded on it (the Recorder's "All
  // expirations"), and the picker offers each on its own under its day.
  //
  // The selection bar's expiration list comes from upstream and only offers
  // expirations still to come, so a finished session (Friday's, all weekend)
  // can't be selected there. The session picker brings any recorded day back
  // (30 days' retention). With nothing picked the chart follows the
  // selection: today's expiration live; a later one live when it has tape
  // today (AAPL's Friday on a Tuesday, or any recorded with "All
  // expirations"). A later one with no tape today (a weekend, a holiday,
  // before the first minute) shows the latest day it does have tape, else
  // the latest recorded session, rather than an empty card, and says so in
  // the hint.
  //
  // flags.js draws whatever this file draws: every change of session is
  // announced as `gex:flow-combo`, which it follows in preference to the
  // selection.

  function sameCombo(a, b) {
    return !!a && !!b && a.symbol === b.symbol && a.root === b.root && a.expiration === b.expiration &&
      a.day === b.day;
  }
  function isDate(x) { return /^\d{4}-\d{2}-\d{2}$/.test(x || ""); }
  function isFutureDate(x) { return isDate(x) && x > todayFor(selected); }
  function sessionOn(day) {
    return sessions.find(function (s) { return s.day === day; }) || null;
  }
  /** `exp` has tape on `day`. */
  function hasTape(day, exp) {
    var s = sessionOn(day);
    return !!s && s.expirations.some(function (e) { return e.expiration === exp; });
  }
  /** The newest day with tape on `exp`, or "". */
  function latestDayOf(exp) {
    var s = sessions.find(function (x) { return hasTape(x.day, exp); });
    return s ? s.day : "";
  }
  /** The picker's value for a day, and a later expiration on it: "day|exp". */
  function pickValue(day, exp) {
    return exp ? day + "|" + exp : day;
  }
  /** " · exp Fri 10/16" for tape on an expiration other than its day's own. */
  function expirationNote(c) {
    if (c.expiration === "ALL") return " \u00b7 all expirations";
    return c.expiration !== c.day ? " \u00b7 exp " + sessionLabel(c.expiration) : "";
  }

  /** The "All expirations" box is ticked, for a symbol recorded that way. */
  function allOn() {
    return !!allCheck && allCheck.checked && !!selected &&
      ALL_RECORDED[selected.symbol + ":" + selected.root] === true;
  }

  function on(s, expiration, day) {
    return { symbol: s.symbol, root: s.root, expiration: expiration, day: day };
  }

  function effectiveCombo() {
    autoFallback = false;
    if (!selected) return null;
    if (allOn()) {
      // Every expiration on one day: the picked one, else today's, else
      // the latest recorded while today has no tape yet.
      var today0 = todayFor(selected);
      if (picked) return on(selected, "ALL", picked);
      if (sessionOn(today0) || !sessions.length) return on(selected, "ALL", today0);
      autoFallback = true;
      return on(selected, "ALL", sessions[0].day);
    }
    if (picked) {
      if (pickedExp) return on(selected, pickedExp, picked);
      var s = sessionOn(picked);
      return on(selected, s ? s.expiration : picked, picked);
    }
    if (!isFutureDate(selected.expiration)) return on(selected, selected.expiration, selected.expiration);
    var today = todayFor(selected);
    if (hasTape(today, selected.expiration)) return on(selected, selected.expiration, today);
    var own = latestDayOf(selected.expiration);
    if (own) {
      autoFallback = true;
      return on(selected, selected.expiration, own);
    }
    if (sessions.length && RECORDED[selected.symbol + ":" + selected.root]) {
      autoFallback = true;
      return on(selected, sessions[0].expiration, sessions[0].day);
    }
    return on(selected, selected.expiration, today);
  }

  function announce(c, pending) {
    document.dispatchEvent(new CustomEvent("gex:flow-combo", {
      // `source` is the pick ("" = the server's choice), so flags.js asks
      // the server the same question and gets the same source.
      detail: { symbol: c.symbol, root: c.root, expiration: c.expiration, day: c.day, pending: !!pending,
                source: source, recorded: RECORDED[c.symbol + ":" + c.root] === true },
    }));
  }

  function applyCombo() {
    var next = effectiveCombo();
    fillSessionSelect();
    if (!next || sameCombo(next, combo)) { render(); return; }
    combo = next;
    minutes = new Map();
    pkgMinutes = new Map();
    premMinutes = new Map();
    pkgPremMinutes = new Map();
    tapeSpot = new Map();
    spotPoints = [];
    announce(combo, false);
    load(true);
    schedule();
  }

  function fillSessionSelect() {
    if (!sessionSelect) return;
    var show = !!selected && RECORDED[selected.symbol + ":" + selected.root] === true;
    if (sessionField) sessionField.style.display = show ? "" : "none";
    if (allField) {
      allField.style.display = !!selected && ALL_RECORDED[selected.symbol + ":" + selected.root] ? "" : "none";
    }
    sessionSelect.innerHTML = "";
    var follow = document.createElement("option");
    follow.value = "";
    follow.textContent = autoFallback ? "Latest recorded" : "Selected expiration";
    sessionSelect.appendChild(follow);
    var today = todayFor(selected);
    sessions.forEach(function (s) {
      var o = document.createElement("option");
      o.value = s.day;
      o.textContent = sessionLabel(s.day) + expirationNote(s) + (s.day === today ? " \u00b7 today" : "");
      sessionSelect.appendChild(o);
      // The day's later expirations, each on its own, indented under it.
      s.expirations.forEach(function (e) {
        if (e.expiration === s.expiration) return;
        var x = document.createElement("option");
        x.value = pickValue(s.day, e.expiration);
        x.textContent = " " + sessionLabel(s.day) + " · exp " + sessionLabel(e.expiration);
        sessionSelect.appendChild(x);
      });
    });
    // A picked session that aged out of the list stays selectable.
    if (picked && !(pickedExp ? hasTape(picked, pickedExp) : sessionOn(picked))) {
      var extra = document.createElement("option");
      extra.value = pickValue(picked, pickedExp);
      extra.textContent = sessionLabel(picked) + (pickedExp ? " · exp " + sessionLabel(pickedExp) : "") + "· no tape";
      sessionSelect.appendChild(extra);
    }
    sessionSelect.value = pickValue(picked, pickedExp);
  }

  function loadSessions(key, c) {
    sessionsLoaded = false;
    fetch("/api/m/flow/sessions?symbol=" + encodeURIComponent(c.symbol) + "&root=" + encodeURIComponent(c.root) + sourceParam(), { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .catch(function () { return null; })
      .then(function (res) {
        if (key !== sessionsKey) return; // the symbol changed while this was in flight
        sessions = ((res && res.sessions) || []).filter(function (s) { return isDate(s.day) && isDate(s.expiration); });
        sessions.forEach(function (s) {
          s.expirations = (Array.isArray(s.expirations) ? s.expirations : [s])
            .filter(function (e) { return e && isDate(e.expiration); });
        });
        sessionsLoaded = true;
        applyCombo();
      });
  }

  function fillSourceSelect() {
    if (!sourceSelect) return;
    var list = sources.slice();
    if (drawnSource && list.indexOf(drawnSource) < 0) list.push(drawnSource);
    if (sourceField) sourceField.style.display = list.length > 1 ? "" : "none";
    sourceSelect.innerHTML = "";
    list.forEach(function (s) {
      var o = document.createElement("option");
      o.value = s;
      o.textContent = s;
      sourceSelect.appendChild(o);
    });
    sourceSelect.value = drawnSource;
  }

  function onSelection(d) {
    if (!d) return;
    // The selection bar's Refresh: read everything again, the recorded list
    // and the sessions too, for this (perhaps moved-on) selection.
    if (d.refresh) {
      selected = { symbol: d.symbol, root: d.root, expiration: d.expiration };
      loadRecorded();
      return;
    }
    if (sameCombo(selected, d)) return;
    selected = { symbol: d.symbol, root: d.root, expiration: d.expiration };
    if (!recordedLoaded) return; // picked up when the list arrives
    if (d.symbol + ":" + d.root !== sessionsKey) source = ""; // a new symbol: the server's choice again
    // A new pick in the selection bar is a request to see that expiration,
    // so it releases the session picker.
    picked = "";
    pickedExp = "";
    follow();
  }

  /** Re-read the session list if the symbol (or source) changed, then draw
   *  what should be drawn. */
  function follow() {
    var key = selected.symbol + ":" + selected.root;
    if (key !== sessionsKey) {
      sessionsKey = key;
      sessions = [];
      sessionsLoaded = false;
      // Until this symbol's tape answers, it has no sources to offer.
      sources = [];
      drawnSource = source;
      fillSourceSelect();
      if (RECORDED[key]) loadSessions(key, selected);
    }
    // Whether to fall back can't be known until the list arrives; wait for
    // it rather than fetch an empty future session first. flags.js is told
    // to wait too, so it doesn't flash "nothing recorded" meanwhile.
    if (RECORDED[key] && !sessionsLoaded && isFutureDate(selected.expiration)) {
      combo = null;
      minutes = new Map();
      pkgMinutes = new Map();
      premMinutes = new Map();
      pkgPremMinutes = new Map();
      tapeSpot = new Map();
      announce(selected, true);
      showEmpty("Loading flow\u2026");
      if (hint) hint.textContent = "";
      return;
    }
    applyCombo();
  }
  document.addEventListener("od:selection", function (ev) { onSelection(ev && ev.detail); });
  // Extended hours switched: read the day again with the other filter.
  document.addEventListener("od:hours", function () { if (combo) load(true); });

  if (sourceSelect) sourceSelect.addEventListener("change", function () {
    source = sourceSelect.value;
    // Another source's sessions and minutes: forget this one's, keep the
    // picked session.
    sessionsKey = "";
    combo = null;
    if (selected) follow();
  });

  if (allCheck) {
    // Per-viewer preference; storage can throw in a private window.
    try { allCheck.checked = localStorage.getItem("aggFlowAll") === "1"; } catch (e) { /* off */ }
    allCheck.addEventListener("change", function () {
      try { localStorage.setItem("aggFlowAll", allCheck.checked ? "1" : "0"); } catch (e) { /* kept for now */ }
      applyCombo();
    });
  }

  // A cell clicked in the tape-by-expiration map (byexp.js): that
  // expiration on that day, on its own, as if picked in the session picker.
  document.addEventListener("flow:show-expiration", function (ev) {
    var d = ev && ev.detail;
    if (!d || !isDate(d.day) || !isDate(d.expiration) || !selected) return;
    if (allCheck) allCheck.checked = false;   // for now; the saved preference is kept
    var s = sessionOn(d.day);
    picked = d.day;
    pickedExp = s && s.expiration === d.expiration ? "" : d.expiration;
    applyCombo();
    document.dispatchEvent(new CustomEvent("gex:session-pick", { detail: { session: picked, from: "flow" } }));
  });

  if (sessionSelect) sessionSelect.addEventListener("change", function () {
    var v = sessionSelect.value.split("|");
    picked = v[0];
    pickedExp = v[1] || "";
    applyCombo();
    // The other pickers know days, not expirations: they get the day.
    document.dispatchEvent(new CustomEvent("gex:session-pick", { detail: { session: picked, from: "flow" } }));
  });
  // During market hours the live session is the default, including in a tab
  // left open: at the open a picked day is released and the day list re-read,
  // matching the GEX tab. Between checks this also retires a weekend
  // fallback once the selected expiration stops being a future date —
  // that is otherwise only re-evaluated on a combo change, which a tab left
  // open over the weekend never gets. Fetches only when the session changes.
  function cashOpenNow() {
    if (isFutureSym(selected)) return marketish(selected);   // the futures session
    var wd = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short" }).format(new Date());
    return wd !== "Sat" && wd !== "Sun" && inCashSession(Date.now());
  }
  var marketWasOpen = cashOpenNow();
  setInterval(function () {
    var open = cashOpenNow();
    var opened = open && !marketWasOpen;
    marketWasOpen = open;
    if (!selected) return;
    if (opened) {
      picked = "";
      pickedExp = "";
      if (RECORDED[sessionsKey]) { loadSessions(sessionsKey, selected); return; }
    }
    // Showing an older day because a later expiration has no tape today yet:
    // look again, and go live once its first minute is in.
    if (autoFallback && open && RECORDED[sessionsKey]) { loadSessions(sessionsKey, selected); return; }
    if (!sameCombo(effectiveCombo(), combo)) applyCombo();
  }, 60000);

  // The GEX tab's session-trend picker (gex/web/trend.js) is the same
  // control: a day picked there is picked here. If no tape exists for it the
  // card says so, rather than showing a different day.
  document.addEventListener("gex:session-pick", function (ev) {
    var d = ev && ev.detail;
    if (!d || d.from === "flow" || typeof d.session !== "string") return;
    picked = d.session;
    pickedExp = "";
    applyCombo();
  });

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && supported(combo) && isToday(combo)) load(false);
  });

  // ---- rendering -------------------------------------------------------

  function showEmpty(msg) {
    svg.style.display = "none";
    if (legend) legend.style.display = "none";
    if (summary) summary.innerHTML = "";
    if (placeholder) { placeholder.style.display = ""; placeholder.textContent = msg; }
    layout = null;
  }

  /** `lastMin` is the newest recorded minute. "Last hour" is measured from
   *  it, not from the clock, so it means the same thing on a past day, and
   *  a feed that fell behind still shows its last hour of data. */
  function bucketSettings(lastMin) {
    var v = bucketSelect ? bucketSelect.value : "5";
    if (v === "1") return { ms: MINUTE, fromMs: (lastMin || 0) - 59 * MINUTE, lastHour: true };
    return { ms: Number(v) * MINUTE, fromMs: 0, lastHour: false };
  }

  function viewSettings() {
    var v = viewSelect ? viewSelect.value : "tilt";
    if (v === "puts") return { view: v, noun: "Net (puts bought − sold)" };
    if (v === "tilt") return { view: v, noun: "Calls net − puts net" };
    return { view: "calls", noun: "Net (calls bought − sold)" };
  }

  function spreadsMode() {
    var v = spreadsSelect ? spreadsSelect.value : "all";
    return v === "outright" || v === "spreads" ? v : "all";
  }

  /** Share of contracts that were spread legs, over the minutes that were
   *  separated; null if none were. */
  function spreadShare(minuteMap, pkgMap) {
    var all = 0, legs = 0;
    pkgMap.forEach(function (pkg, m) {
      (minuteMap.get(m) || []).forEach(function (r) { for (var i = 1; i < r.length; i++) all += r[i]; });
      pkg.forEach(function (r) { for (var i = 1; i < r.length; i++) legs += r[i]; });
    });
    return all ? legs / all : null;
  }

  function renderSummary(ix, shown, mode) {
    if (!summary) return;
    var t = { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 };
    shown.forEach(function (rows) {
      rows.forEach(function (row) {
        var s = sides(row, ix);
        for (var k in t) t[k] += s[k];
      });
    });
    var all = t.cb + t.cs + t.cu + t.pb + t.ps + t.pu;
    summary.innerHTML = "";
    // Swatches by direction: a call bought is bullish, a put bought bearish.
    function item(label, bought, sold, boughtIsBullish) {
      var span = el("span", "flow-summary-item");
      span.appendChild(el("span", "flow-summary-label", label));
      var b = el("span", "flow-summary-val " + (boughtIsBullish ? "flow-bull" : "flow-bear"), fmtCompactVal(bought) + " bought");
      var s = el("span", "flow-summary-val " + (boughtIsBullish ? "flow-bear" : "flow-bull"), fmtCompactVal(sold) + " sold");
      span.appendChild(b);
      span.appendChild(el("span", "flow-summary-sep", "·"));
      span.appendChild(s);
      summary.appendChild(span);
    }
    item("Calls", t.cb, t.cs, true);
    item("Puts", t.pb, t.ps, false);
    var u = el("span", "flow-summary-item");
    u.appendChild(el("span", "flow-summary-label", "Unclassified"));
    u.appendChild(el("span", "flow-summary-val", (all ? Math.round(100 * (t.cu + t.pu) / all) : 0) + "% at mid"));
    summary.appendChild(u);
    var share = premium() ? spreadShare(premMinutes, pkgPremMinutes) : spreadShare(minutes, pkgMinutes);
    if (share !== null) {
      var sp = el("span", "flow-summary-item");
      sp.appendChild(el("span", "flow-summary-label", "Spread legs"));
      sp.appendChild(el("span", "flow-summary-val", Math.round(100 * share) + (premium() ? "% of premium" : "% of contracts") + " \u00b7 " +
        (mode === "outright" ? "left out" : mode === "spreads" ? "shown alone" : "included")));
      summary.appendChild(sp);
    }
  }

  var outsideHours = 0;   // minutes read but left out by the Extended hours switch

  function render() {
    hideTooltip();
    if (!combo) return;
    if (!supported(combo)) {
      if (hint) hint.textContent = "";
      if (!recordedLabel) showEmpty("Nothing is recorded yet. Add symbols on the Recorder tab to see their aggressor flow.");
      else if (!RECORDED[combo.symbol + ":" + combo.root]) showEmpty("Aggressor flow is recorded for " + recordedLabel +
        " only. Add " + combo.symbol + " on the Recorder tab to record it.");
      else showEmpty("Aggressor flow is recorded a day at a time on a single expiration \u2014 pick a recorded session above.");
      return;
    }
    if (!columns || !minutes.size) {
      if (hint) hint.textContent = "";
      if (outsideHours) {
        showEmpty("Nothing recorded in regular hours (9:30 am to 4 pm ET)" + (isToday(combo) ? " yet" : "") +
          ". Turn on Extended hours at the top to see what was recorded outside them.");
        return;
      }
      showEmpty(isToday(combo)
        ? "No tape recorded yet for today. Recording starts at 09:20 ET; this fills in a minute behind the market."
        : "No tape was recorded for " + sessionLabel(combo.day) + expirationNote(combo) + ".");
      return;
    }

    var ix = columnIndex(columns);
    var keys = Array.from(minutes.keys());
    var lastMin = Math.max.apply(null, keys);
    var firstMin = Math.min.apply(null, keys);
    var bs = bucketSettings(lastMin);
    var vs = viewSettings();
    var mode = spreadsMode();
    var shownView = premium() ? viewMinutes(premMinutes, pkgPremMinutes, mode) : viewMinutes(minutes, pkgMinutes, mode);
    var shown = shownView.minutes;
    // Minutes the tape has but without premium (an older recorder's).
    var unpriced = 0;
    if (premium()) minutes.forEach(function (_, m) { if (!premMinutes.has(m)) unpriced++; });
    if (premium() && !premMinutes.size) {
      if (hint) hint.textContent = "";
      showEmpty("Premium wasn\u2019t recorded for " + (isToday(combo) ? "today\u2019s tape" : sessionLabel(combo.day)) +
        " \u2014 it is from 0.8.50 on. Pick Contracts under Measure to see it.");
      return;
    }
    if (!shown.size) {
      if (hint) hint.textContent = "";
      showEmpty("Spread legs weren't separated for " + (isToday(combo) ? "today's tape" : sessionLabel(combo.day)) +
        " \u2014 pick \u201cAll, incl. spread legs\u201d under Prints to see it.");
      return;
    }
    var buckets = compactGaps(buildBuckets(shown, ix, bs.ms, bs.fromMs), MAX_GAP_COLUMNS);
    var path = buckets.filter(function (b) { return b.recorded; })
      .map(function (b) { return spotForBucket(spotPoints, b.t1); })
      .filter(function (v) { return v != null; });
    var rows = path.length
      ? spotRows(buckets, MAX_ROWS, Math.min.apply(null, path), Math.max.apply(null, path))
      : pickRows(buckets, MAX_ROWS, ROW_VOLUME_SHARE);
    if (!buckets.length || !rows.length) {
      showEmpty(mode === "spreads" ? "No spread legs recorded in this span." : "No prints recorded yet.");
      return;
    }

    // Header hint: coverage, and a warning if the tape has fallen behind.
    var behind = isToday(combo) && marketish() && Date.now() - (lastMin + MINUTE) > 5 * MINUTE;
    if (hint) {
      hint.textContent = (isToday(combo) ? "" : sessionLabel(combo.day) + " · ") +
        (combo.expiration === "ALL" ? "all expirations · "
          : combo.expiration !== combo.day ? "exp " + sessionLabel(combo.expiration) + " · " : "") +
        minutes.size + " min recorded · " + etClock(firstMin) + "–" + etClock(lastMin + MINUTE) + " ET" +
        (behind ? " · tape behind, last minute " + etClock(lastMin) + " ET"
          : isToday(combo) ? " · updates each minute"
          : autoFallback && (combo.expiration === "ALL" || combo.expiration === selected.expiration)
            ? " · last recorded session"
          : autoFallback ? " · last recorded session; " + sessionLabel(selected.expiration) + " hasn't traded yet"
          : "") +
        (shownView.missing ? " · spread legs not separated for " + shownView.missing + " min, shown as gaps" : "") +
        (unpriced ? " · premium not recorded for " + unpriced + " min, shown as gaps" : "") +
        (partialCount(shown) ? " · " + partialCount(shown) + " min partly recorded, marked" : "");
      hint.classList.toggle("flow-behind", behind);
    }

    if (placeholder) placeholder.style.display = "none";
    svg.style.display = "";
    if (legend) legend.style.display = "";
    renderSummary(ix, shown, mode);

    var values = [];
    buckets.forEach(function (b) {
      if (!b.recorded) return;
      rows.forEach(function (k) {
        var s = b.strikes.get(k);
        if (s) values.push(viewValue(s, vs.view));
      });
    });
    var cap = colorCap(values, COLOR_PERCENTILE);
    // Magnitude only: the sign of the number depends on the view (a put buy
    // is positive but bearish), so the ends are named by direction instead.
    if (legendMin) legendMin.textContent = fmtCompactVal(cap) + "+ bearish";
    if (legendMax) legendMax.textContent = fmtCompactVal(cap) + "+ bullish";

    // Same phone-legibility trick as the other charts: size type in user
    // units that survive the viewBox being scaled down.
    var W = 960;
    var scale = (svg.getBoundingClientRect().width || card.getBoundingClientRect().width || W) / W;
    var tickFs = Math.max(10, Math.min(30, Math.round(11 / Math.max(scale, 0.01))));
    svg.style.setProperty("--tick-fs", tickFs + "px");
    var rowUnit = Math.max(14, Math.round(tickFs * 1.5));
    var padL = Math.max(56, Math.round(tickFs * 4)), padR = 12, padT = Math.round(tickFs * 2.2), padB = 8;
    var H = Math.max(220, rows.length * rowUnit + padT + padB);
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var plotW = W - padL - padR;
    var colW = plotW / buckets.length;
    var rowH = (H - padT - padB) / rows.length;

    svg.innerHTML = "";
    var frag = document.createDocumentFragment();

    // Recorded columns get a neutral background, so a strike that didn't
    // trade reads as "balanced" while an unrecorded column stays empty.
    buckets.forEach(function (b, ci) {
      var x = padL + ci * colW;
      if (b.recorded) {
        frag.appendChild(svgEl("rect", {
          class: "agg-col-bg", x: x, y: padT, width: Math.max(0, colW - COL_GAP), height: rows.length * rowH - ROW_GAP,
        }));
      } else {
        frag.appendChild(svgEl("rect", {
          class: "agg-col-gap", x: x, y: padT, width: Math.max(0, colW - COL_GAP), height: rows.length * rowH - ROW_GAP,
        }));
      }
      if (!b.recorded || b.afterCollapsed || b.recorded < bs.ms / MINUTE || b.partial) {
        // The same warning mark the volume-flow chart uses for a gap.
        frag.appendChild(svgEl("rect", {
          class: "flow-gap-mark", x: x, y: padT - 4, width: Math.max(0, colW - COL_GAP), height: 3, rx: 1.5, ry: 1.5,
        }));
      }
    });

    // Cells: only non-zero ones are drawn over the neutral background.
    buckets.forEach(function (b, ci) {
      if (!b.recorded) return;
      rows.forEach(function (k, ri) {
        var s = b.strikes.get(k);
        if (!s) return;
        var v = viewValue(s, vs.view);
        if (v === 0) return;
        var pct = Math.round(Math.min(1, Math.abs(v) / cap) * 100);
        frag.appendChild(svgEl("rect", {
          x: padL + ci * colW, y: padT + ri * rowH,
          width: Math.max(0, colW - COL_GAP), height: Math.max(0, rowH - ROW_GAP),
          fill: "color-mix(in oklab, " + (v * bullishSign(vs.view) > 0 ? "var(--bull)" : "var(--bear)") + " " + pct + "%, var(--diverge-mid))",
        }));
      });
    });

    // A dashed line where traded strikes are left out between two rows.
    skippedAfter(buckets, rows).forEach(function (ri) {
      var y = padT + (ri + 1) * rowH - ROW_GAP / 2;
      frag.appendChild(svgEl("line", { class: "agg-row-skip", x1: padL - 6, x2: W - padR, y1: y, y2: y }));
    });

    // Axes.
    var labelEvery = Math.max(1, Math.ceil(rows.length / Math.max(8, Math.floor((H - padT) / (tickFs * 1.6)))));
    rows.forEach(function (k, ri) {
      if (ri % labelEvery !== 0) return;
      var t = svgEl("text", { class: "tick-label", x: padL - 8, y: padT + ri * rowH + rowH / 2 + tickFs * 0.35, "text-anchor": "end" });
      t.textContent = String(k);
      frag.appendChild(t);
    });
    var maxLabels = Math.max(3, Math.floor(plotW / (tickFs * 4.5)));
    var colEvery = Math.max(1, Math.ceil(buckets.length / maxLabels));
    buckets.forEach(function (b, ci) {
      if (ci % colEvery !== 0) return;
      var t = svgEl("text", { class: "tick-label", x: padL + ci * colW, y: padT - 9, "text-anchor": "start" });
      t.textContent = etClock(b.t0);
      frag.appendChild(t);
    });

    // Spot path, broken wherever a bucket has no reading or wasn't recorded.
    var segs = [], cur = [];
    buckets.forEach(function (b, ci) {
      var y = b.recorded ? yOfPrice(spotForBucket(spotPoints, b.t1), rows, padT, rowH) : null;
      if (y === null) { if (cur.length) segs.push(cur); cur = []; return; }
      cur.push([padL + ci * colW + colW / 2, y]);
    });
    if (cur.length) segs.push(cur);
    var d = segs.map(function (s) {
      return s.map(function (p, i) { return (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); }).join(" ");
    }).join(" ");
    if (d) {
      frag.appendChild(svgEl("path", { class: "flow-spot-halo", d: d }));
      frag.appendChild(svgEl("path", { class: "flow-spot-line", d: d }));
      var lastSeg = segs[segs.length - 1];
      var tip = lastSeg[lastSeg.length - 1];
      frag.appendChild(svgEl("circle", { class: "flow-spot-tip", cx: tip[0], cy: tip[1], r: 3 }));
    }

    var hover = svgEl("rect", { class: "agg-hover", x: 0, y: 0, width: 0, height: 0, visibility: "hidden" });
    frag.appendChild(hover);
    svg.appendChild(frag);
    svg.setAttribute("aria-label", "Aggressor flow heatmap, " + vs.noun.toLowerCase() + ", " + rows.length + " strikes by " + buckets.length + " time buckets");

    layout = { buckets: buckets, rows: rows, padL: padL, padT: padT, colW: colW, rowH: rowH, W: W, H: H, view: vs.view, hover: hover, bucketMinutes: bs.ms / MINUTE };
  }

  // ---- hover (one handler for the whole grid) --------------------------

  function hideTooltip() {
    if (tooltip) tooltip.classList.remove("visible");
    if (layout && layout.hover) layout.hover.setAttribute("visibility", "hidden");
  }

  function cellAt(ev) {
    if (!layout) return null;
    var r = svg.getBoundingClientRect();
    var x = (ev.clientX - r.left) * (layout.W / r.width);
    var y = (ev.clientY - r.top) * (layout.H / r.height);
    var ci = Math.floor((x - layout.padL) / layout.colW);
    var ri = Math.floor((y - layout.padT) / layout.rowH);
    if (ci < 0 || ri < 0 || ci >= layout.buckets.length || ri >= layout.rows.length) return null;
    return { ci: ci, ri: ri };
  }

  function tipRow(label, value, cls) {
    var row = el("div", "row");
    row.appendChild(el("span", "key", label));
    row.appendChild(el("span", cls || "", value));
    return row;
  }

  function onMove(ev) {
    var c = cellAt(ev);
    if (!c || !tooltip) { hideTooltip(); return; }
    var b = layout.buckets[c.ci];
    var k = layout.rows[c.ri];
    layout.hover.setAttribute("x", layout.padL + c.ci * layout.colW);
    layout.hover.setAttribute("y", layout.padT + c.ri * layout.rowH);
    layout.hover.setAttribute("width", Math.max(0, layout.colW - COL_GAP));
    layout.hover.setAttribute("height", Math.max(0, layout.rowH - ROW_GAP));
    layout.hover.setAttribute("visibility", "visible");

    tooltip.innerHTML = "";
    var head = el("div", "row");
    head.appendChild(el("span", "strong", k + " · " + etClock(b.t0) + "–" + etClock(b.t1) + " ET"));
    tooltip.appendChild(head);
    if (!b.recorded) {
      tooltip.appendChild(tipRow("Not recorded", "no tape this minute"));
    } else {
      var s = b.strikes.get(k) || { cb: 0, cs: 0, cu: 0, pb: 0, ps: 0, pu: 0 };
      tooltip.appendChild(tipRow("Calls bought / sold", fmtVal(s.cb) + " / " + fmtVal(s.cs)));
      tooltip.appendChild(tipRow("Puts bought / sold", fmtVal(s.pb) + " / " + fmtVal(s.ps)));
      tooltip.appendChild(tipRow("At mid (unclassified)", fmtVal(s.cu + s.pu)));
      var net = viewValue(s, layout.view);
      var lean = net * bullishSign(layout.view);
      tooltip.appendChild(tipRow(viewSettings().noun + (premium() ? ", premium" : ""),
        fmtSignedVal(net) + (lean > 0 ? " · bullish" : lean < 0 ? " · bearish" : ""), "strong"));
      var spot = spotForBucket(spotPoints, b.t1);
      if (spot != null) tooltip.appendChild(tipRow("Spot then", spot.toFixed(2)));
      var total = layout.bucketMinutes;
      if (b.recorded < total) tooltip.appendChild(tipRow("Recorded", b.recorded + " of " + total + " min"));
      if (b.partial) tooltip.appendChild(tipRow("Partly recorded", b.partial === 1 && total === 1
        ? "connection dropped; counts are short" : b.partial + " min; counts are short"));
    }
    tooltip.classList.add("visible");

    // Flip-then-clamp inside the card, same rule as the GEX tab's
    // positionTooltipEl (gex/web/common.js): every read before any write.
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

  svg.addEventListener("pointermove", onMove);
  svg.addEventListener("pointerdown", onMove);
  svg.addEventListener("pointerleave", hideTooltip);

  // A row clicked in the large-orders card (flags.js): switch to the view
  // that order belongs to, widen out of "last hour" if it's older than that,
  // and outline its cell. "Calls net − puts net" is left alone — it already
  // shows both sides. If the strike isn't among the rows shown there is no
  // cell to outline, and nothing is faked.
  document.addEventListener("gex:flow-focus", function (ev) {
    var d = ev && ev.detail;
    if (!d || !minutes.size) return;
    if (viewSelect && viewSelect.value !== "tilt") viewSelect.value = d.right === "P" ? "puts" : "calls";
    // A spread leg isn't in the outright-only view; show everything instead.
    if (d.pkg && spreadsSelect && spreadsSelect.value === "outright") spreadsSelect.value = "all";
    if (bucketSelect && bucketSelect.value === "1") {
      var lastMin = Math.max.apply(null, Array.from(minutes.keys()));
      if (d.tsMs < lastMin - 59 * MINUTE) bucketSelect.value = "5";
    }
    render();
    if (!layout) return;
    var ci = -1;
    for (var i = 0; i < layout.buckets.length; i++) {
      if (d.tsMs >= layout.buckets[i].t0 && d.tsMs < layout.buckets[i].t1) { ci = i; break; }
    }
    var ri = layout.rows.indexOf(d.strike);
    if (ci < 0 || ri < 0) return;
    layout.hover.setAttribute("x", layout.padL + ci * layout.colW);
    layout.hover.setAttribute("y", layout.padT + ri * layout.rowH);
    layout.hover.setAttribute("width", Math.max(0, layout.colW - COL_GAP));
    layout.hover.setAttribute("height", Math.max(0, layout.rowH - ROW_GAP));
    layout.hover.setAttribute("visibility", "visible");
  });

  if (viewSelect) viewSelect.addEventListener("change", render);
  if (bucketSelect) bucketSelect.addEventListener("change", render);
  // Contracts or premium: a per-viewer preference too.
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
  // Per-viewer preference, like the large-orders floor; storage can throw.
  if (spreadsSelect) {
    try {
      var savedSpreads = localStorage.getItem(SPREADS_KEY);
      if (savedSpreads && spreadsSelect.querySelector('option[value="' + savedSpreads + '"]')) spreadsSelect.value = savedSpreads;
    } catch (e) { /* default stays */ }
    spreadsSelect.addEventListener("change", function () {
      try { localStorage.setItem(SPREADS_KEY, spreadsSelect.value); } catch (e) { /* not kept */ }
      render();
    });
  }

  // Debounced, trailing, for the same reason dashboard.js debounces its own
  // resize: a drag fires this continuously and each render rebuilds the grid.
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(render, 150);
  });

  // Read at start, and again when the Recorder tab saves a new list.
  function loadRecorded() {
    fetch("/api/m/flow/recorded", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .catch(function () { return null; })
      .then(applyRecorded);
  }

  function applyRecorded(res) {
    var list = (res && Array.isArray(res.combos)) ? res.combos : [];
    RECORDED = {};
    ALL_RECORDED = {};
    list.forEach(function (c) {
      RECORDED[c.symbol + ":" + c.root] = true;
      if (c.all === true) ALL_RECORDED[c.symbol + ":" + c.root] = true;
    });
    // The notes name what is recorded here; tape kept from before (or
    // copied in) is readable but not "recorded".
    recordedLabel = list.filter(function (c) { return c.recording !== false; }).map(function (c) {
      return c.symbol + (c.root !== c.symbol ? " (" + c.root + ")" : "");
    }).join(", ");
    if (recordedNote) recordedNote.textContent = recordedLabel || "no symbols";
    recordedLoaded = true;
    var sel = selected || (window.OpenDashboard && window.OpenDashboard.selection());
    // Redraw from scratch: the symbol on screen may have just become
    // recorded, or stopped being.
    selected = null;
    sessionsKey = "";
    combo = null;
    onSelection(sel);
  }

  document.addEventListener("recorder:symbols-changed", loadRecorded);
  loadRecorded();
})();
