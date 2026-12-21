// Order flow: the selected symbol's OWN prints, a future's contracts or a
// stock's shares, read two ways from the same recorded minutes
// (/api/m/flow/stock):
//
//   - price over delta per bar over cumulative delta, with the bias strip
//     and the signs of a turn marked where they were seen;
//   - the footprint: sold x bought at each price, bar by bar, on time bars
//     or range bars;
//   - large prints: the biggest orders, with what price did next.
//
// Range bars and large prints need every print, not minute totals, so they
// come from /api/m/flow/prints (server/prints.py), which reads the
// recorder's tape on this computer; without it they say so and the rest
// works as before.
//
// The arithmetic is orderflow-calc.js (tested under Node); this file only
// fetches and draws. Its own IIFE, sharing no globals. It follows
// `gex:flow-combo` (flow.js), the session the aggressor-flow chart is
// drawing, so every card on the tab shows the same day; `pending` means
// flow.js is still deciding. Loaded before flow.js (module.toml), so it
// hears the first one.
//
// Rules that are easy to undo:
//
//  - **Its source is its own.** The server picks among the connections
//    holding this symbol's own prints. That needn't be the one the option
//    tape above comes from (tastytrade carries SPY's options but not its
//    whole share tape), so the combo's source is not passed on.
//  - **A hole is drawn as a hole.** Bars exist only where minutes were
//    recorded; a dashed line marks time that wasn't, and cumulative delta's
//    line breaks there.
//  - **Cumulative delta starts at the first bar shown.** Changing Hours
//    changes where zero is; the bias and the signs follow from what is shown.
//  - **Until today trades, the last day that did.** A stock's tape day
//    starts at 19:00/20:00 ET (core/sessions.py tape_day), so all evening
//    "today" is tomorrow with nothing in regular hours (SPY on Mint at
//    22:10 ET 2026-11-16: 123 minutes recorded, none traded). On today's
//    day with nothing traded in the hours shown, the cards show the newest
//    earlier day with trades and say so; a minute's check goes back to
//    today at its first trade. A day picked in the past is never swapped.
//  - **Text is never the series colour.** Numbers stay in text tokens; the
//    cell behind them carries bought or sold.
(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;
  var etClock = OpenDashboard.util.etClock;
  var etDate = OpenDashboard.util.etDate;
  var sessionLabel = OpenDashboard.util.sessionLabel;
  var getJSON = OpenDashboard.util.getJSON;
  var calc = OpenDashboard.orderflow;

  var svg = document.getElementById("ofChart");
  var fpSvg = document.getElementById("fpChart");
  // Fresh JS against cached HTML: no cards, nothing to do.
  if (!svg || !fpSvg || !calc) return;
  var card = document.getElementById("ofCard");
  var placeholder = document.getElementById("ofPlaceholder");
  var summary = document.getElementById("ofSummary");
  var signsEl = document.getElementById("ofSigns");
  var tooltip = document.getElementById("ofTooltip");
  var hint = document.getElementById("ofHint");
  var title = document.getElementById("ofTitle");
  var bucketSelect = document.getElementById("ofBucket");
  // Regular hours or all recorded: the app's Extended hours switch (js/hours.js),
  // read where this tab once had its own Hours menu.
  var hoursSelect = { get value() { return OpenDashboard.hours.extended() ? "all" : "rth"; } };
  var shiftInput = document.getElementById("ofShift");
  var sourceField = document.getElementById("ofSourceField");
  var sourceSelect = document.getElementById("ofSource");
  var fpCard = document.getElementById("fpCard");
  var fpPlaceholder = document.getElementById("fpPlaceholder");
  var fpTooltip = document.getElementById("fpTooltip");
  var fpHint = document.getElementById("fpHint");
  var fpBucketSelect = document.getElementById("fpBucket");
  var fpDaysSelect = document.getElementById("fpDays");
  var fpEarlier = document.getElementById("fpEarlier");
  var fpLater = document.getElementById("fpLater");
  var fpLatest = document.getElementById("fpLatest");
  var fpWholeBtn = document.getElementById("fpWhole");
  var fpTimeGroup = document.getElementById("fpTimeGroup");
  var fpCustom = document.getElementById("fpCustom");
  var fpCustomSize = document.getElementById("fpCustomSize");
  var CUSTOM = "rcustom";   // the menu's "Custom range…", never left selected
  var rangeAuto = 0;        // the auto range for this symbol, in ticks
  var barsShown = "5";      // the menu's value the footprint is drawn with
  var lpCard = document.getElementById("lpCard");
  var lpList = document.getElementById("lpList");
  var lpStatus = document.getElementById("lpStatus");
  var lpCount = document.getElementById("lpCount");
  var lpMin = document.getElementById("lpMin");

  var MINUTE = 60000;
  var POLL_MS = 60000;
  // The recorder re-sends its last 3 minutes on every push; re-read a
  // little more than that so corrected minutes replace what's held here.
  var REFETCH_MINUTES = 5;
  var TOOLTIP_GAP = 14;
  var MAX_SIGNS_LISTED = 12;
  var FP_MAX_ROWS = 36;
  var FP_ROW_H = 17;
  // Whole day: up to this many rows, this tall when cells carry no numbers,
  // and a column no narrower than FP_MIN_COL_W (more bars than fit: the
  // newest that do, and the hint says how many are left out).
  var FP_WHOLE_ROWS = 60;
  var FP_COMPACT_ROW_H = 10;
  var FP_MIN_COL_W = 3;
  var FP_COL_MIN = 82;      // px a footprint column needs for "1.2K x 1.2K"
  var FP_MAX_COLS = 16;
  // Cell colour saturates at this percentile of |delta|, so one block
  // can't wash out the rest; the numbers are always exact.
  var COLOR_PERCENTILE = 0.98;
  var DELTA_PERCENTILE = 0.98;
  var PRINTS_POLL_MS = 20000;
  var MAX_LP_ROWS = 300;

  var target = null;         // { symbol, day } the tab is on (flow.js)
  var shown = "";            // the day drawn: target.day, or the last that traded (above)
  var liveTimer = null;
  var minutes = new Map();   // minuteMs -> { minuteMs, levels, last }
  var ix = null;             // column positions (calc.columnIndex)
  var prior = null;          // { date, volume }: the day the shift is sized on
  var drawnSource = "";
  var pickedSource = "";     // the member's pick among several ("" = the server's)
  var sources = [];
  var loaded = false;
  var failed = false;
  var pollTimer = null;
  var fetchSeq = 0;
  var fpEndMs = null;        // the footprint's last bar holds this moment; null = newest
  var fpWhole = stored("fpWhole") === "1";   // every bar of the day, fitted
  // Zoom, as the order book's: the wheel's bar count (kept), and a price
  // window from the wheel over the prices or a drag (not kept, as there).
  var fpCols = parseInt(stored("fpCols"), 10) || null;
  var fpPrice = null;        // { lo, hi } or null: every price traded in the bars
  var fpSrc = null;          // what showFootprint lays out: { bars, tick, bucket, ranged, multi }
  var FP_MIN_COLS = 2;
  var view = null;           // what the delta chart last drew, for hover
  var fpView = null;         // the same for the footprint
  // The days before the one shown, for a footprint over several sessions:
  // which read they answer (key), the days found, and their minutes.
  var earlier = { key: "", days: [], minutes: [], loading: false };
  var tick = null;           // the symbol's price step, from the minutes
  // From /api/m/flow/prints: its last answer's facts, and what it has sent,
  // kept across the incremental reads.
  var pr = null;             // { available, reason, autoMin, min, through, outcomeMs, ... }
  var orders = [];           // oldest first
  var rangeBars = [];        // the server's range bars, oldest first
  var rangeKey = "";         // "ticks|min" they and `orders` were read for
  var prSeq = 0;
  var prTimer = null;

  // ---- small things ----------------------------------------------------

  function isFuture(symbol) { return (symbol || "").charAt(0) === "/"; }
  function etMinutes(ms) {
    var p = etClock(ms).split(":");
    return (parseInt(p[0], 10) % 24) * 60 + parseInt(p[1], 10);
  }
  /** Today's tape day for a symbol, as flow.js's todayFor (core/sessions.py
   *  tape_day): a future's is tomorrow's from 18:00 ET, a stock's the UTC date. */
  function todayFor(symbol) {
    var now = Date.now();
    if (!isFuture(symbol)) return new Date(now).toISOString().slice(0, 10);
    return etDate(etMinutes(now) >= 18 * 60 ? now + 12 * 3600 * 1000 : now);
  }
  /** The tape day a moment belongs to, as todayFor. */
  function sessionDayOf(ms) {
    return isFuture(target && target.symbol) && etMinutes(ms) >= 18 * 60 ? etDate(ms + 12 * 3600 * 1000) : etDate(ms);
  }
  function isToday() { return !!target && target.day === todayFor(target.symbol); }
  /** Showing an earlier day because today hasn't traded yet. */
  function fellBack() { return !!target && shown !== target.day; }
  /** Whether any of these minutes traded in the hours shown. */
  function tradedInHours(list) {
    var rth = hoursSelect.value === "rth";
    return (list || []).some(function (m) { return m.prints > 0 && (!rth || regularHours(m.minuteMs)); });
  }
  /** Back to today's day (when it may have traded, or Hours changed). */
  function backToToday() {
    shown = target.day;
    minutes = new Map();
    prior = null;
    loaded = false;
    pr = null;
    orders = [];
    rangeBars = [];
    rangeKey = "";
    prSeq++;
    fpEndMs = null;
    load(true);
  }
  function regularHours(ms) {
    var m = etMinutes(ms);
    return m >= 9 * 60 + 30 && m < 16 * 60;
  }
  function fmtInt(n) { return Math.round(n).toLocaleString("en-US"); }
  function fmtSigned(n) { return (n > 0 ? "+" : n < 0 ? "−" : "") + fmtInt(Math.abs(n)); }
  /** 1,234 -> "1.2K": a cell's number, short enough to sit two to a cell. */
  function fmtShort(n) {
    var a = Math.abs(n);
    if (a >= 1e6) return (a / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M";
    if (a >= 1e4) return Math.round(a / 1e3) + "K";
    if (a >= 1e3) return (a / 1e3).toFixed(1) + "K";
    return String(Math.round(a));
  }
  function fmtShortSigned(n) { return (n > 0 ? "+" : n < 0 ? "−" : "") + fmtShort(n); }
  function unit() { return target && isFuture(target.symbol) ? "contracts" : "shares"; }
  function stored(key) {
    try { return localStorage.getItem(key) || ""; } catch (e) { return ""; }
  }
  function store(key, value) {
    try { if (value) localStorage.setItem(key, value); else localStorage.removeItem(key); } catch (e) { /* kept for now */ }
  }
  function tipRow(tip, label, value, cls) {
    var row = el("div", "row");
    row.appendChild(el("span", "key", label));
    row.appendChild(el("span", cls || "", value));
    tip.appendChild(row);
  }
  /** Flip-then-clamp inside the card, the rule flow.js's tooltip follows:
   *  every read before any write. */
  function placeTip(tip, box, ev) {
    var r = box.getBoundingClientRect();
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var px = ev.clientX - r.left, py = ev.clientY - r.top;
    var x = px + TOOLTIP_GAP;
    if (x + w > r.width) x = px - TOOLTIP_GAP - w;
    if (x < 0) x = Math.max(0, Math.min(px + TOOLTIP_GAP, r.width - w));
    var y = py + TOOLTIP_GAP;
    if (y + h > r.height) y = py - TOOLTIP_GAP - h;
    if (y < 0) y = Math.max(0, Math.min(py + TOOLTIP_GAP, r.height - h));
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }
  /** The width to draw at, in px, so text is the size it says: the chart's
   *  own, else its card's less the padding, else 960 while the tab is hidden
   *  (redrawn when it shows). */
  function widthOf(node, box) {
    var w = node.getBoundingClientRect().width;
    if (!(w > 0)) w = box.getBoundingClientRect().width - 32;
    return w > 0 ? Math.max(320, Math.round(w)) : 960;
  }
  function text(parent, x, y, str, cls, anchor) {
    var t = svgEl("text", { x: x, y: y, "class": cls || "tick-label" });
    if (anchor) t.setAttribute("text-anchor", anchor);
    t.textContent = str;
    parent.appendChild(t);
    return t;
  }

  // ---- loading ---------------------------------------------------------

  function load(full) {
    if (!target) return;
    var seq = ++fetchSeq;
    var t = target;
    var since = 0;
    if (!full && minutes.size) since = Math.max.apply(null, Array.from(minutes.keys())) - REFETCH_MINUTES * MINUTE;
    var day = shown || t.day;
    getJSON("/api/m/flow/stock?symbol=" + encodeURIComponent(t.symbol) + "&date=" + encodeURIComponent(day) +
            (pickedSource ? "&source=" + encodeURIComponent(pickedSource) : "") +
            (since ? "&since=" + since : "")).then(function (res) {
      if (seq !== fetchSeq) return;   // a newer symbol or day owns the cards now
      if (full && day === t.day && isToday() && !tradedInHours(res.minutes) && res.prior && res.prior.date) {
        shown = res.prior.date;       // today hasn't traded yet: the last day that did
        load(true);
        return;
      }
      if (full) { minutes = new Map(); prior = null; }
      ix = calc.columnIndex(res.columns);
      if (res.prior && res.prior.volume > 0) prior = res.prior;
      drawnSource = res.source || "";
      sources = res.sources || [];
      fillSources();
      (res.minutes || []).forEach(function (m) { minutes.set(m.minuteMs, m); });
      loaded = true;
      failed = false;
      // Re-read each time: early in a session too few prices have traded to
      // show the smallest step.
      if (minutes.size) tick = calc.tickOf(Array.from(minutes.values()), ix);
      fillRangeOptions();
      render();
      if (full || !pr) loadPrints(true);
    }).catch(function () {
      if (seq !== fetchSeq) return;
      failed = true;
      if (!loaded) render();
      else if (hint) hint.textContent = "couldn't load order flow — retrying";
    });
  }

  function schedule() {
    if (pollTimer) clearInterval(pollTimer);
    if (prTimer) clearInterval(prTimer);
    pollTimer = prTimer = null;
    if (!isToday()) return;
    pollTimer = setInterval(function () {
      if (!onScreen() || !isToday()) return;
      if (fellBack()) checkToday();
      else load(false);
    }, POLL_MS);
    prTimer = setInterval(function () {
      if (onScreen() && isToday() && !fellBack() && pr && pr.available) loadPrints(false);
    }, PRINTS_POLL_MS);
  }

  // Only while the Flow tab is showing. The desktop window counts as
  // "visible" whenever it isn't minimised, so a hidden tab polling every
  // 20 s rebuilt the whole SVG around the clock, and WebKitGTK's web
  // process grew ~1 GB a day on Mint with another tab open. What was
  // skipped is caught up when the tab comes back (catchUp, below): the
  // incremental reads start from the newest minute and print held.
  // Its tab and its sub-tab (Order flow) both on screen.
  function tabShown() { return !card.closest("[hidden]"); }
  function onScreen() { return tabShown() && document.visibilityState === "visible"; }
  function catchUp() {
    if (!target || !isToday()) return;
    if (fellBack()) { checkToday(); return; }
    load(false);
    if (pr && pr.available) loadPrints(false);
  }

  /** While showing an earlier day: has today traded in the hours shown yet? */
  function checkToday() {
    var t = target;
    getJSON("/api/m/flow/stock?symbol=" + encodeURIComponent(t.symbol) + "&date=" + encodeURIComponent(t.day) +
            (pickedSource ? "&source=" + encodeURIComponent(pickedSource) : ""))
      .then(function (res) {
        if (t === target && fellBack() && tradedInHours(res.minutes)) backToToday();
      }).catch(function () { /* the next minute's check */ });
  }

  /** Range size asked of the server, in ticks; 0 on time bars. */
  function rangeTicks() {
    var v = fpBucketSelect.value;
    return v.charAt(0) === "r" ? parseInt(v.slice(1), 10) || 0 : 0;
  }

  /**
   * Large orders, and range bars when the footprint is on them. A full read
   * starts over (a new day, size or range); otherwise only what may have
   * changed since the last: bars still going, orders still in their minute.
   */
  function loadPrints(full) {
    if (!target || tick === null) return;
    var t = target;
    var ticks = rangeTicks();
    var min = lpMin.value;
    var key = ticks + "|" + min;
    if (key !== rangeKey) full = true;
    var since = !full && pr && pr.through ? pr.through - (pr.outcomeMs || MINUTE) - 10000 : 0;
    var seq = ++prSeq;
    getJSON("/api/m/flow/prints?symbol=" + encodeURIComponent(t.symbol) + "&date=" + encodeURIComponent(shown || t.day) +
            (drawnSource ? "&source=" + encodeURIComponent(drawnSource) : "") +
            (min ? "&min=" + encodeURIComponent(min) : "") +
            (ticks ? "&range=" + (ticks * tick).toFixed(6) : "") + (since ? "&since=" + since : "")).then(function (res) {
      if (seq !== prSeq || t !== target) return;
      if (full) { orders = []; rangeBars = []; }
      rangeKey = key;
      pr = res;
      if (res.available) {
        // Everything the answer covers replaces what was held for that time.
        orders = orders.filter(function (o) { return o.tsMs + (res.outcomeMs || MINUTE) + 5000 < since; })
          .concat(res.orders || []);
        if (Array.isArray(res.bars)) {
          rangeBars = rangeBars.filter(function (b) { return b.t1 < since; }).concat(res.bars);
        }
      }
      fillMinOptions();
      render();
    }).catch(function (e) {
      if (seq !== prSeq) return;
      if (!pr) pr = { available: false, reason: "Couldn't read the prints: " + e.message };
      render();
    });
  }

  function show(next) {
    if (target && next.symbol === target.symbol && next.day === target.day) return;
    var newSymbol = !target || next.symbol !== target.symbol;
    target = next;
    shown = next.day;
    minutes = new Map();
    prior = null;
    loaded = false;
    failed = false;
    fpEndMs = null;
    pr = null;
    orders = [];
    rangeBars = [];
    rangeKey = "";
    prSeq++;
    if (newSymbol) {
      tick = null;
      if (shiftInput) shiftInput.value = stored("ofShift:" + next.symbol);
      pickedSource = stored("ofSource:" + next.symbol) || "";
      lpMin.textContent = "";
      lpMin.appendChild(new Option("Auto", ""));
      lpMin.value = "";
    }
    if (title) title.textContent = next.symbol + " order flow";
    render();
    load(true);
    schedule();
  }

  document.addEventListener("gex:flow-combo", function (ev) {
    var d = ev && ev.detail;
    if (!d || !d.symbol) return;
    if (d.pending) return;   // flow.js is still choosing the day
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d.day || "")) return;
    show({ symbol: d.symbol, day: d.day });
  });
  // The selection bar's Refresh: read the day again.
  document.addEventListener("od:selection", function (ev) {
    var d = ev && ev.detail;
    if (d && d.refresh && target && d.symbol === target.symbol) load(true);
  });
  document.addEventListener("visibilitychange", function () {
    if (onScreen()) catchUp();
  });

  // ---- the choices that depend on the symbol ---------------------------

  /** Range sizes for this symbol's tick, the auto one marked; the choice
   *  kept per symbol. */
  function fillRangeOptions() {
    if (tick === null || !ix) return;
    var group = document.getElementById("fpRangeGroup");
    var want = stored("fpBars:" + target.symbol) || fpBucketSelect.value;
    if (group && group.getAttribute("data-for") === target.symbol + "|" + tick) return;
    if (group) group.remove();
    if (fpCustom) fpCustom.hidden = true;
    var rc =calc.rangeChoices(Array.from(minutes.values()), ix, tick);
    group = document.createElement("optgroup");
    group.id = "fpRangeGroup";
    group.label = "Range";
    group.setAttribute("data-for", target.symbol + "|" + tick);
    var dec = calc.decimalsOf(tick);
    rangeAuto = rc.auto;
    rc.choices.forEach(function (n) {
      group.appendChild(new Option((n * tick).toFixed(dec) + " (" + n + " ticks)" + (n === rc.auto ? " \u00b7 auto" : ""),
                                   "r" + n));
    });
    group.appendChild(new Option("Custom range\u2026", CUSTOM));
    fpBucketSelect.appendChild(group);
    // A size typed in before, kept for this symbol.
    var m = /^r(\d+)$/.exec(want || "");
    if (m) addRangeOption(parseInt(m[1], 10));
    var ok = want !== CUSTOM && Array.prototype.some.call(fpBucketSelect.options, function (o) { return o.value === want; });
    fpBucketSelect.value = ok ? want : "5";
    barsShown = fpBucketSelect.value;
  }

  /** The menu's entry for a range of n ticks, added (in size order, before
   *  "Custom range\u2026") if it isn't there. */
  function addRangeOption(n) {
    var group = document.getElementById("fpRangeGroup");
    if (!group || !(n > 0)) return;
    var value = "r" + n;
    if (Array.prototype.some.call(group.children, function (o) { return o.value === value; })) return;
    var dec = calc.decimalsOf(tick);
    var opt = new Option((n * tick).toFixed(dec) + " (" + n + (n === 1 ? " tick" : " ticks") + ") \u00b7 custom", value);
    var before = Array.prototype.find.call(group.children, function (o) {
      return o.value === CUSTOM || parseInt(o.value.slice(1), 10) > n;
    });
    group.insertBefore(opt, before || null);
  }

  /** "Custom range\u2026": ask for a size, in price, beside the menu. */
  function openCustom() {
    fpBucketSelect.value = barsShown;   // until a size is set
    if (!fpCustom || tick === null) return;
    var now = rangeTicks() || rangeAuto || 0;
    fpCustomSize.step = String(tick);
    fpCustomSize.min = String(tick);
    fpCustomSize.value = now ? (now * tick).toFixed(calc.decimalsOf(tick)) : "";
    fpCustom.hidden = false;
    fpCustomSize.focus();
    fpCustomSize.select();
  }

  function setCustom() {
    var size = parseFloat(fpCustomSize.value);
    if (!(size > 0) || tick === null) { fpCustomSize.focus(); return; }
    // Whole ticks: a bar's range is counted in them.
    var n = Math.max(1, Math.min(100000, Math.round(size / tick)));
    addRangeOption(n);
    fpCustom.hidden = true;
    fpBucketSelect.value = "r" + n;
    barsChanged();
  }

  /** Order sizes around the auto one; the choice kept per symbol. */
  function fillMinOptions() {
    if (!pr || !pr.available) return;
    var auto = pr.autoMin;
    var key = "lpMin:" + target.symbol;
    var want = lpMin.value || stored(key);
    lpMin.textContent = "";
    lpMin.appendChild(new Option(auto ? "Auto (\u2265 " + fmtShort(auto) + ")" : "Auto", ""));
    calc.sizeChoices(auto).forEach(function (n) { lpMin.appendChild(new Option("\u2265 " + fmtShort(n), String(n))); });
    if (want && !Array.prototype.some.call(lpMin.options, function (o) { return o.value === want; })) {
      lpMin.appendChild(new Option("\u2265 " + fmtShort(+want), want));
    }
    lpMin.value = want || "";
  }

  // ---- shaping ---------------------------------------------------------

  function shownMinutes() {
    return inHours(Array.from(minutes.values()).sort(function (a, b) { return a.minuteMs - b.minuteMs; }));
  }
  function inHours(list) {
    if (hoursSelect && hoursSelect.value === "rth") list = list.filter(function (m) { return regularHours(m.minuteMs); });
    return list;
  }

  // ---- several sessions in the footprint -------------------------------

  /** Sessions the footprint draws: the Days menu's, on time bars only (a
   *  range bar is built print by print, one day's tape at a time). */
  function fpDaysWanted() {
    if (!fpDaysSelect || rangeTicks() > 0) return 1;
    return parseInt(fpDaysSelect.value, 10) || 1;
  }
  function earlierKey() {
    return target.symbol + "|" + (shown || target.day) + "|" + drawnSource + "|" + fpDaysWanted();
  }
  /** The earlier days' minutes, read once per symbol, day, source and count;
   *  they're over, so they never need reading again. */
  function loadEarlier() {
    var key = earlierKey();
    if (earlier.key === key) return;
    earlier = { key: key, days: [], minutes: [], loading: true };
    getJSON("/api/m/flow/stock-earlier?symbol=" + encodeURIComponent(target.symbol) +
            "&date=" + encodeURIComponent(shown || target.day) + "&days=" + (fpDaysWanted() - 1) +
            (drawnSource ? "&source=" + encodeURIComponent(drawnSource) : "")).then(function (res) {
      if (earlier.key !== key) return;
      earlier = { key: key, days: res.days || [], minutes: res.minutes || [], loading: false };
      if (loaded) redrawFootprint();
    }).catch(function () {
      if (earlier.key !== key) return;
      earlier.loading = false;
      earlier.failed = true;
      if (loaded) redrawFootprint();
    });
  }
  function redrawFootprint() {
    var list = shownMinutes();
    renderFootprint(list, calc.tickOf(list, ix));
  }

  function emptyText(list) {
    if (failed && !loaded) return "Couldn't load order flow — retrying.";
    if (!loaded) return "Loading order flow…";
    var day = sessionLabel(shown || target.day);
    if (!minutes.size && !sources.length) {
      return "No prints of " + target.symbol + " itself have been recorded. An index doesn't trade, so pick a " +
        "future (/ES) or a stock (SPY) the Recorder records. A future's prints come through tastytrade, a stock's through Tradier.";
    }
    if (!minutes.size) return "No prints of " + target.symbol + " were recorded on " + day + ".";
    if (!list.length) return "Nothing was recorded in regular hours on " + day + ". Turn on Extended hours at the top to see the rest.";
    return "Nothing traded in the time recorded on " + day + ".";
  }

  function showEmpty(msg) {
    renderRail(msg);
    svg.style.display = "none";
    fpSvg.style.display = "none";
    placeholder.style.display = "";
    placeholder.textContent = msg;
    fpPlaceholder.style.display = "";
    fpPlaceholder.textContent = msg;
    summary.textContent = "";
    signsEl.textContent = "";
    if (hint) hint.textContent = "";
    if (fpHint) fpHint.textContent = "";
    view = null;
    fpView = null;
    hideTip();
    hideFpTip();
  }

  // ---- the delta chart -------------------------------------------------

  var SIGN_TEXT = {
    absorb: { "-1": "Buying absorbed at the high", "1": "Selling absorbed at the low" },
    step: { "-1": "Sellers stepped in at the high", "1": "Buyers stepped in at the low" },
    dry: { "-1": "Buyers dried up at the high", "1": "Sellers dried up at the low" },
  };
  var SIGN_LETTER = { absorb: "A", step: "S", dry: "D" };
  function signText(s) { return SIGN_TEXT[s.kind][String(s.side)]; }

  function render() {
    if (!target) return;
    var list = loaded ? shownMinutes() : [];
    var bucket = parseInt(bucketSelect.value, 10) || 5;
    var bars = list.length ? calc.buildBars(list, ix, bucket) : [];
    if (!bars.some(function (b) { return b.lo !== null; })) { showEmpty(emptyText(list)); return; }
    var tick = calc.tickOf(list, ix);
    renderRail();
    var auto = calc.autoShift(prior ? prior.volume : 0, bars);
    var typed = parseFloat(shiftInput.value);
    var shift = typed > 0 ? typed : auto;
    shiftInput.placeholder = fmtInt(auto);
    var bias = calc.biasOf(bars, shift);
    var signs = calc.findSigns(bars);
    placeholder.style.display = "none";
    svg.style.display = "";
    drawDelta(bars, bias, signs, tick, bucket);
    drawSummary(bars, bias, shift, typed > 0);
    drawSigns(bars, signs, tick);
    if (hint) {
      hint.textContent = (drawnSource ? drawnSource + " · " : "") + sessionLabel(shown) +
        (fellBack() ? " · the last session that traded: nothing yet " +
                      (hoursSelect.value === "rth" ? "in regular hours " : "") + "on " + sessionLabel(target.day)
          : isToday() ? "" : " · past session");
    }
    renderFootprint(list, tick);
  }

  function drawDelta(bars, bias, signs, tick, bucket) {
    var W = widthOf(svg, card);
    var padL = 6, padR = 64;
    var yBias = 4, hBias = 7;
    var yPrice = 30, hPrice = 200;
    var yDelta = yPrice + hPrice + 30, hDelta = 64;
    var yCvd = yDelta + hDelta + 30, hCvd = 104;
    var H = yCvd + hCvd + 24;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.textContent = "";
    var plotW = W - padL - padR;

    // A slot per bar, and one more wherever time wasn't recorded.
    var slot = [], slots = 0;
    bars.forEach(function (b) { if (b.gapBefore) slots++; slot.push(slots++); });
    var bw = Math.min(16, plotW / slots);
    var xOf = function (i) { return padL + (slot[i] + 0.5) * bw; };
    var right = padL + slots * bw;

    var traded = bars.filter(function (b) { return b.lo !== null; });
    var pLo = Math.min.apply(null, traded.map(function (b) { return Math.min(b.loT, b.close); }));
    var pHi = Math.max.apply(null, traded.map(function (b) { return Math.max(b.hiT, b.close); }));
    var pPad = Math.max((pHi - pLo) * 0.08, tick * 2);
    pLo -= pPad; pHi += pPad;
    var yP = function (p) { return yPrice + hPrice * (1 - (p - pLo) / (pHi - pLo)); };
    // The delta scale stops at a high percentile, so one block (the closing
    // print) doesn't flatten every other bar; a bar past it is drawn to the
    // panel's edge, and the tooltip has its number.
    var sizes = bars.map(function (b) { return Math.abs(b.delta); }).sort(function (x, y) { return x - y; });
    var dMax = Math.min(sizes[sizes.length - 1], sizes[Math.floor((sizes.length - 1) * DELTA_PERCENTILE)] * 1.5) || 1;
    var yD = function (d) { return yDelta + hDelta / 2 - (Math.max(-1, Math.min(1, d / dMax))) * (hDelta / 2); };
    var cLo = Math.min.apply(null, bars.map(function (b) { return b.cvd; }).concat([0]));
    var cHi = Math.max.apply(null, bars.map(function (b) { return b.cvd; }).concat([0]));
    if (cHi === cLo) cHi = cLo + 1;
    var yC = function (c) { return yCvd + hCvd * (1 - (c - cLo) / (cHi - cLo)); };
    var dec = calc.decimalsOf(tick);

    // Panel names and scales, in text tokens, on the right.
    function panel(y, h, name) {
      text(svg, padL, y - 8, name, "of-panel-label");
      svg.appendChild(svgEl("line", { x1: padL, x2: right, y1: y + h, y2: y + h, "class": "gridline" }));
    }
    panel(yPrice, hPrice, "Price");
    panel(yDelta, hDelta, "Delta per bar (" + unit() + " bought − sold)");
    panel(yCvd, hCvd, "Cumulative delta");
    for (var g = 0; g <= 4; g++) {
      var p = pLo + (pHi - pLo) * g / 4;
      svg.appendChild(svgEl("line", { x1: padL, x2: right, y1: yP(p), y2: yP(p), "class": "gridline" }));
      text(svg, right + 6, yP(p) + 3, p.toFixed(dec));
    }
    svg.appendChild(svgEl("line", { x1: padL, x2: right, y1: yD(0), y2: yD(0), "class": "gridline" }));
    text(svg, right + 6, yD(dMax) + 8, "+" + fmtShort(dMax));
    text(svg, right + 6, yD(-dMax), "−" + fmtShort(dMax));
    svg.appendChild(svgEl("line", { x1: padL, x2: right, y1: yC(0), y2: yC(0), "class": "of-zero" }));
    text(svg, right + 6, yC(0) + 3, "0");
    if (cHi > 0) text(svg, right + 6, yC(cHi) + 8, fmtShortSigned(cHi));
    if (cLo < 0) text(svg, right + 6, yC(cLo), fmtShortSigned(cLo));

    // The footprint's bars, as a band behind everything.
    var band = svgEl("rect", { y: yPrice, height: yCvd + hCvd - yPrice, "class": "of-window", visibility: "hidden" });
    svg.appendChild(band);

    // Bias strip, one run per stretch of the same bias.
    var runStart = 0;
    for (var i = 1; i <= bars.length; i++) {
      if (i < bars.length && bias.bias[i] === bias.bias[runStart] && !bars[i].gapBefore) continue;
      var state = bias.bias[runStart];
      svg.appendChild(svgEl("rect", {
        x: padL + slot[runStart] * bw, y: yBias, width: (slot[i - 1] - slot[runStart] + 1) * bw, height: hBias,
        "class": state > 0 ? "of-bias of-bias-up" : state < 0 ? "of-bias of-bias-down" : "of-bias",
      }));
      runStart = i;
    }
    bias.flips.forEach(function (f) {
      var x = padL + slot[f.i] * bw;
      svg.appendChild(svgEl("line", { x1: x, x2: x, y1: yBias + hBias, y2: yCvd + hCvd, "class": "of-flip" }));
    });

    // Time not recorded.
    bars.forEach(function (b, i) {
      if (!b.gapBefore) return;
      var x = padL + (slot[i] - 0.5) * bw;
      svg.appendChild(svgEl("line", { x1: x, x2: x, y1: yBias, y2: yCvd + hCvd, "class": "of-gap" }));
    });

    // Price: each bar's range, and the closes joined.
    var range = "", closes = "", cvdPath = "", up = "", down = "";
    var barW = Math.max(1, Math.min(bw - 2, bw * 0.72));
    bars.forEach(function (b, i) {
      var x = xOf(i);
      var move = i === 0 || b.gapBefore ? "M" : "L";
      if (b.lo !== null) range += "M" + x.toFixed(1) + " " + yP(b.loT).toFixed(1) + "V" + yP(b.hiT).toFixed(1);
      if (b.close !== null) closes += move + x.toFixed(1) + " " + yP(b.close).toFixed(1);
      cvdPath += move + x.toFixed(1) + " " + yC(b.cvd).toFixed(1);
      if (b.delta) {
        var y0 = yD(0), y1 = yD(b.delta);
        var rect = "M" + (x - barW / 2).toFixed(1) + " " + Math.min(y0, y1).toFixed(1) + "h" + barW.toFixed(1) +
          "v" + Math.max(1, Math.abs(y1 - y0)).toFixed(1) + "h" + (-barW).toFixed(1) + "z";
        if (b.delta > 0) up += rect; else down += rect;
      }
    });
    svg.appendChild(svgEl("path", { d: range, "class": "of-range" }));
    svg.appendChild(svgEl("path", { d: closes, "class": "of-close" }));
    if (up) svg.appendChild(svgEl("path", { d: up, "class": "of-up" }));
    if (down) svg.appendChild(svgEl("path", { d: down, "class": "of-down" }));
    svg.appendChild(svgEl("path", { d: cvdPath, "class": "of-cvd" }));

    // Large prints, at their average price: green bought, red sold, sized
    // by how far past the minimum they were; ringed when trapped.
    var t0Index = new Map();
    bars.forEach(function (b, i) { t0Index.set(b.t0, i); });
    var size = bucket * MINUTE;
    var byBar = new Map();
    shownOrders().forEach(function (o) {
      if (o.side === 0 || o.off || o.auction) return;
      var i = t0Index.get(Math.floor(o.tsMs / size) * size);
      if (i === undefined) return;
      if (!byBar.has(i)) byBar.set(i, []);
      byBar.get(i).push(o);
      var r = Math.min(9, 2.5 + 2.5 * Math.sqrt(o.size / Math.max(1, pr.min || o.size)));
      svg.appendChild(svgEl("circle", {
        cx: xOf(i), cy: yP(o.vwap), r: r.toFixed(1),
        "class": "of-lp " + (o.side > 0 ? "of-lp-buy" : "of-lp-sell") + (o.outcome === "trapped" ? " of-lp-trapped" : ""),
      }));
    });

    // Signs: under the low when they lean up, over the high when down.
    signs.forEach(function (s) {
      var b = bars[s.i];
      var x = xOf(s.i);
      var y = s.side > 0 ? yP(b.loT) + 6 : yP(b.hiT) - 6;
      var d = s.side > 0
        ? "M" + x + " " + y + "l5 8h-10z"
        : "M" + x + " " + y + "l5 -8h-10z";
      svg.appendChild(svgEl("path", { d: d, "class": s.side > 0 ? "of-sign of-sign-up" : "of-sign of-sign-down" }));
      text(svg, x, s.side > 0 ? y + 19 : y - 11, SIGN_LETTER[s.kind], "of-sign-letter", "middle");
    });

    // Time along the bottom: a label about every 90px.
    var every = Math.max(1, Math.ceil(90 / bw));
    var lastX = -Infinity;
    bars.forEach(function (b, i) {
      if (slot[i] % every && !(b.gapBefore)) return;
      var x = xOf(i);
      if (x - lastX < 48 || x > right - 16) return;
      lastX = x;
      text(svg, x, H - 6, etClock(b.t0), "tick-label", "middle");
    });

    var cross = svgEl("line", { y1: yBias, y2: yCvd + hCvd, "class": "of-cross", visibility: "hidden" });
    svg.appendChild(cross);
    view = { W: W, H: H, padL: padL, bw: bw, slot: slot, bars: bars, bias: bias.bias, signs: signs, bucket: bucket,
             orders: byBar,
             cross: cross, band: band, dec: dec, yTop: yPrice, hBand: yCvd + hCvd - yPrice };
  }

  function drawSummary(bars, bias, shift, typed) {
    summary.textContent = "";
    var t = bars.reduce(function (a, b) {
      a.buy += b.buy; a.sell += b.sell; a.unk += b.unk;
      return a;
    }, { buy: 0, sell: 0, unk: 0 });
    var vol = t.buy + t.sell + t.unk;
    function item(label, value, cls) {
      var s = el("span", "flow-summary-item");
      s.appendChild(el("span", "flow-summary-label" + (cls ? " " + cls : ""), label));
      s.appendChild(el("span", "flow-summary-val", value));
      summary.appendChild(s);
    }
    item("Volume", fmtInt(vol));
    item("Bought", fmtInt(t.buy), "flow-bull");
    item("Sold", fmtInt(t.sell), "flow-bear");
    item("Delta", fmtSigned(t.buy - t.sell));
    if (vol) item("At mid or unquoted", Math.round(100 * t.unk / vol) + "%");
    var now = bias.bias.length ? bias.bias[bias.bias.length - 1] : 0;
    var flip = bias.flips.length ? bias.flips[bias.flips.length - 1] : null;
    item("Bias", (now > 0 ? "Buyers" : now < 0 ? "Sellers" : "None yet") +
      (flip ? " since " + etClock(bars[flip.i].t0) : ""), now > 0 ? "flow-bull" : now < 0 ? "flow-bear" : "");
    item("Shift", fmtInt(shift) + (typed ? "" : " (auto)"));
  }

  function drawSigns(bars, signs, tick) {
    signsEl.textContent = "";
    var dec = calc.decimalsOf(tick);
    if (!signs.length) {
      signsEl.appendChild(el("span", "of-signs-none", "No signs of a turn on these bars."));
      return;
    }
    signs.slice(-MAX_SIGNS_LISTED).reverse().forEach(function (s) {
      var b = bars[s.i];
      var btn = el("button", "of-sign-chip " + (s.side > 0 ? "of-chip-up" : "of-chip-down"));
      btn.type = "button";
      btn.appendChild(el("span", "of-chip-time", etClock(b.t0)));
      btn.appendChild(el("span", "", signText(s) + ", " + s.at.toFixed(dec)));
      btn.appendChild(el("span", "of-chip-delta", "delta " + fmtSigned(b.delta)));
      btn.title = "Open this bar in the footprint";
      btn.addEventListener("click", function () { focusFootprint(b.t0 + view.bucket * MINUTE - 1); });
      signsEl.appendChild(btn);
    });
  }

  function hideTip() {
    if (tooltip) tooltip.classList.remove("visible");
    if (view) view.cross.setAttribute("visibility", "hidden");
  }

  function barAt(ev) {
    if (!view) return -1;
    var r = svg.getBoundingClientRect();
    var x = (ev.clientX - r.left) * (view.W / r.width);
    var s = Math.floor((x - view.padL) / view.bw);
    // The slot's bar; a hole's slot belongs to the bar after it.
    for (var i = 0; i < view.slot.length; i++) {
      if (view.slot[i] === s || (view.bars[i].gapBefore && view.slot[i] - 1 === s)) return i;
    }
    return -1;
  }

  function onMove(ev) {
    var i = barAt(ev);
    if (i < 0) { hideTip(); return; }
    var b = view.bars[i];
    var x = view.padL + (view.slot[i] + 0.5) * view.bw;
    view.cross.setAttribute("x1", x);
    view.cross.setAttribute("x2", x);
    view.cross.setAttribute("visibility", "visible");
    tooltip.textContent = "";
    var head = el("div", "row");
    head.appendChild(el("span", "strong", etClock(b.t0) + "–" + etClock(b.t0 + view.bucket * MINUTE) + " ET"));
    tooltip.appendChild(head);
    if (b.lo === null) tipRow(tooltip, "Nothing traded", b.close !== null ? b.close.toFixed(view.dec) : "");
    else {
      tipRow(tooltip, "Price", b.close.toFixed(view.dec) + " (" + b.loT.toFixed(view.dec) + "–" + b.hiT.toFixed(view.dec) + ")");
      tipRow(tooltip, "Volume", fmtInt(b.vol));
      tipRow(tooltip, "Bought / sold", fmtInt(b.buy) + " / " + fmtInt(b.sell));
      if (b.unk) tipRow(tooltip, "At mid or unquoted", fmtInt(b.unk));
      tipRow(tooltip, "Delta", fmtSigned(b.delta), "strong");
    }
    tipRow(tooltip, "Cumulative delta", fmtSigned(b.cvd));
    var bias = view.bias[i];
    tipRow(tooltip, "Bias", bias > 0 ? "Buyers" : bias < 0 ? "Sellers" : "None yet");
    view.signs.forEach(function (s) { if (s.i === i) tipRow(tooltip, "Sign", signText(s), "strong"); });
    var big = view.orders.get(i);
    if (big) {
      var nb = big.filter(function (o) { return o.side > 0; }).length;
      var trapped = big.filter(function (o) { return o.outcome === "trapped"; }).length;
      tipRow(tooltip, "Large prints", nb + " bought, " + (big.length - nb) + " sold" +
        (trapped ? " (" + trapped + " trapped)" : ""));
    }
    if (b.short) tipRow(tooltip, "Recorded", b.n + " of " + view.bucket + " min");
    if (b.gapBefore) tipRow(tooltip, "Before it", "time not recorded");
    tooltip.classList.add("visible");
    placeTip(tooltip, card, ev);
  }
  svg.addEventListener("pointermove", onMove);
  svg.addEventListener("pointerleave", hideTip);
  svg.addEventListener("click", function (ev) {
    var i = barAt(ev);
    if (i >= 0) focusFootprint(view.bars[i].t0 + view.bucket * MINUTE - 1);
  });

  // ---- large prints ----------------------------------------------------

  /** The orders shown: at least the size picked, in the hours shown. */
  function shownOrders() {
    if (!pr || !pr.available) return [];
    var rth = hoursSelect.value === "rth";
    return orders.filter(function (o) { return !rth || regularHours(o.tsMs); });
  }

  var KIND_TEXT = { bought: "BOUGHT", sold: "SOLD", mid: "MID", auction: "AUCTION", late: "LATE REPORT",
                    "package": "PACKAGE", hedge: "HEDGE", avg: "AVG PRICE", priced: "PRICED OFF" };
  // What each label means, on hover: Help has the long version.
  var KIND_TITLE = {
    "package": "One part of a deal done together with a trade in something else, at the deal's price. The " +
      "other part may be options outside what's recorded here, another stock (merger arb, a pair), an ETF " +
      "against its holdings, a future or a swap: the report doesn't say. Not buying or selling in the stock.",
    hedge: "The stock side of an options trade done as one deal: the shares that offset it, about the " +
      "option's delta per contract. Not buying or selling in the stock: read the options trade below.",
    avg: "A broker's fills over time, booked to its client at their average price. The fills already " +
      "printed on their own; this is bookkeeping.",
    priced: "Priced off something else (a benchmark, a closing price, an earlier time), not the market " +
      "at that moment.",
    late: "Reported after the fact, or at a price from before. Not a trade at this moment and price.",
    auction: "The opening or closing auction: one price for everyone, no buyer or seller paying up.",
    block: "One trade of 10,000+ shares done whole, usually negotiated with a block desk, at a price " +
      "everyone agreed then. Its side is where it printed against the quote.",
  };
  var OUTCOME_TEXT = {
    moved: "moved", held: "held", trapped: "TRAPPED", pending: "watching\u2026", unknown: "not recorded after",
  };
  var OUTCOME_TITLE = {
    moved: "In the minute after, price went at least two ticks past this order, its way.",
    held: "In the minute after, price didn't go its way, but didn't leave it losing either.",
    trapped: "In the minute after, price didn't go its way and ended past its average price the other way: " +
      "that side is losing. Price often goes on against them.",
    pending: "Its minute isn't over yet.",
    unknown: "The recorder wasn't recording for all of the minute after.",
  };

  /** A package's options trade (server/prints.py find_leg), or that none
   *  was found beside it; absent while it's too soon to look. */
  function legText(o) {
    if (o.leg === undefined) return "looking for its options trade…";
    if (!o.leg) return "no options trade fits it";
    var l = o.leg;
    var at = l.side > 0 ? ", at the ask" : l.side < 0 ? ", at the bid" : "";
    return "with " + fmtInt(l.size) + " " + calc.contractName(l.contract, l.expiration, l.right, l.strike) +
      " @ " + l.price.toFixed(2) + at + " · " + Math.round(l.ratio * 100) + " shares per contract";
  }

  function renderRail(emptyMsg) {
    lpList.textContent = "";
    lpCount.textContent = "";
    if (emptyMsg) { lpStatus.textContent = emptyMsg; return; }
    if (!pr) { lpStatus.textContent = "Reading the tape\u2026"; return; }
    if (!pr.available) { lpStatus.textContent = pr.reason; return; }
    var list = shownOrders();
    var trapped = list.filter(function (o) { return o.outcome === "trapped"; }).length;
    lpCount.textContent = fmtInt(list.length) + (trapped ? " \u00b7 " + trapped + " trapped" : "");
    lpStatus.textContent = list.length ? "" : "No orders of " + fmtShort(pr.min) + "+ " + unit() + " in the hours shown.";
    var dec = calc.decimalsOf(pr.tick || tick || 0.01);
    list.slice(-MAX_LP_ROWS).reverse().forEach(function (o) {
      var kind = calc.orderKind(o);
      var row = el("button", "flag-row lp-row" + (kind === "bought" ? " flag-bull" : kind === "sold" ? " flag-bear" : ""));
      row.type = "button";
      var top = el("div", "flag-top");
      top.appendChild(el("span", "flag-time", etSeconds(o.tsMs)));
      top.appendChild(el("span", "flag-contract", fmtInt(o.size)));
      top.appendChild(el("span", "flag-size", o.prices > 1
        ? o.lo.toFixed(dec) + "\u2013" + o.hi.toFixed(dec) : o.vwap.toFixed(dec)));
      var block = o.tag === "block" && !o.off && !o.auction;
      var label = el("span", "flag-lean lp-kind", (block ? "BLOCK " : "") + KIND_TEXT[kind]);
      var why = block ? KIND_TITLE.block : KIND_TITLE[kind];
      if (why) label.title = why;
      top.appendChild(label);
      row.appendChild(top);
      var sub = el("div", "flag-sub");
      sub.appendChild(el("span", "", o.prints + (o.prints === 1 ? " print" : " prints") +
        (o.prices > 1 ? " across " + o.prices + " prices, avg " + o.vwap.toFixed(dec) : "")));
      if (kind === "hedge" || kind === "package") sub.appendChild(el("span", "lp-leg", legText(o)));
      if (o.outcome) {
        var tag = el("span", "flag-tag lp-outcome lp-" + o.outcome, OUTCOME_TEXT[o.outcome] || o.outcome);
        tag.title = OUTCOME_TITLE[o.outcome] || "";
        sub.appendChild(tag);
        if (typeof o.after === "number" && o.outcome !== "pending") {
          sub.appendChild(el("span", "", "then " + o.after.toFixed(dec)));
        }
      }
      row.appendChild(sub);
      row.addEventListener("click", function () { focusFootprint(o.tsMs); });
      lpList.appendChild(row);
    });
  }

  // ---- the footprint ---------------------------------------------------

  function focusFootprint(ms) {
    fpEndMs = ms;
    var list = shownMinutes();
    renderFootprint(list, calc.tickOf(list, ix));
  }

  /** Index of the footprint's last bar: the one holding fpEndMs, else the
   *  newest. */
  function endIndex(bars) {
    if (fpEndMs === null) return bars.length - 1;
    for (var i = bars.length - 1; i >= 0; i--) {
      if (bars[i].t0 <= fpEndMs) return i;
    }
    return 0;
  }

  /** A bar's span: a time bar's bucket, a range bar's first to last print. */
  function barEnd(b, bucket) { return b.range ? b.t1 : b.t0 + bucket * MINUTE; }
  function etSeconds(ms) {
    return new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit",
                                              second: "2-digit", hour12: false }).format(new Date(ms));
  }

  /** The range bars to draw, under the Hours choice; or why there are none. */
  function rangeBarsShown() {
    if (!pr) return { why: "Reading the tape\u2026" };
    if (!pr.available) return { why: pr.reason };
    if (pr.rangeError) return { why: "Range " + pr.rangeError + "." };
    if (rangeKey.split("|")[0] !== String(rangeTicks())) return { why: "Reading the tape\u2026" };
    var list = rangeBars;
    if (hoursSelect.value === "rth") list = list.filter(function (b) { return regularHours(b.t0); });
    if (!list.length) return { why: "No range bars in the hours shown." };
    return { bars: calc.fromRangeBars(list) };
  }

  function renderFootprint(list, tick) {
    var ranged = rangeTicks() > 0;
    var bucket = ranged ? 0 : parseInt(fpBucketSelect.value, 10) || 5;
    var multi = fpDaysWanted() > 1;
    if (fpDaysSelect) {
      fpDaysSelect.disabled = ranged;
      fpDaysSelect.title = ranged ? "Range bars are one session at a time: pick time bars for more days"
        : "Sessions to draw: this one and the ones before it that were recorded (time bars only)";
    }
    fpWholeBtn.textContent = multi ? "All days" : "Whole day";
    if (multi) {
      loadEarlier();
      if (earlier.key === earlierKey() && earlier.minutes.length) list = inHours(earlier.minutes).concat(list);
    }
    var bars;
    if (ranged) {
      var rb = rangeBarsShown();
      if (!rb.bars) {
        fpSvg.style.display = "none";
        fpPlaceholder.style.display = "";
        fpPlaceholder.textContent = rb.why;
        if (fpHint) fpHint.textContent = "";
        fpView = null;
        if (view) view.band.setAttribute("visibility", "hidden");
        return;
      }
      bars = rb.bars;
    } else bars = calc.buildBars(list, ix, bucket);
    calc.volumeAverage(bars, VOL_AVG_BARS);
    // Only bars that traded: an empty one is never drawn, so it mustn't
    // count towards the zoom or the paging either.
    bars = bars.filter(function (b) { return b.lo !== null; });
    fpSrc = { bars: bars, tick: tick, bucket: bucket, ranged: ranged, multi: multi };
    showFootprint();
  }

  /**
   * Lays out and draws fpSrc's bars at the current zoom: how many bars
   * (fpWhole: all that fit; fpCols: the wheel's count; else as many as fit
   * with their numbers), which is last (fpEndMs), and which prices (fpPrice,
   * else every price traded in them). Zooming and panning come back here
   * without rebuilding the bars.
   */
  function showFootprint() {
    var src = fpSrc;
    if (!src) return;
    var bars = src.bars, tick = src.tick, bucket = src.bucket, ranged = src.ranged, multi = src.multi;
    var W = widthOf(fpSvg, fpCard);
    var labelW = 58, profileW = Math.max(70, Math.min(130, Math.round(W * 0.14)));
    var gridW = W - labelW - profileW - 12;
    var maxCols = Math.max(2, Math.floor(gridW / FP_MIN_COL_W));
    var cols, end, from;
    if (fpWhole) {
      cols = Math.min(bars.length, maxCols);
      end = bars.length - 1;
    } else {
      cols = fpCols ? Math.max(FP_MIN_COLS, Math.min(maxCols, fpCols))
                    : Math.max(2, Math.min(FP_MAX_COLS, Math.floor(gridW / FP_COL_MIN)));
      end = endIndex(bars);
      // A full window when there are bars enough, even near the start.
      end = Math.max(end, Math.min(bars.length - 1, cols - 1));
      if (end >= bars.length - 1) fpEndMs = null;   // back at the newest: follow it again
    }
    from = Math.max(0, end - cols + 1);
    // Rows as the columns' width allows (numbers, or colour only), the same
    // zoomed in on prices or not, so the chart keeps its height.
    var rowsMax = fpWhole || cols * FP_COL_MIN > gridW ? FP_WHOLE_ROWS : FP_MAX_ROWS;
    var fp = calc.footprint(bars, from, end, tick, rowsMax, fpPrice);
    fpWholeBtn.setAttribute("aria-pressed", fpWhole ? "true" : "false");
    fpWholeBtn.classList.toggle("od-primary", fpWhole);
    fpLatest.disabled = !fpWhole && fpEndMs === null && !fpCols && !fpPrice;
    fpLater.disabled = fpWhole || fpEndMs === null;
    fpEarlier.disabled = fpWhole || from <= 0;
    if (!fp) {
      fpSvg.style.display = "none";
      fpPlaceholder.style.display = "";
      fpPlaceholder.textContent = "Nothing traded in these bars.";
      // Kept for the paging buttons, which still have somewhere to go.
      fpView = { bars: bars, from: from, end: end, colsWanted: cols, bucket: bucket };
      return;
    }
    fpPlaceholder.style.display = "none";
    fpSvg.style.display = "";
    drawFootprint(fp, W, labelW, profileW, tick, bucket, multi, fpPrice ? rowsMax : 0);
    if (fpHint) {
      var first = fp.cols[0].bar, last = fp.cols[fp.cols.length - 1].bar;
      var span = multi ? (earlier.loading ? "reading earlier days… · "
        : earlier.failed ? "couldn't read earlier days · "
        : (earlier.days.length + 1) + " sessions" + (earlier.days.length + 1 < fpDaysWanted() ? " (all recorded)" : "") + " · ") : "";
      var at = function (ms) { return (multi ? sessionLabel(etDate(ms)) + " " : "") + etClock(ms); };
      fpHint.textContent = span + (ranged ? "range " + (rangeTicks() * tick).toFixed(calc.decimalsOf(tick)) + " · " : "") +
        (fpWhole ? (from > 0 ? "the newest " + fp.cols.length + " of " + bars.length + " bars (larger bars fit more) · "
                             : (multi ? "all days, " : "whole day, ") + fp.cols.length + " bars · ")
                 : fpCols ? fp.cols.length + " of " + bars.length + " bars · " : "") +
        at(first.t0) + "–" + at(barEnd(last, bucket)) + " ET · rows of " +
        fp.step.toFixed(calc.decimalsOf(tick)) + (fpPrice ? " (prices zoomed)" : "") +
        (fp.outside ? " · " + fmtInt(fp.outside) + " " + unit() + " far from the market left out" : "") +
        (fpCols || fpPrice || fpEndMs !== null ? " · double-click to reset" : "");
    }
    // The band on the delta chart: where these bars are.
    if (view) {
      var t0 = fp.cols[0].bar.t0, t1 = barEnd(fp.cols[fp.cols.length - 1].bar, bucket);
      var a = -1, z = -1;
      view.bars.forEach(function (b, i) {
        if (b.t0 + view.bucket * MINUTE > t0 && b.t0 < t1) { if (a < 0) a = i; z = i; }
      });
      if (a >= 0) {
        view.band.setAttribute("x", view.padL + view.slot[a] * view.bw);
        view.band.setAttribute("width", (view.slot[z] - view.slot[a] + 1) * view.bw);
        view.band.setAttribute("visibility", "visible");
      } else view.band.setAttribute("visibility", "hidden");
    }
    fpView.bars = bars;
    fpView.from = from;
    fpView.end = end;
    fpView.colsWanted = cols;
    fpView.maxCols = maxCols;
    fpView.rowsMax = rowsMax;
    fpView.bucket = bucket;
  }

  /** fillRows: with prices zoomed, the rows stretch to fill this many rows'
   *  height, so the chart keeps its size whatever the step. */
  function drawFootprint(fp, W, labelW, profileW, tick, bucket, multi, fillRows) {
    var gridW = W - labelW - profileW - 12;
    var colW = gridW / fp.cols.length;
    // Too narrow for "sold x bought": colour only, the numbers on hover.
    var compact = colW < FP_COL_MIN;
    var ROW_H = compact ? FP_COMPACT_ROW_H : FP_ROW_H;
    if (fillRows && fp.rows.length) ROW_H = Math.max(ROW_H, fillRows * ROW_H / fp.rows.length);
    var gap = colW >= 6 ? 1 : 0;
    var padT = 22, footH = panelsHeight(compact);
    var H = padT + fp.rows.length * ROW_H + footH;
    fpSvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    fpSvg.textContent = "";
    var dec = calc.decimalsOf(tick);
    var rowY = new Map();
    fp.rows.forEach(function (p, r) { rowY.set(p, padT + r * ROW_H); });
    var lastLabelX = -Infinity;
    var lastDay = "", dayPending = false;

    // The colour cap: a high percentile of |delta| over the cells shown.
    var deltas = [];
    fp.cols.forEach(function (c) { c.cells.forEach(function (v) { if (v[0] !== v[1]) deltas.push(Math.abs(v[0] - v[1])); }); });
    deltas.sort(function (a, b) { return a - b; });
    var cap = deltas.length ? deltas[Math.min(deltas.length - 1, Math.floor(deltas.length * COLOR_PERCENTILE))] : 1;

    // Price labels: every row when there's room, else every other.
    var labelEvery = compact ? Math.max(1, Math.ceil(16 / ROW_H)) : fp.rows.length > 24 ? 2 : 1;
    fp.rows.forEach(function (p, r) {
      if (r % labelEvery) return;
      text(fpSvg, labelW - 6, padT + r * ROW_H + ROW_H / 2 + 3.5, p.toFixed(dec), "tick-label", "end");
    });

    fp.cols.forEach(function (c, ci) {
      var x = labelW + ci * colW;
      var mid = x + colW / 2;
      // Over several sessions: a line where a new session starts (a
      // future's at 18:00 ET), the bar's own date on the first label after it.
      var day = multi ? sessionDayOf(c.bar.t0) : "";
      var newDay = multi && day !== lastDay;
      if (newDay && ci > 0) {
        fpSvg.appendChild(svgEl("line", { x1: x, x2: x, y1: 18, y2: padT + fp.rows.length * ROW_H + panelsHeight(compact),
          "class": "fp-day" }));
      }
      if (newDay) dayPending = true;
      var wantGap = dayPending ? 78 : (c.bar.range ? 64 : 44);
      if (mid - lastLabelX >= wantGap) {
        var lbl = c.bar.range ? etSeconds(c.bar.t0) : etClock(c.bar.t0);
        if (dayPending) { lbl = sessionLabel(etDate(c.bar.t0)).replace(/^\w+ /, "") + " " + lbl; dayPending = false; }
        text(fpSvg, mid, 13, lbl, "tick-label", "middle");
        lastLabelX = mid;
      }
      lastDay = day;
      if (!compact) {
        fpSvg.appendChild(svgEl("rect", { x: x + 1, y: padT, width: colW - 2, height: fp.rows.length * ROW_H, "class": "fp-col" }));
      }
      c.cells.forEach(function (v, p) {
        var y = rowY.get(p);
        var d = v[0] - v[1];
        if (compact) {
          // Hue: who won the cell. Strength: how much traded there.
          var tot = v[0] + v[1] + v[2];
          fpSvg.appendChild(svgEl("rect", {
            x: x + gap / 2, y: y, width: Math.max(0.5, colW - gap), height: ROW_H - 1,
            "class": "fp-cell " + (d > 0 ? "fp-buy" : d < 0 ? "fp-sell" : "fp-unk"),
            // Square root: most cells are far below the busiest, and on a
            // straight scale they all but vanish.
            "fill-opacity": (0.15 + 0.8 * Math.sqrt(Math.min(1, tot / fp.maxCell))).toFixed(2),
          }));
          return;
        }
        if (d) {
          fpSvg.appendChild(svgEl("rect", {
            x: x + 1, y: y + 1, width: colW - 2, height: ROW_H - 2, rx: 2,
            "class": d > 0 ? "fp-cell fp-buy" : "fp-cell fp-sell",
            "fill-opacity": (0.14 + 0.5 * Math.min(1, Math.abs(d) / cap)).toFixed(2),
          }));
        }
        text(fpSvg, mid - 6, y + ROW_H / 2 + 3.5, fmtShort(v[1]), "fp-num", "end");
        text(fpSvg, mid, y + ROW_H / 2 + 3.5, "×", "fp-x", "middle");
        text(fpSvg, mid + 6, y + ROW_H / 2 + 3.5, fmtShort(v[0]), "fp-num", "start");
      });
      if (c.poc !== null && compact) {
        // Narrow: a box reads as a zero; a line through the cell doesn't.
        fpSvg.appendChild(svgEl("rect", { x: x + gap / 2, y: rowY.get(c.poc) + ROW_H / 2 - 1.5,
          width: Math.max(1, colW - gap), height: 2, "class": "fp-close" }));
      } else if (c.poc !== null) {
        fpSvg.appendChild(svgEl("rect", { x: x + 1.5, y: rowY.get(c.poc) + 1.5, width: colW - 3, height: ROW_H - 3, rx: 2, "class": "fp-poc" }));
      }
      // Where the bar closed: a tick on the cell's right edge.
      if (c.bar.close !== null && !compact) {
        var row = null;
        fp.rows.forEach(function (p) { if (row === null && c.bar.close >= p - 1e-9) row = p; });
        if (row !== null) {
          fpSvg.appendChild(svgEl("rect", { x: x + colW - 4, y: rowY.get(row) + 3, width: 3, height: ROW_H - 6, rx: 1, "class": "fp-close" }));
        }
      }
    });

    drawPanels(fp, padT + fp.rows.length * ROW_H, labelW, colW, gap, compact);

    // The profile of every bar shown: sold, then bought, then the rest.
    var px = labelW + gridW + 12;
    text(fpSvg, px, 13, "All bars shown", "tick-label");
    fp.rows.forEach(function (p) {
      var v = fp.profile.get(p);
      if (!v) return;
      var y = rowY.get(p) + (compact ? 1 : 3), h = ROW_H - (compact ? 2 : 6);
      var scale = (profileW - 4) / fp.maxProfile;
      var x = px;
      [[v[1], "fp-sell"], [v[0], "fp-buy"], [v[2], "fp-unk"]].forEach(function (seg) {
        var w = seg[0] * scale;
        if (w < 0.5) return;
        fpSvg.appendChild(svgEl("rect", { x: x, y: y, width: Math.max(1, w - 1), height: h, rx: 1.5, "class": seg[1] }));
        x += w;
      });
    });

    var hover = svgEl("rect", { "class": "agg-hover", visibility: "hidden", rx: 2 });
    fpSvg.appendChild(hover);
    fpView = { W: W, H: H, padT: padT, labelW: labelW, colW: colW, gridW: gridW, fp: fp, hover: hover, dec: dec,
               tick: tick, bucket: bucket, rowH: ROW_H, footTop: padT + fp.rows.length * ROW_H, multi: !!multi };
  }

  // ---- under the footprint: bar statistics, volume, delta candles -------

  var PANEL_GAP = 8, VOL_H = 44, DC_H = 60, VOL_AVG_BARS = 20, VOL_LOUD = 1.5;
  function statRowH(compact) { return compact ? 9 : 18; }
  function panelsHeight(compact) {
    return PANEL_GAP + 3 * statRowH(compact) + PANEL_GAP + VOL_H + PANEL_GAP + DC_H + 6;
  }

  /** A scale for magnitudes where one outlier mustn't flatten the rest:
   *  the 98th percentile x 1.5, never past the largest. */
  function capOf(values) {
    var v = values.map(Math.abs).sort(function (a, b) { return a - b; });
    if (!v.length) return 1;
    return Math.max(1, Math.min(v[v.length - 1], v[Math.floor((v.length - 1) * DELTA_PERCENTILE)] * 1.5));
  }

  /**
   * Three panels under the footprint, a column per bar as above it:
   *  - the bar statistics: volume, delta and cumulative delta, each cell
   *    shaded by its size, so the unusual bar stands out before it's read;
   *  - volume, with the average of the last VOL_AVG_BARS bars as a line;
   *    a bar past VOL_LOUD x that average drawn solid;
   *  - delta candles: delta opens at zero, its wick the highest and lowest
   *    it reached inside the bar, its body where it closed. A long wick on
   *    the other side of the body is one side pushing and the other taking
   *    it all back (a delta reversal).
   */
  function drawPanels(fp, top, labelW, colW, gap, compact) {
    var bars = fp.cols.map(function (c) { return c.bar; });
    var TR = statRowH(compact);
    var maxVol = Math.max(1, Math.max.apply(null, bars.map(function (b) { return Math.max(b.vol, b.volAvg || 0); })));
    var dCap = capOf(bars.map(function (b) { return b.delta; }));
    var cCap = Math.max(1, Math.max.apply(null, bars.map(function (b) { return Math.abs(b.cvd); })));
    var gridR = labelW + colW * bars.length;
    var cx = function (i) { return labelW + i * colW + colW / 2; };
    var label = function (y, str) { text(fpSvg, labelW - 6, y, str, "tick-label", "end"); };

    // 1. The statistics.
    var y0 = top + PANEL_GAP;
    var stats = [
      ["Volume", function (b) { return b.vol; }, maxVol, function () { return "fp-vol"; }, fmtShort],
      ["Delta", function (b) { return b.delta; }, dCap, signClass, fmtShortSigned],
      ["Cum Δ", function (b) { return b.cvd; }, cCap, signClass, fmtShortSigned],
    ];
    stats.forEach(function (row, r) {
      var y = y0 + r * TR;
      label(y + TR / 2 + 3.5, compact && r === 2 ? "Cum" : row[0]);
      bars.forEach(function (b, i) {
        var v = row[1](b);
        var x = labelW + i * colW;
        fpSvg.appendChild(svgEl("rect", {
          x: x + gap / 2, y: y + 0.5, width: Math.max(0.5, colW - gap), height: TR - 1, rx: compact ? 0 : 2,
          "class": "fp-stat " + row[3](v),
          "fill-opacity": (0.08 + 0.62 * Math.min(1, Math.abs(v) / row[2])).toFixed(2),
        }));
        if (!compact) {
          var t = text(fpSvg, x + colW / 2, y + TR / 2 + 4, row[4](v), "fp-foot", "middle");
          if (r === 1) t.setAttribute("font-weight", "600");
        }
      });
    });

    // 2. Volume and its average.
    var vTop = y0 + 3 * TR + PANEL_GAP, vBase = vTop + VOL_H;
    label(vTop + 10, "Vol");
    fpSvg.appendChild(svgEl("line", { x1: labelW, x2: gridR, y1: vBase, y2: vBase, "class": "gridline" }));
    var bw = compact ? Math.max(0.5, colW - gap) : Math.max(4, colW * 0.42);
    var pts = [];
    bars.forEach(function (b, i) {
      var h = b.vol / maxVol * VOL_H;
      if (h >= 0.5) {
        var loud = b.volAvg > 0 && b.vol >= VOL_LOUD * b.volAvg;
        fpSvg.appendChild(svgEl("rect", { x: cx(i) - bw / 2, y: vBase - h, width: bw, height: h,
          "class": "fp-vol" + (loud ? " fp-vol-loud" : "") }));
      }
      if (b.volAvg > 0) pts.push(cx(i).toFixed(1) + "," + (vBase - b.volAvg / maxVol * VOL_H).toFixed(1));
    });
    if (pts.length > 1) fpSvg.appendChild(svgEl("polyline", { points: pts.join(" "), "class": "fp-vol-avg" }));

    // 3. Delta candles.
    var dTop = vBase + PANEL_GAP, zero = dTop + DC_H / 2;
    var wCap = capOf([].concat(bars.map(function (b) { return b.dHi; }), bars.map(function (b) { return b.dLo; })));
    var yD = function (d) { return zero - Math.max(-1, Math.min(1, d / wCap)) * (DC_H / 2 - 2); };
    label(zero - 2, "Δ");
    label(zero + 9, "candles");
    fpSvg.appendChild(svgEl("line", { x1: labelW, x2: gridR, y1: zero, y2: zero, "class": "gridline" }));
    var cw = compact ? Math.max(0.5, colW - gap) : Math.max(5, Math.min(26, colW * 0.4));
    bars.forEach(function (b, i) {
      var m = cx(i);
      if (b.dHi > b.dLo && !(compact && colW < 4)) {
        fpSvg.appendChild(svgEl("line", { x1: m, x2: m, y1: yD(b.dHi), y2: yD(b.dLo), "class": "fp-wick" }));
      }
      var a = yD(b.delta);
      if (b.delta) {
        fpSvg.appendChild(svgEl("rect", { x: m - cw / 2, y: Math.min(a, zero), width: cw,
          height: Math.max(1, Math.abs(a - zero)), "class": signClass(b.delta) }));
      } else {
        fpSvg.appendChild(svgEl("rect", { x: m - cw / 2, y: zero - 0.5, width: cw, height: 1, "class": "fp-flat" }));
      }
    });
  }

  function signClass(v) {
    return v > 0 ? "fp-buy" : v < 0 ? "fp-sell" : "fp-flat";
  }

  function hideFpTip() {
    if (fpTooltip) fpTooltip.classList.remove("visible");
    if (fpView && fpView.hover) fpView.hover.setAttribute("visibility", "hidden");
  }

  function onFpMove(ev) {
    if (!fpView || !fpView.fp) return;
    var r = fpSvg.getBoundingClientRect();
    var x = (ev.clientX - r.left) * (fpView.W / r.width);
    var y = (ev.clientY - r.top) * (fpView.H / r.height);
    var fp = fpView.fp;
    var ROW_H = fpView.rowH;
    var ri = Math.floor((y - fpView.padT) / ROW_H);
    if (y >= fpView.footTop && x >= fpView.labelW) { panelTip(ev, x); return; }
    if (ri < 0 || ri >= fp.rows.length || x < fpView.labelW) { hideFpTip(); return; }
    var p = fp.rows[ri];
    var ci = Math.floor((x - fpView.labelW) / fpView.colW);
    var inGrid = ci < fp.cols.length && x < fpView.labelW + fpView.gridW;
    var v = inGrid ? fp.cols[ci].cells.get(p) : fp.profile.get(p);
    if (!v) { hideFpTip(); return; }
    if (inGrid) {
      fpView.hover.setAttribute("x", fpView.labelW + ci * fpView.colW + 1);
      fpView.hover.setAttribute("y", fpView.padT + ri * ROW_H + 1);
      fpView.hover.setAttribute("width", fpView.colW - 2);
      fpView.hover.setAttribute("height", Math.max(1, ROW_H - 2));
      fpView.hover.setAttribute("visibility", "visible");
    } else fpView.hover.setAttribute("visibility", "hidden");
    fpTooltip.textContent = "";
    var top = Math.round((p + fp.step - fpView.tick) * 10000) / 10000;
    var priceLabel = top > p ? p.toFixed(fpView.dec) + "–" + top.toFixed(fpView.dec) : p.toFixed(fpView.dec);
    var when = inGrid
      ? (fpView.multi ? sessionLabel(etDate(fp.cols[ci].bar.t0)) + " " : "") + (fp.cols[ci].bar.range ? etSeconds(fp.cols[ci].bar.t0) + "\u2013" + etSeconds(fp.cols[ci].bar.t1)
         : etClock(fp.cols[ci].bar.t0) + "\u2013" + etClock(barEnd(fp.cols[ci].bar, fpView.bucket))) + " ET"
      : "all bars shown";
    var head = el("div", "row");
    head.appendChild(el("span", "strong", priceLabel + " · " + when));
    fpTooltip.appendChild(head);
    tipRow(fpTooltip, "Sold (at the bid)", fmtInt(v[1]));
    tipRow(fpTooltip, "Bought (at the ask)", fmtInt(v[0]));
    if (v[2]) tipRow(fpTooltip, "At mid or unquoted", fmtInt(v[2]));
    tipRow(fpTooltip, "Delta", fmtSigned(v[0] - v[1]), "strong");
    if (inGrid) {
      var b = fp.cols[ci].bar;
      tipRow(fpTooltip, "Whole bar", fmtInt(b.vol) + ", delta " + fmtSigned(b.delta));
      if (fp.cols[ci].poc === p) tipRow(fpTooltip, "Busiest price", "of this bar");
      if (b.short) tipRow(fpTooltip, "Recorded", b.n + " of " + fpView.bucket + " min");
      if (b.off) tipRow(fpTooltip, "Not trades then", fmtInt(b.off) + " (late, packages, avg price), on no level");
      if (b.range && !b.closed) tipRow(fpTooltip, "Range bar", "still forming");
    }
    fpTooltip.classList.add("visible");
    placeTip(fpTooltip, fpCard, ev);
  }
  /** Hover under the footprint: the bar's statistics, its delta's path,
   *  and how its volume compares with the average. */
  function panelTip(ev, x) {
    var fp = fpView.fp;
    var ci = Math.floor((x - fpView.labelW) / fpView.colW);
    if (ci < 0 || ci >= fp.cols.length) { hideFpTip(); return; }
    var b = fp.cols[ci].bar;
    fpView.hover.setAttribute("x", fpView.labelW + ci * fpView.colW + 1);
    fpView.hover.setAttribute("y", fpView.footTop + 2);
    fpView.hover.setAttribute("width", Math.max(1, fpView.colW - 2));
    fpView.hover.setAttribute("height", fpView.H - fpView.footTop - 4);
    fpView.hover.setAttribute("visibility", "visible");
    fpTooltip.textContent = "";
    var head = el("div", "row");
    head.appendChild(el("span", "strong", (fpView.multi ? sessionLabel(etDate(b.t0)) + " " : "") + (b.range ? etSeconds(b.t0) + "–" + etSeconds(b.t1)
      : etClock(b.t0) + "–" + etClock(barEnd(b, fpView.bucket))) + " ET"));
    fpTooltip.appendChild(head);
    tipRow(fpTooltip, "Volume", fmtInt(b.vol) +
      (b.volAvg > 0 ? " (" + (b.vol / b.volAvg).toFixed(1) + "× average)" : ""));
    tipRow(fpTooltip, "Delta", fmtSigned(b.delta), "strong");
    tipRow(fpTooltip, "Delta's high", fmtSigned(b.dHi));
    tipRow(fpTooltip, "Delta's low", fmtSigned(b.dLo));
    tipRow(fpTooltip, "Cumulative delta", fmtSigned(b.cvd));
    if (!b.range) tipRow(fpTooltip, "High and low", "at each minute's end");
    if (b.short) tipRow(fpTooltip, "Recorded", b.n + " of " + fpView.bucket + " min");
    if (b.range && !b.closed) tipRow(fpTooltip, "Range bar", "still forming");
    fpTooltip.classList.add("visible");
    placeTip(fpTooltip, fpCard, ev);
  }

  fpSvg.addEventListener("pointermove", onFpMove);
  fpSvg.addEventListener("pointerdown", onFpMove);
  fpSvg.addEventListener("pointerleave", hideFpTip);

  /** Redraw at the new zoom, once per frame however fast the mouse moves. */
  var fpFrame = 0;
  function reshow() {
    if (fpFrame) return;
    fpFrame = requestAnimationFrame(function () {
      fpFrame = 0;
      if (fpSrc) showFootprint();
      else if (target && loaded) redrawFootprint();
    });
  }
  /** Make bars[end] the last one shown (the newest: follow it again). */
  function setEnd(end) {
    var bars = fpView.bars;
    end = Math.max(0, Math.min(bars.length - 1, end));
    fpEndMs = end >= bars.length - 1 ? null : bars[end].t0;
  }
  /** Leave the whole day for a window of `cols` bars ending at `end`. */
  function toWindow(cols, end) {
    fpWhole = false;
    store("fpWhole", "");
    fpCols = cols;
    store("fpCols", String(cols));
    setEnd(end);
  }

  function page(dir) {
    if (!fpView || !fpView.bars) return;
    var step = Math.max(1, Math.floor(fpView.colsWanted / 2));
    var end = Math.max(0, Math.min(fpView.bars.length - 1, fpView.end + dir * step));
    // Never page back past a full first window.
    if (dir < 0) end = Math.max(end, Math.min(fpView.bars.length - 1, fpView.colsWanted - 1));
    setEnd(end);
    reshow();
  }
  fpEarlier.addEventListener("click", function () { page(-1); });
  fpLater.addEventListener("click", function () { page(1); });
  fpLatest.addEventListener("click", function () { resetZoom(); });
  function setWhole(on) {
    fpWhole = on;
    store("fpWhole", on ? "1" : "");
    if (on) fpPrice = null;
    if (!target || !loaded) return;
    reshow();
  }
  fpWholeBtn.addEventListener("click", function () { setWhole(!fpWhole); });
  /** Back to the newest bars, as many as fit with their numbers, every price. */
  function resetZoom() {
    fpEndMs = null;
    fpCols = null;
    store("fpCols", "");
    fpPrice = null;
    setWhole(false);
  }

  // Mouse, as the order book's: the wheel zooms the bars around the pointer,
  // or the prices over the price labels and the profile; dragging moves
  // through time (sideways) and prices (up and down); Shift + wheel or a
  // sideways swipe moves through time; arrow keys too, with the pointer on
  // the chart; a double-click resets.
  var FP_ZOOM = 1.25;
  var fpWheelAcc = 0, fpPanAcc = 0, fpLastZoom = 0;
  var fpDrag = null, fpDragged = false, fpHovering = false;
  function fpPoint(ev) {
    var r = fpSvg.getBoundingClientRect();
    return { x: (ev.clientX - r.left) * (fpView.W / r.width), y: (ev.clientY - r.top) * (fpView.H / r.height),
             scale: fpView.W / r.width };
  }
  /** The prices shown, top of the top row to the bottom row. */
  function priceWindow() {
    var rows = fpView.fp.rows;
    return { lo: rows[rows.length - 1], hi: rows[0] + fpView.fp.step };
  }
  function zoomBars(out, x) {
    var bars = fpView.bars, cur = fpView.colsWanted;
    var n = out ? Math.max(cur + 1, Math.ceil(cur * FP_ZOOM)) : Math.min(cur - 1, Math.floor(cur / FP_ZOOM));
    n = Math.max(FP_MIN_COLS, Math.min(fpView.maxCols, Math.min(bars.length, n)));
    if (n === cur) return;
    // The bar under the pointer stays under it.
    var f = Math.max(0, Math.min(1, (x - fpView.labelW) / fpView.gridW));
    var at = fpView.from + f * cur;
    var end = Math.round(at - f * n) + n - 1;
    toWindow(n, Math.max(end, n - 1));
    reshow();
  }
  function zoomPrices(out, y) {
    var fp = fpView.fp, w = priceWindow();
    var span = w.hi - w.lo;
    var f = Math.max(0, Math.min(1, (y - fpView.padT) / (fp.rows.length * fpView.rowH)));
    var at = w.hi - f * span;                       // the price under the pointer stays there
    var next = span * (out ? FP_ZOOM : 1 / FP_ZOOM);
    var fit = fp.fitHi - fp.fitLo + fpView.tick;
    if (out && next >= fit) { fpPrice = null; reshow(); return; }
    // Closest: a tick a row, the rows filled.
    // (two short of the rows: the window's ends round outwards to rows).
    next = Math.max(next, (fpView.rowsMax - 2) * fpView.tick);
    if (next === span && !out) return;
    var hi = at + f * next;
    fpPrice = { lo: hi - next, hi: hi };
    reshow();
  }
  fpSvg.addEventListener("wheel", function (ev) {
    if (!fpView || !fpView.fp || (!ev.deltaY && !ev.deltaX)) return;
    ev.preventDefault();
    hideFpTip();
    var unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? 800 : 1;
    var dx = ev.deltaX * unit, dy = ev.deltaY * unit;
    var pt = fpPoint(ev);
    if (Math.abs(dx) > Math.abs(dy) || ev.shiftKey) {
      // Through time: a bar per column's width of movement.
      fpPanAcc += Math.abs(dx) > Math.abs(dy) ? dx : dy;
      var cols = Math.trunc(fpPanAcc / Math.max(8, fpView.colW / pt.scale));
      if (!cols) return;
      fpPanAcc = 0;
      if (fpWhole) toWindow(fpView.colsWanted, fpView.end + cols);
      else setEnd(fpView.end + cols);
      reshow();
      return;
    }
    // One step per ZOOM_GAP_MS, as the order book: a trackpad's momentum
    // can't race to the whole day.
    if (Date.now() - fpLastZoom < 150) { fpWheelAcc = 0; return; }
    fpWheelAcc += dy;
    if (Math.abs(fpWheelAcc) < 50) return;
    var out = fpWheelAcc > 0;
    fpWheelAcc = 0;
    fpLastZoom = Date.now();
    var onPrices = pt.y < fpView.footTop && (pt.x < fpView.labelW || pt.x > fpView.labelW + fpView.gridW);
    if (onPrices) zoomPrices(out, pt.y);
    else zoomBars(out, pt.x);
  }, { passive: false });
  fpSvg.addEventListener("mousedown", function (ev) {
    if (ev.button !== 0 || !fpView || !fpView.fp) return;
    var pt = fpPoint(ev);
    if (pt.x < fpView.labelW || pt.x > fpView.labelW + fpView.gridW) return;
    var w = priceWindow();
    fpDrag = { x: ev.clientX, y: ev.clientY, scale: pt.scale, end: fpView.end, cols: fpView.colsWanted,
               colW: fpView.colW, perPx: (w.hi - w.lo) / (fpView.fp.rows.length * fpView.rowH), win: w,
               whole: fpWhole, moved: false };
    fpDragged = false;
    ev.preventDefault();
  });
  window.addEventListener("mousemove", function (ev) {
    if (!fpDrag || !fpView) return;
    var dx = (ev.clientX - fpDrag.x) * fpDrag.scale, dy = (ev.clientY - fpDrag.y) * fpDrag.scale;
    if (!fpDrag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
    if (!fpDrag.moved) {
      fpDrag.moved = true;
      fpSvg.classList.add("fp-grabbing");
      hideFpTip();
    }
    // The chart follows the mouse: dragging right shows earlier bars,
    // dragging down higher prices.
    var cols = Math.round(dx / fpDrag.colW);
    if (cols) {
      if (fpDrag.whole) { toWindow(fpDrag.cols, fpDrag.end - cols); fpDrag.whole = false; }
      else setEnd(fpDrag.end - cols);
    } else if (!fpDrag.whole) setEnd(fpDrag.end);
    if (Math.abs(dy) >= 5) {
      var shift = dy * fpDrag.perPx;
      fpPrice = { lo: fpDrag.win.lo + shift, hi: fpDrag.win.hi + shift };
    }
    reshow();
  });
  window.addEventListener("mouseup", function () {
    if (!fpDrag) return;
    fpDragged = fpDrag.moved;
    fpDrag = null;
    fpSvg.classList.remove("fp-grabbing");
  });
  fpSvg.addEventListener("dblclick", function (ev) {
    ev.preventDefault();
    resetZoom();
  });
  fpSvg.addEventListener("mouseenter", function () { fpHovering = true; });
  fpSvg.addEventListener("mouseleave", function () { fpHovering = false; });
  document.addEventListener("keydown", function (ev) {
    if (!fpHovering || !fpView || !fpView.fp || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    if (ev.code !== "ArrowLeft" && ev.code !== "ArrowRight") return;
    var tag = (ev.target && ev.target.tagName) || "";
    if (/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(tag) || (ev.target && ev.target.isContentEditable)) return;
    ev.preventDefault();
    // A tenth of the bars shown each press, at least one.
    var step = (ev.code === "ArrowLeft" ? -1 : 1) * Math.max(1, Math.round(fpView.colsWanted / 10));
    if (fpWhole) toWindow(fpView.colsWanted, fpView.end + step);
    else setEnd(fpView.end + step);
    reshow();
  });
  // In the whole day, a click looks closer: the usual view, that bar in its
  // middle. Not at the end of a drag.
  fpSvg.addEventListener("click", function (ev) {
    if (fpDragged) { fpDragged = false; return; }
    if (!fpWhole || !fpView || !fpView.fp) return;
    var ci = Math.floor((fpPoint(ev).x - fpView.labelW) / fpView.colW);
    var cols = fpView.fp.cols;
    if (ci < 0 || ci >= cols.length) return;
    var half = Math.floor(Math.max(2, Math.min(FP_MAX_COLS, Math.floor(fpView.gridW / FP_COL_MIN))) / 2);
    var last = cols[Math.min(cols.length - 1, ci + half)].bar;
    fpEndMs = last === cols[cols.length - 1].bar ? null : last.t0;
    fpCols = null;
    store("fpCols", "");
    setWhole(false);
  });

  // ---- controls --------------------------------------------------------

  bucketSelect.addEventListener("change", render);
  function barsChanged() {
    if (!target) return;
    barsShown = fpBucketSelect.value;
    store("fpBars:" + target.symbol, fpBucketSelect.value);
    fpEndMs = null;
    if (rangeTicks() && rangeKey.split("|")[0] !== String(rangeTicks())) loadPrints(true);
    if (loaded) render();
  }
  fpBucketSelect.addEventListener("change", function () {
    if (fpBucketSelect.value === CUSTOM) { openCustom(); return; }
    if (fpCustom) fpCustom.hidden = true;
    barsChanged();
  });
  // Days: kept across visits, like the other footprint choices.
  if (fpDaysSelect) {
    var keptDays = stored("fpDays");
    if (Array.prototype.some.call(fpDaysSelect.options, function (o) { return o.value === keptDays; })) fpDaysSelect.value = keptDays;
    fpDaysSelect.addEventListener("change", function () {
      store("fpDays", fpDaysSelect.value === "1" ? "" : fpDaysSelect.value);
      fpEndMs = null;
      if (target && loaded) redrawFootprint();
    });
  }
  if (fpCustom) {
    document.getElementById("fpCustomSet").addEventListener("click", setCustom);
    document.getElementById("fpCustomCancel").addEventListener("click", function () { fpCustom.hidden = true; });
    fpCustomSize.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); setCustom(); }
      else if (ev.key === "Escape") fpCustom.hidden = true;
    });
  }
  lpMin.addEventListener("change", function () {
    if (!target) return;
    store("lpMin:" + target.symbol, lpMin.value);
    loadPrints(true);
  });
  document.addEventListener("od:hours", function () {
    fpEndMs = null;
    // Today may have traded in the new hours, or not in them: decide again.
    if (target && isToday()) backToToday();
    else render();
  });
  /** The Trades menu: only when more than one connection holds this
   * symbol's own prints (IBKR's tick-by-tick beside Tradier's, say). */
  function fillSources() {
    if (!sourceField || !sourceSelect) return;
    var list = sources.slice();
    if (drawnSource && list.indexOf(drawnSource) < 0) list.push(drawnSource);
    sourceField.hidden = list.length < 2;
    if (list.length < 2) return;
    var have = Array.prototype.map.call(sourceSelect.options, function (o) { return o.value; }).join(",");
    if (have !== list.join(",")) {
      sourceSelect.textContent = "";
      list.forEach(function (id) { sourceSelect.appendChild(new Option(id, id)); });
    }
    sourceSelect.value = drawnSource;
  }
  if (sourceSelect) sourceSelect.addEventListener("change", function () {
    if (!target) return;
    pickedSource = sourceSelect.value;
    store("ofSource:" + target.symbol, pickedSource);
    fpEndMs = null;
    backToToday();
  });
  shiftInput.addEventListener("change", function () {
    if (target) store("ofShift:" + target.symbol, parseFloat(shiftInput.value) > 0 ? shiftInput.value : "");
    render();
  });
  // Drawn while another tab was showing, it had no width to go by; and the
  // polls skipped while hidden are caught up now.
  document.addEventListener("od:tab-shown", function (ev) {
    if (!(ev && ev.detail && ev.detail.name === "flow" && target) || !tabShown()) return;
    if (loaded) render();
    catchUp();
  });
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () { if (target) render(); }, 150);
  });
})();
