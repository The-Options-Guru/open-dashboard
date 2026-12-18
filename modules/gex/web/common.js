// The GEX tab's shared parts, run before its other scripts (module.toml):
// the state more than one file reads, and the formatters, chart helpers and
// market-hours rules they share. Split out of dashboard.js 2026-10-24, along
// with one file per chart; each is a plain IIFE reading window.ODGex.
//
// `state` is the selection (params), the snapshot on screen and the Sides
// choice (gexMode). dashboard.js writes them; the charts only read them.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;
  var fmtCompact = OpenDashboard.util.fmtCompact;
  var etClock = OpenDashboard.util.etClock;

  var S = {
    params: { symbol: "", root: "", expiration: "" },
    snapshot: null,
    // Option volume and flow GEX moved to the Flow tab (flow/web/volume.js)
    // on 2026-10-13; this tab is dollar gamma by open interest.
    gexMode: "net", // "net" (calls - puts, signed) | "abs" (calls + puts) | "split" (both sides)
    barsLayout: "vertical", // the by-strike chart: "vertical" | "horizontal" (strikes down the side)
    greek: "gex", // the Greek picker: "gex" | "dex" | "vanna" | "charm" (metricConfig)
  };
  var strikeRangeSel = document.getElementById("strikeRange");

  function etPart(parts, type) {
    for (var i = 0; i < parts.length; i++) if (parts[i].type === type) return parts[i].value;
    return "";
  }

  // "Today" is always New York's date, never the viewer's. The server keys
  // snapshots off the ET date and the data provider's expirations are ET
  // calendar dates, so a browser in Tokyo — or any US browser after 8pm ET,
  // once UTC has already rolled over — still has to agree on which day is
  // 0DTE. (This used to derive from toISOString(), i.e. UTC, which silently
  // pointed at tomorrow every evening.)
  //
  // A future's day is its session's (core/sessions.py): it opens at 18:00 ET
  // the evening before, so from 18:00 "today" is tomorrow's date, the day of
  // the 0DTE options trading then.
  function todayET() {
    return etDateOf(Date.now());
  }

  function isFuture() { return (S.params.symbol || "").charAt(0) === "/"; }

  // The ET calendar date of an arbitrary instant. Same rule as todayET, which
  // is now one call to this, so the two can't drift apart.
  function etDateOf(ms) {
    var fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour12: false,
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit",
    });
    var parts = fmt.formatToParts(new Date(ms));
    if (isFuture() && parseInt(etPart(parts, "hour"), 10) % 24 >= 18) {
      parts = fmt.formatToParts(new Date(ms + 12 * 3600 * 1000));   // into tomorrow, ET
    }
    return etPart(parts, "year") + "-" + etPart(parts, "month") + "-" + etPart(parts, "day");
  }

  // Shorter than fmtCompact, for text that has to fit inside a heatmap cell:
  // at most one decimal, and none once the mantissa reaches 10 ("$1.2M",
  // "24M", "61K", "870"). The tier thresholds are 999.5 rather than 1000 so a
  // value that rounds up crosses the tier with it, instead of printing
  // "1000K".
  function fmtCellValue(n, prefix) {
    if (n === null || n === undefined || isNaN(n)) return null;
    var abs = Math.abs(n);
    var sign = n < 0 ? "-" : "";
    var s;
    if (abs >= 999.5e6) s = shortMantissa(abs / 1e9) + "B";
    else if (abs >= 999.5e3) s = shortMantissa(abs / 1e6) + "M";
    else if (abs >= 999.5) s = shortMantissa(abs / 1e3) + "K";
    else s = String(Math.round(abs));
    return sign + (prefix || "") + s;
  }

  function shortMantissa(v) {
    return v >= 9.95 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toFixed(1);
  }

  function fmtNum(n, decimals) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    return n.toLocaleString(undefined, { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  }

  // Strikes aren't whole numbers outside the index products — equities list
  // 2.5-wide increments near the money (and 0.5 on cheaper names), so
  // rounding to integers printed AAPL's 317.5 as "318", a strike that
  // doesn't exist. Show a fractional part only where the strike has one.
  function fmtStrike(v) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    var decimals = Number.isInteger(v) ? 0 : Number.isInteger(v * 10) ? 1 : 2;
    return fmtNum(v, decimals);
  }

  function fmtGamma(n) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    return n.toFixed(5);
  }

  function filteredStrikes(snap) {
    var n = parseInt(strikeRangeSel.value, 10);
    var rows = snap.strikes.slice();
    if (rows.length <= n) return rows;
    rows.sort(function (a, b) { return Math.abs(a.strike - snap.spot) - Math.abs(b.strike - snap.spot); });
    rows = rows.slice(0, n);
    rows.sort(function (a, b) { return a.strike - b.strike; });
    return rows;
  }

  function niceStep(roughStep) {
    var pow = Math.pow(10, Math.floor(Math.log10(roughStep)));
    var candidates = [1, 2, 2.5, 5, 10];
    var best = candidates[0] * pow;
    for (var i = 0; i < candidates.length; i++) {
      var v = candidates[i] * pow;
      if (v >= roughStep) { best = v; break; }
      best = v;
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
    if (up) {
      return [
        "M", x, ",", yBase,
        " L", x, ",", (yEnd + r),
        " Q", x, ",", yEnd, " ", (x + r), ",", yEnd,
        " L", (x + width - r), ",", yEnd,
        " Q", (x + width), ",", yEnd, " ", (x + width), ",", (yEnd + r),
        " L", (x + width), ",", yBase,
        " Z"
      ].join("");
    }
    return [
      "M", x, ",", yBase,
      " L", x, ",", (yEnd - r),
      " Q", x, ",", yEnd, " ", (x + r), ",", yEnd,
      " L", (x + width - r), ",", yEnd,
      " Q", (x + width), ",", yEnd, " ", (x + width), ",", (yEnd - r),
      " L", (x + width), ",", yBase,
      " Z"
    ].join("");
  }

  // barPath turned on its side: a bar from xBase to xEnd, `height` tall from
  // y, rounded at the end away from the base.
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

  /**
   * Shared by the session-trend and IV-skew line charts: break `items` into
   * runs wherever `pick` returns null/undefined/non-finite, and optionally
   * wherever `shouldBreak(prevItem, item)` says two consecutive items are too
   * far apart to connect. A measure going null is the ordinary case for both
   * charts (no gamma flip that reading, a dead 0DTE contract with no IV) and
   * must read as a gap in the line, not get skipped over and quietly joined
   * to whatever comes next — that would draw a move nobody observed.
   */
  function buildLineSegments(items, pick, shouldBreak) {
    var segments = [];
    var cur = [];
    var prevItem = null;
    items.forEach(function (item) {
      var v = pick(item);
      var invalid = v === null || v === undefined || !isFinite(v);
      var gap = !invalid && prevItem && shouldBreak && shouldBreak(prevItem, item);
      if (invalid || gap) {
        if (cur.length) segments.push(cur);
        cur = [];
      }
      if (invalid) { prevItem = null; return; }
      cur.push({ item: item, v: v });
      prevItem = item;
    });
    if (cur.length) segments.push(cur);
    return segments;
  }

  function segmentsToPath(segments, xOf, yOf) {
    return segments
      .map(function (seg) {
        return seg
          .map(function (pt, i) { return (i === 0 ? "M" : "L") + xOf(pt.item) + "," + yOf(pt.v); })
          .join(" ");
      })
      .join(" ");
  }

  /**
   * What the by-strike chart is currently drawing.
   *
   * Per-side accessors are the primitive here and net/total are derived from
   * them — with one deliberate exception. GEX net and total read the stored
   * `gexComputed`/`gexComputedAbs` scalars rather than subtracting/adding the
   * per-side pair. The two are exactly equal (the server computes gexComputed as
   * callGex - putGex, and mergeAcrossExpirations sums both sides independently
   * so the identity survives the "all expirations" merge), but reading what the
   * server already computed keeps these two long-standing views byte-identical
   * to what they rendered before this chart grew a second dimension, and keeps
   * them working against a stored snapshot written before callGexComputed existed.
   * Split mode is the only view that *needs* the per-side fields, and a stale
   * snapshot lacking them renders it flat for the one refresh cycle it takes to
   * be rewritten.
   *
   * It once had volume and flow GEX beside it; they are the Flow tab's now
   * (flow/web/volume.js).
   */
  //
  // DEX, vanna and charm (core/gex.py) take the same shape, picked with the
  // Greek picker (S.greek) or named. getPut is what split mode draws
  // downward, putShown what the put side is called in words: GEX's put side
  // is a magnitude; DEX's put delta is negative, drawn down as its size;
  // vanna's and charm's put side counts against net (calls minus puts), so
  // drawing it negated shows what it adds. pointNet/pointAbs read the
  // heatmap's points; `unit` says what a dollar of each measures. A snapshot
  // stored before DEX, vanna and charm has none: total() gives null.
  function metricConfig(key) {
    key = key || S.greek;
    if (EXPOSURES[key]) return EXPOSURES[key];
    return {
      key: "gex",
      name: "GEX",
      noun: "GEX",
      unit: "per 1% move",
      prefix: "$",
      callLabel: "Call γ ($)",
      putLabel: "Put γ ($)",
      getCall: function (r) { return r.callGexComputed || 0; },
      getPut: function (r) { return r.putGexComputed || 0; },
      putShown: function (r) { return r.putGexComputed || 0; },
      getNet: function (r) { return r.gexComputed; },
      getAbs: function (r) { return r.gexComputedAbs; },
      pointNet: function (p) { return p.gex; },
      pointAbs: function (p) { return p.gexAbs; },
      total: function (snap) {
        if (S.gexMode === "abs") return snap.totalGexComputedAbs;
        if (S.gexMode === "net") return snap.totalGexComputed;
        // Split needs per-side totals, which the payload doesn't carry — but
        // they fall straight out of the two it does: total = c + p and
        // net = c - p, so c = (total + net)/2 and p = (total - net)/2. Exact,
        // not an approximation, and it inherits the pre-trim property of both
        // (the server sums them before the strike window is applied), which a
        // client-side sum over snap.strikes would not.
        var a = snap.totalGexComputedAbs, n = snap.totalGexComputed;
        if (a === null || a === undefined || n === null || n === undefined) return null;
        return { call: (a + n) / 2, put: (a - n) / 2 };
      },
    };
  }

  function exposure(key, name, unit, greekSymbol, putDrawn) {
    var cap = key.charAt(0).toUpperCase() + key.slice(1);
    return {
      key: key,
      name: name,
      noun: name,
      unit: unit,
      prefix: "$",
      callLabel: "Call " + greekSymbol + " ($)",
      putLabel: "Put " + greekSymbol + " ($)",
      getCall: function (r) { return r["call" + cap] || 0; },
      getPut: function (r) { return putDrawn(r["put" + cap] || 0); },
      putShown: function (r) { return r["put" + cap] || 0; },
      getNet: function (r) { return r[key] || 0; },
      getAbs: function (r) { return r[key + "Abs"] || 0; },
      pointNet: function (p) { return p[key] || 0; },
      pointAbs: function (p) { return p[key + "Abs"] || 0; },
      total: function (snap) {
        var e = snap.exposures && snap.exposures[key];
        if (!e) return null;
        if (S.gexMode === "abs") return e.abs;
        if (S.gexMode === "net") return e.net;
        return { call: e.call, put: e.put };
      },
    };
  }
  var EXPOSURES = {
    dex: exposure("dex", "DEX", "dollars of delta", "Δ", function (v) { return -v; }),
    vanna: exposure("vanna", "Vanna", "delta per IV point", "vanna", function (v) { return v; }),
    charm: exposure("charm", "Charm", "delta per day", "charm", function (v) { return v; }),
  };

  /** The signed value for one bar, in the combined (non-split) modes. */
  function gexValue(row) {
    var cfg = metricConfig();
    return S.gexMode === "abs" ? cfg.getAbs(row) : cfg.getNet(row);
  }

  /** Gap between the pointer and the tooltip, on whichever side it lands. */
  var TOOLTIP_GAP = 14;

  /**
   * Place a tooltip beside the pointer and **keep it inside its own card**.
   *
   * The original version was pointer + 14px, down and to the right, always — so
   * anything hovered near a chart's right edge put the box outside the visible
   * area. On the price chart that is the newest candles, which are the ones
   * people actually hover; all three charts (price, by-strike, heatmap) share
   * this one function, which is why all three had it.
   *
   * **Flip first, clamp second, and the order matters.** Sliding the box left
   * along the edge would park it on top of the candle or cell it describes,
   * hiding the thing being inspected. Flipping to the other side of the cursor
   * keeps the shape visible. Clamping is only the fallback for a tooltip too
   * wide to fit on either side — a narrow phone, or a long strike row — where
   * covering something is unavoidable and staying on screen wins.
   *
   * The card is the boundary rather than the viewport because the tooltip is
   * `position: absolute` inside `.chart-card` (`position: relative` in app.css),
   * and because on a wide screen the chat panel sits immediately to the right of
   * that edge — escaping the card means landing on top of the chat.
   *
   * Every measurement is read **before** any style is written. `pointermove`
   * fires this continuously over a chart carrying ~1,600 SVG shapes, and
   * interleaving a read after a write would force a synchronous reflow on each
   * one.
   */
  function positionTooltipEl(tooltipEl, ev) {
    var card = tooltipEl.parentNode.getBoundingClientRect();
    var w = tooltipEl.offsetWidth;
    var h = tooltipEl.offsetHeight;
    var px = ev.clientX - card.left;
    var py = ev.clientY - card.top;

    var x = px + TOOLTIP_GAP;
    if (x + w > card.width) x = px - TOOLTIP_GAP - w;
    if (x < 0) x = Math.max(0, Math.min(px + TOOLTIP_GAP, card.width - w));

    var y = py + TOOLTIP_GAP;
    if (y + h > card.height) y = py - TOOLTIP_GAP - h;
    if (y < 0) y = Math.max(0, Math.min(py + TOOLTIP_GAP, card.height - h));

    tooltipEl.style.left = x + "px";
    tooltipEl.style.top = y + "px";
  }

  function qs(params) {
    return "symbol=" + encodeURIComponent(params.symbol) +
      "&root=" + encodeURIComponent(params.root) +
      "&expiration=" + encodeURIComponent(params.expiration);
  }

  // Any time on a weekday, and Sunday evening (core/sessions.py). Resolved in ET explicitly rather than from the
  // browser clock, since viewers aren't necessarily in New York.
  //
  // This gates WHETHER THE AUTO-REFRESH TIMER FIRES — not what counts as
  // stale. That distinction matters: an earlier version gated isStalled()
  // itself, which meant a snapshot could be hours old and still be reported
  // fresh, so nothing could refresh it even on demand. Here staleness stays
  // honest at all hours and only the automatic polling stops, so the Refresh
  // button still works after the bell.
  function isMarketHoursET() {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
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

  // Age is the ONLY thing that decides whether we pull fresh data. Every
  // selection takes the same path — there is deliberately no special case for
  // the default symbol/expiration and no market-hours gate.
  //
  // The old split did have both, and each caused a bug. The default view
  // (SPX/SPXW/today) read the store and trusted the cron to keep it warm, but the
  // staleness check was market-hours-gated, so after the bell it refused to
  // refresh at all and rendered whatever the store last held — 315 minutes old on a
  // pre-market 0DTE, while changing expiration and coming back appeared to
  // "fix" it. Meanwhile every non-default selection did the opposite: it
  // force-refreshed on every 30s poll with no age check whatsoever, burning
  // 12 upstream calls a cycle even when the stored copy was seconds old.
  //
  // One rule replaces both. Note this is a pull, not a write, whenever the
  // snapshot is already fresh: the store is only written when a refresh actually
  // fires, so writes now track real usage instead of running on a timer.
  // 1 min since 2026-10-16. It was 5 min to limit writes when the store was
  // in the cloud; locally the only cost is the data provider's rate limit
  // (one chain call per expiration shown, so "All" costs the most). The
  // session trend still keeps a reading every 5 minutes (server/gex_refresh.py).
  var STALE_SNAPSHOT_MS = 60000;
  // The age tile warns only well past that: a refresh of every expiration
  // can take a while, and a reading a little over a minute old is normal.
  var STALE_WARNING_MS = 3 * STALE_SNAPSHOT_MS;
  function isStalled(snap, limitMs) {
    var asOf = snap && snap.asOf ? new Date(snap.asOf).getTime() : 0;
    if (!asOf) return true;
    // Negative age means the viewer's clock trails the server's; treat that
    // as fresh rather than refreshing on every poll forever.
    var age = Date.now() - asOf;
    return age >= 0 && age > (limitMs || STALE_SNAPSHOT_MS);
  }

  window.ODGex = {
    state: S,
    etPart: etPart,
    todayET: todayET,
    isFuture: isFuture,
    etDateOf: etDateOf,
    etClock: etClock,
    fmtCompact: fmtCompact,
    fmtCellValue: fmtCellValue,
    fmtNum: fmtNum,
    fmtStrike: fmtStrike,
    fmtGamma: fmtGamma,
    el: el,
    filteredStrikes: filteredStrikes,
    niceStep: niceStep,
    barPath: barPath,
    hBarPath: hBarPath,
    svgEl: svgEl,
    buildLineSegments: buildLineSegments,
    segmentsToPath: segmentsToPath,
    metricConfig: metricConfig,
    gexValue: gexValue,
    positionTooltipEl: positionTooltipEl,
    qs: qs,
    isMarketHoursET: isMarketHoursET,
    STALE_SNAPSHOT_MS: STALE_SNAPSHOT_MS,
    STALE_WARNING_MS: STALE_WARNING_MS,
    isStalled: isStalled,
  };
})();
