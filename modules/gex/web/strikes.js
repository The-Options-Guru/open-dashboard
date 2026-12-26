// The GEX tab's stat tiles, by-strike chart and strike table: what is drawn
// from the snapshot's strikes in the Sides choice (net, total or split).

(function () {
  "use strict";

  var G = window.ODGex, S = G.state;
  var todayET = G.todayET,
      fmtCompact = G.fmtCompact,
      fmtNum = G.fmtNum,
      fmtStrike = G.fmtStrike,
      fmtGamma = G.fmtGamma,
      el = G.el,
      filteredStrikes = G.filteredStrikes,
      niceStep = G.niceStep,
      barPath = G.barPath,
      hBarPath = G.hBarPath,
      svgEl = G.svgEl,
      metricConfig = G.metricConfig,
      gexValue = G.gexValue,
      positionTooltipEl = G.positionTooltipEl,
      isMarketHoursET = G.isMarketHoursET,
      STALE_WARNING_MS = G.STALE_WARNING_MS,
      isStalled = G.isStalled;

  var statRow = document.getElementById("statRow");
  var legend = document.getElementById("legend");
  var gexCompHeader = document.getElementById("gexCompHeader");
  var svg = document.getElementById("chart");
  var tooltip = document.getElementById("tooltip");
  var tbody = document.getElementById("dataTableBody");

  function renderStats(snap) {
    statRow.innerHTML = "";

    var asOf = new Date(snap.asOf);
    var ageMin = Math.max(0, Math.round((Date.now() - asOf.getTime()) / 60000));

    function tile(label, value, deltaText) {
      var t = el("div", "stat-tile");
      t.appendChild(el("div", "label", label));
      t.appendChild(el("div", "value", value));
      if (deltaText) t.appendChild(el("div", "delta", deltaText));
      statRow.appendChild(t);
      return t;
    }

    var spotDelta =
      snap.quoteSpot !== undefined && snap.quoteSpot !== null
        ? Math.abs(snap.quoteSpot - snap.spot)
        : 0;
    var spotTile = tile(
      "Spot (parity-implied)",
      fmtNum(snap.spot, 2),
      snap.quoteSpot !== undefined && snap.quoteSpot !== null
        ? snap.underlying + " quote: " + fmtNum(snap.quoteSpot, 2) + (spotDelta > 1 ? " (diverges)" : "")
        : undefined
    );
    // The change on the day: parity spot against the last close, which a
    // snapshot stored before prevClose was kept doesn't have.
    if (snap.prevClose && snap.spot) {
      var chg = snap.spot - snap.prevClose, pct = chg / snap.prevClose * 100;
      var sign = chg > 0 ? "+" : chg < 0 ? "−" : "";
      spotTile.querySelector(".value").appendChild(el("span", "chg " + (chg > 0 ? "up" : chg < 0 ? "down" : ""),
        sign + fmtNum(Math.abs(pct), 2) + "%"));
      spotTile.title = sign + fmtNum(Math.abs(chg), 2) + " from the last close, " + fmtNum(snap.prevClose, 2);
    }
    // GEX, DEX, vanna and charm, whichever the Greek picker shows, each in
    // the Sides mode (net, total or split).
    ["gex", "dex", "vanna", "charm"].forEach(function (key) {
      var cfg = metricConfig(key);
      var t = cfg.total(snap);
      var unit = key === "gex" ? undefined : cfg.unit;
      var shown;
      if (typeof t === "object" && t !== null) {
        shown = tile(
          cfg.noun + " (split)",
          fmtCompact(t.call, { prefix: "$" }) + " / " + fmtCompact(t.put, { prefix: "$" }),
          "calls / puts" + (unit ? " · " + unit : "")
        );
      } else {
        shown = tile(
          (S.gexMode === "abs" ? "Total " : "Net ") + cfg.noun,
          t === null || t === undefined ? "n/a" : fmtCompact(t, { prefix: "$", forceSign: S.gexMode !== "abs" }),
          unit
        );
      }
      if (t !== null && t !== undefined) addVolume(shown, key, snap);
    });
    tile("Gamma flip", snap.gammaFlip !== null ? fmtNum(snap.gammaFlip, 1) : "none in range",
      "nearest strike sign change");
    // Older snapshots (stored history, remote data) have no zeroGamma.
    if (snap.zeroGamma !== undefined) {
      tile("Zero gamma", snap.zeroGamma !== null ? fmtNum(snap.zeroGamma, 1) : "none within ±10%",
        "whole chain net GEX = 0");
    }
    tile("Call wall", snap.callWall !== null ? fmtStrike(snap.callWall) : "n/a", "largest call γ ≥ spot");
    tile("Put wall", snap.putWall !== null ? fmtStrike(snap.putWall) : "n/a", "largest put γ ≤ spot");
    // Older snapshots have no topVolume.
    if (snap.topVolume) {
      // One scale for both, so a call bar and a put bar compare.
      var most = Math.max.apply(null, snap.topVolume.call.concat(snap.topVolume.put)
        .map(function (r) { return r.volume; }).concat(1));
      statRow.appendChild(topVolumeTile("call", snap.topVolume.call, most));
      statRow.appendChild(topVolumeTile("put", snap.topVolume.put, most));
    }
    renderMoves(snap.moves || {}, tile);
    var ageDelta =
      snap.expiration === "ALL"
        ? (snap.expirationsIncluded || []).length + " expirations"
        : snap.expiration + " expiry" + (snap.expiration === todayET() ? " (0DTE)" : "");
    var ageTile = tile("Snapshot age", ageMin + " min" + (ageMin === 1 ? "" : "s"), ageDelta);
    // Past the refresh age while the market is open, it should have been
    // rebuilt by now: say so, rather than leave a quietly climbing number.
    if (isMarketHoursET() && isStalled(snap, STALE_WARNING_MS)) {
      ageTile.classList.add("stale");
      ageTile.title = "Older than " + STALE_WARNING_MS / 60000 + " minutes during market hours: refreshes are failing";
    }
  }

  // The five busiest strikes of one side: strike, a bar, contracts traded.
  // Small type (.tv-row in app.css), about as tall as the GEX tile.
  function topVolumeTile(side, rows, most) {
    var t = el("div", "stat-tile top-volume " + side);
    t.appendChild(el("div", "label", "Top " + side + " volume"));
    rows.forEach(function (r) {
      var line = el("div", "tv-row");
      line.title = fmtStrike(r.strike) + " " + side + ": " + fmtNum(r.volume, 0) + " contracts traded this session";
      line.appendChild(el("span", "tv-strike", fmtStrike(r.strike)));
      var track = el("span", "tv-track"), bar = el("span", "tv-bar");
      bar.style.width = (r.volume / most * 100).toFixed(1) + "%";
      track.appendChild(bar);
      line.appendChild(track);
      line.appendChild(el("span", "tv-count", fmtCompact(r.volume)));
      t.appendChild(line);
    });
    if (!rows.length) t.appendChild(el("div", "delta", "none traded"));
    return t;
  }

  // A tile's two figures, "+$1.62B OI" and under it "+$1.02B vol": the same
  // total weighted by open interest and by the session's volume, in the same
  // Sides mode. Data from an older version (stored history, another
  // computer) lacks some volume totals: OI alone then.
  function addVolume(t, key, snap) {
    var value = t.children[1];
    value.appendChild(el("span", "chg", "OI"));
    var v = volumeTotals(key, snap);
    if (!v) return;
    var money = { prefix: "$" };
    var vol = el("div", null, S.gexMode === "abs" ? fmtCompact(v.abs, money)
      : S.gexMode === "split" ? fmtCompact(v.call, money) + " / " + fmtCompact(v.put, money)
      : fmtCompact(v.net, { prefix: "$", forceSign: true }));
    vol.appendChild(el("span", "chg", "vol"));
    value.appendChild(vol);
    var greek = { gex: "gamma", dex: "delta" }[key] || key;
    t.title = "OI: " + greek + " × open interest. Vol: " + greek + " × contracts traded this session, " +
      "which shows where activity is, not who holds what.";
  }

  function volumeTotals(key, snap) {
    if (key !== "gex") return (snap.exposuresVolume && snap.exposuresVolume[key]) || null;
    var n = snap.totalGexVolume, a = snap.totalGexVolumeAbs;
    if (n === null || n === undefined || a === null || a === undefined) return null;
    return { net: n, abs: a, call: (a + n) / 2, put: (a - n) / 2 };
  }

  // The ATM straddle and IV of the selected expiration (the nearest with
  // All expirations), and the daily and weekly moves, each from its own
  // expiration (core/moves.py). A snapshot stored before these has none.
  function renderMoves(moves, tile) {
    var today = todayET();
    function exp(m) { return m.expiration + (m.expiration === today ? " (0DTE)" : ""); }
    function pm(x) { return x === null || x === undefined ? "n/a" : "±" + fmtNum(x, 2); }
    var atm = moves.atm;
    tile("ATM straddle", atm ? fmtNum(atm.straddle, 2) : "n/a",
         atm ? fmtStrike(atm.strike) + " · " + exp(atm) : undefined);
    tile("ATM IV", atm && atm.iv ? fmtNum(atm.iv * 100, 1) + "%" : "n/a", atm ? exp(atm) : undefined);
    [["Expected daily move", moves.daily], ["Expected weekly move", moves.weekly]].forEach(function (d) {
      var m = d[1];
      var t = tile(d[0], m ? pm(m.ivMove) : "n/a", m ? "IV / straddle · " + exp(m) : undefined);
      if (m) {
        // The straddle's smaller beside it, as spot's change is: both at
        // full size wrap in a tile.
        t.querySelector(".value").appendChild(el("span", "chg", "/ " + pm(m.straddle)));
        t.title = "IV move: spot × ATM IV × √time to expiry, about 68% of outcomes. " +
          "Straddle move: the " + fmtStrike(m.strike) + " straddle's price, its break-evens." +
          (m.ivMove ? " IV range " + fmtNum(m.spot - m.ivMove, 2) + " – " + fmtNum(m.spot + m.ivMove, 2) + "." : "");
      }
    });
  }

  /** Title for the chart. */
  function metricTitle(key) {
    var cfg = metricConfig(key);
    var shape = S.gexMode === "abs" ? "Total" : S.gexMode === "split" ? "Split" : "Net";
    return shape + " " + cfg.noun + " by strike" + (cfg.key === "gex" ? "" : " (" + cfg.unit + ")");
  }

  function renderLegend() {
    var cfg = metricConfig();
    function item(color, text) {
      return '<span class="item"><span class="swatch" style="background:' + color + '"></span>' + text + "</span>";
    }
    if (S.gexMode === "split" && (cfg.key === "vanna" || cfg.key === "charm")) {
      // Either side can be negative; the put side is drawn as it counts in
      // net (calls minus puts).
      legend.innerHTML = item("var(--pos)", "Call side") + item("var(--neg)", "Put side, sign flipped as in net");
    } else if (S.gexMode === "split") {
      legend.innerHTML = S.barsLayout === "horizontal"
        ? item("var(--pos)", "Calls (right)") + item("var(--neg)", "Puts (left)")
        : item("var(--pos)", "Calls (up)") + item("var(--neg)", "Puts (down)");
    } else if (S.gexMode === "abs") {
      legend.innerHTML = item("var(--pos)", cfg.name + " total (calls + puts)");
    } else if (cfg.key === "vanna" || cfg.key === "charm") {
      // Both sides can go either way, so neither "dominates" a bar.
      legend.innerHTML = item("var(--pos)", "Positive (calls − puts)") + item("var(--neg)", "Negative");
    } else {
      // Deliberately describes which side is larger rather than calling it
      // positive/negative. For GEX the sign is a convention — it assumes
      // dealers are long calls and short puts — and open interest doesn't
      // reveal who holds which side, so the old "Positive GEX (calls)" label
      // asserted more than the data supports. It was also inaccurate about
      // the quantity: a bar here is call gamma minus put gamma, not "calls".
      legend.innerHTML =
        item("var(--pos)", "Call-side dominant") + item("var(--neg)", "Put-side dominant");
    }
  }

  // The switchable chart, and the quad's four (one greek each), drawn by the
  // same code: a chart is {svg, tooltip, key, W, H}, key null for the Greek
  // picker's. The quad's are drawn smaller in viewBox units, so their text
  // stays legible at half the width.
  var main = { svg: svg, tooltip: tooltip, key: null, W: 960, H: 420 };
  var quad = ["gex", "dex", "vanna", "charm"].map(function (key) {
    var cap = key.charAt(0).toUpperCase() + key.slice(1);
    return { svg: document.getElementById("quad" + cap), tooltip: document.getElementById("quad" + cap + "Tooltip"),
             title: document.getElementById("quad" + cap + "Title"), key: key, W: 600, H: 360 };
  }).filter(function (c) { return c.svg && c.tooltip; });   // a cached panel.html without the quad

  function renderChart(snap) {
    draw(snap, main);
    quad.forEach(function (c) {
      if (c.title) c.title.textContent = metricTitle(c.key);
      draw(snap, c);
    });
  }

  function valueOf(cfg, r) { return S.gexMode === "abs" ? cfg.getAbs(r) : cfg.getNet(r); }

  function draw(snap, ctx) {
    var svg = ctx.svg;
    var rows = filteredStrikes(snap);
    svg.innerHTML = "";
    if (rows.length === 0) return;

    var cfg = metricConfig(ctx.key);
    var isAbs = S.gexMode === "abs";
    var isSplit = S.gexMode === "split";
    var W = ctx.W, H = ctx.H;
    // Extra top/bottom margin (vs. the plain bar chart's 16/32) makes room
    // for two stacked marker labels on each side without colliding with
    // the x-axis strike labels.
    var padL = 56, padR = 16, padT = 32, padB = 46;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    var maxVal = 0;
    rows.forEach(function (r) {
      if (isSplit) {
        // Both sides share one scale, so the two halves stay comparable by
        // height. Scaling each independently would make a 2k-lot put look the
        // same size as a 200k-lot call.
        maxVal = Math.max(maxVal, Math.abs(cfg.getCall(r)), Math.abs(cfg.getPut(r)));
      } else {
        maxVal = Math.max(maxVal, Math.abs(valueOf(cfg, r)));
      }
    });
    if (maxVal === 0) maxVal = 1;
    maxVal *= 1.15;

    if (S.barsLayout === "horizontal") { renderChartHorizontal(snap, rows, cfg, maxVal, ctx); return; }
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);

    // Net is signed (diverging around zero); total is unsigned (baseline at
    // the bottom, grows up only) — different domain shape, not just different
    // data. Split shares net's diverging geometry but means something else by
    // it: an up bar is the call side's own magnitude rather than a difference,
    // and the distance between the two bar ends is what net mode draws as one.
    var yZero = isAbs ? padT + plotH : padT + plotH / 2;
    var yScale = isAbs ? plotH : plotH / 2;
    function yOf(v) { return yZero - (v / maxVal) * yScale; }

    var n = rows.length;
    var band = plotW / n;
    var barW = Math.max(1, Math.min(24, band - 2));
    function xOf(i) { return padL + i * band + (band - barW) / 2; }
    function xCenter(i) { return padL + i * band + band / 2; }

    // gridlines + y ticks
    var step = niceStep(maxVal / 3);
    var gridVals = [];
    for (var v = 0; v <= maxVal; v += step) { gridVals.push(v); if (v > 0 && !isAbs) gridVals.push(-v); }
    gridVals.forEach(function (gv) {
      var gy = yOf(gv);
      svg.appendChild(svgEl("line", { class: "gridline", x1: padL, x2: W - padR, y1: gy, y2: gy }));
      var label = svgEl("text", { class: "tick-label", x: padL - 8, y: gy + 3, "text-anchor": "end" });
      // Split draws two positive quantities in opposite directions, so a
      // "-$400M" tick below the axis would misreport put gamma as negative.
      // The axis shows magnitudes and the legend carries the direction.
      label.textContent = isSplit
        ? fmtCompact(Math.abs(gv), { prefix: cfg.prefix })
        : fmtCompact(gv, { prefix: cfg.prefix, forceSign: gv !== 0 && !isAbs });
      svg.appendChild(label);
    });

    // baseline
    svg.appendChild(svgEl("line", { class: "axis-line", x1: padL, x2: W - padR, y1: yZero, y2: yZero }));

    // bars
    function addBar(r, x, width, value, color) {
      var path = svgEl("path", {
        class: "bar",
        d: barPath(x, width, yZero, yOf(value), 4),
        fill: color,
      });
      bindBar(path, r, ctx);
    }

    rows.forEach(function (r, i) {
      if (isSplit) {
        // One band per strike still, with the call drawn up from the axis and
        // the put drawn down — not two side-by-side bars in the same band.
        // Sharing the x centre is what lets the pair be read as one strike's
        // two sides, and it keeps the marker lines (spot, walls) landing on the
        // same x they do in every other mode.
        addBar(r, xOf(i), barW, cfg.getCall(r), "var(--pos)");
        addBar(r, xOf(i), barW, -cfg.getPut(r), "var(--neg)");
        return;
      }
      var val = valueOf(cfg, r);
      addBar(r, xOf(i), barW, val, isAbs ? "var(--pos)" : val >= 0 ? "var(--pos)" : "var(--neg)");
    });


    // x-axis strike labels (sparse)
    var labelEvery = Math.max(1, Math.ceil(n / 12));
    rows.forEach(function (r, i) {
      if (i % labelEvery !== 0) return;
      var label = svgEl("text", { class: "tick-label", x: xCenter(i), y: H - padB + 14, "text-anchor": "middle" });
      label.textContent = fmtStrike(r.strike);
      svg.appendChild(label);
    });

    // spot / gamma flip / call wall / put wall markers
    if (rows.length > 0) {
      var lo = rows[0].strike, hi = rows[rows.length - 1].strike;

      // The bars sit on a categorical axis — one equally sized band per
      // strike, regardless of the gap between strikes — so a price has to be
      // placed between its neighbouring strikes and interpolated in that same
      // index space. Spreading it linearly across the strike *range* instead
      // only lines up when strikes are evenly spaced: SPX (uniform 5s) looked
      // fine, but AAPL runs 2.5 wide near the money and far wider in the
      // wings, which put the call-wall line ~3.6 bars off the strike it names.
      function xOfStrike(value) {
        if (value <= rows[0].strike) return xCenter(0);
        if (value >= rows[n - 1].strike) return xCenter(n - 1);
        for (var i = 1; i < n; i++) {
          if (rows[i].strike >= value) {
            var prev = rows[i - 1].strike, cur = rows[i].strike;
            var t = cur === prev ? 0 : (value - prev) / (cur - prev);
            return xCenter(i - 1) + t * (xCenter(i) - xCenter(i - 1));
          }
        }
        return xCenter(n - 1);
      }

      function verticalMarker(value, color, label, labelY) {
        if (value === null || value === undefined || value < lo || value > hi) return;
        var x = xOfStrike(value);
        svg.appendChild(svgEl("line", { class: "marker-line", x1: x, x2: x, y1: padT, y2: H - padB, stroke: color }));
        var mLabel = svgEl("text", { class: "marker-label", x: x, y: labelY, "text-anchor": "middle", fill: color });
        mLabel.textContent = label;
        svg.appendChild(mLabel);
      }
      verticalMarker(snap.spot, "var(--text-secondary)", "Spot", 12);
      verticalMarker(snap.callWall, "var(--pos)", "Call wall", 26);
      // x-axis strike labels sit at H - padB + 14 — the flip/wall labels
      // start below that so neither collides with the tick text.
      verticalMarker(snap.gammaFlip, "var(--good)", "Flip", H - padB + 28);
      verticalMarker(snap.putWall, "var(--neg)", "Put wall", H - padB + 42);
    }
  }

  function bindBar(path, r, ctx) {
    path.setAttribute("tabindex", "0");
    path.addEventListener("pointerenter", function (ev) { showTooltip(ev, r, path, ctx); });
    path.addEventListener("pointermove", function (ev) { positionTooltip(ev); });
    path.addEventListener("pointerleave", hideTooltip);
    path.addEventListener("focus", function (ev) { showTooltip(ev, r, path, ctx); });
    path.addEventListener("blur", hideTooltip);
    ctx.svg.appendChild(path);
  }

  // The same chart on its side: strikes down the left, highest at the top as
  // on a ladder, and the value along the bottom. It grows taller with the
  // strike count rather than squeezing the bars, up to a cap (All).
  function renderChartHorizontal(snap, rows, cfg, maxVal, ctx) {
    var svg = ctx.svg;
    var isAbs = S.gexMode === "abs";
    var isSplit = S.gexMode === "split";
    var n = rows.length;
    var W = ctx.W;
    // padR holds the marker labels, at the right end of their lines.
    var padL = 56, padR = 72, padT = 8, padB = 24;
    var plotW = W - padL - padR;
    var plotH = Math.max(200, n * Math.max(3, Math.min(16, 960 / n)));
    var band = plotH / n;
    var H = padT + plotH + padB;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);

    var xZero = isAbs ? padL : padL + plotW / 2;
    var xScale = isAbs ? plotW : plotW / 2;
    function xOf(v) { return xZero + (v / maxVal) * xScale; }
    var barH = Math.max(1, Math.min(14, band - 2));
    // Row 0 is the lowest strike, drawn at the bottom.
    function yTop(i) { return padT + (n - 1 - i) * band + (band - barH) / 2; }
    function yCenter(i) { return padT + (n - 1 - i) * band + band / 2; }

    var step = niceStep(maxVal / 3);
    var gridVals = [];
    for (var v = 0; v <= maxVal; v += step) { gridVals.push(v); if (v > 0 && !isAbs) gridVals.push(-v); }
    gridVals.forEach(function (gv) {
      var gx = xOf(gv);
      svg.appendChild(svgEl("line", { class: "gridline", x1: gx, x2: gx, y1: padT, y2: padT + plotH }));
      var label = svgEl("text", { class: "tick-label", x: gx, y: H - padB + 14, "text-anchor": "middle" });
      // Magnitudes in split, as in the vertical chart: the legend carries direction.
      label.textContent = isSplit
        ? fmtCompact(Math.abs(gv), { prefix: cfg.prefix })
        : fmtCompact(gv, { prefix: cfg.prefix, forceSign: gv !== 0 && !isAbs });
      svg.appendChild(label);
    });
    svg.appendChild(svgEl("line", { class: "axis-line", x1: xZero, x2: xZero, y1: padT, y2: padT + plotH }));

    function addBar(r, i, value, color) {
      bindBar(svgEl("path", { class: "bar", d: hBarPath(yTop(i), barH, xZero, xOf(value), 4), fill: color }), r, ctx);
    }
    rows.forEach(function (r, i) {
      if (isSplit) {
        addBar(r, i, cfg.getCall(r), "var(--pos)");
        addBar(r, i, -cfg.getPut(r), "var(--neg)");
        return;
      }
      var val = valueOf(cfg, r);
      addBar(r, i, val, isAbs ? "var(--pos)" : val >= 0 ? "var(--pos)" : "var(--neg)");
    });

    var labelEvery = Math.max(1, Math.ceil(14 / band));
    rows.forEach(function (r, i) {
      if (i % labelEvery !== 0) return;
      var label = svgEl("text", { class: "tick-label", x: padL - 8, y: yCenter(i) + 3, "text-anchor": "end" });
      label.textContent = fmtStrike(r.strike);
      svg.appendChild(label);
    });

    // Placed between neighbouring strikes' rows, as xOfStrike does in the
    // vertical chart and for the same reason: the strike axis is categorical.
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
      { value: snap.spot, color: "var(--text-secondary)", text: "Spot" },
      { value: snap.callWall, color: "var(--pos)", text: "Call wall" },
      { value: snap.gammaFlip, color: "var(--good)", text: "Flip" },
      { value: snap.putWall, color: "var(--neg)", text: "Put wall" },
    ].filter(function (m) {
      return m.value !== null && m.value !== undefined && m.value >= lo && m.value <= hi;
    });
    marks.forEach(function (m) { m.y = yOfStrike(m.value); m.labelY = m.y; });
    // Spot and the flip are often a strike apart: push labels down, top to
    // bottom, so none overlap.
    marks.slice().sort(function (a, b) { return a.y - b.y; }).forEach(function (m, k, sorted) {
      if (k > 0 && m.labelY < sorted[k - 1].labelY + 12) m.labelY = sorted[k - 1].labelY + 12;
    });
    marks.forEach(function (m) {
      svg.appendChild(svgEl("line", { class: "marker-line", x1: padL, x2: W - padR, y1: m.y, y2: m.y, stroke: m.color }));
      var label = svgEl("text", { class: "marker-label", x: W - padR + 6, y: m.labelY + 3, "text-anchor": "start", fill: m.color });
      label.textContent = m.text;
      svg.appendChild(label);
    });
  }

  var hoveredBar = null;
  var shownTip = null;   // the hover box of the chart under the pointer
  function showTooltip(ev, row, barEl, ctx) {
    var tooltip = ctx.tooltip;
    if (shownTip && shownTip !== tooltip) shownTip.classList.remove("visible");
    shownTip = tooltip;
    if (hoveredBar) hoveredBar.classList.remove("hovered");
    hoveredBar = barEl;
    barEl.classList.add("hovered");

    tooltip.innerHTML = "";
    var strong = el("div", "row");
    strong.appendChild(el("span", "strong", "Strike " + fmtStrike(row.strike)));
    tooltip.appendChild(strong);

    function row2(labelText, valueText, dotColor) {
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
      tooltip.appendChild(r);
    }

    var cfg = metricConfig(ctx.key);
    if (S.gexMode === "split") {
      row2(cfg.callLabel, fmtCompact(cfg.getCall(row), { prefix: cfg.prefix }), "var(--pos)");
      row2(cfg.putLabel, fmtCompact(cfg.putShown(row), { prefix: cfg.prefix }), "var(--neg)");
      // The quantity the other two modes draw, kept visible here so switching
      // modes isn't the only way to see it.
      row2(cfg.key === "dex" ? "Net (calls + puts)" : "Net (calls − puts)",
           fmtCompact(cfg.getNet(row), { prefix: cfg.prefix, forceSign: true }));
    } else {
      var gv = valueOf(cfg, row);
      row2(
        cfg.name + " (" + (S.gexMode === "abs" ? "total" : "net") + ")",
        fmtCompact(gv, { prefix: cfg.prefix, forceSign: S.gexMode !== "abs" }),
        S.gexMode === "abs" ? "var(--pos)" : gv >= 0 ? "var(--pos)" : "var(--neg)"
      );
    }
    row2("Call OI", fmtNum(row.callOi, 0));
    row2("Put OI", fmtNum(row.putOi, 0));

    tooltip.classList.add("visible");
    positionTooltip(ev);
  }

  function positionTooltip(ev) {
    if (shownTip) positionTooltipEl(shownTip, ev);
  }

  function hideTooltip() {
    if (shownTip) shownTip.classList.remove("visible");
    if (hoveredBar) { hoveredBar.classList.remove("hovered"); hoveredBar = null; }
  }

  function renderTable(snap) {
    var rows = filteredStrikes(snap);
    var cfg = metricConfig();
    gexCompHeader.textContent =
      S.gexMode === "split" ? cfg.name + " C/P" : cfg.name + (S.gexMode === "abs" ? " total" : " net");
    tbody.innerHTML = "";
    rows.forEach(function (r) {
      var tr = document.createElement("tr");
      function td(text, cls) {
        var d = document.createElement("td");
        if (cls) d.className = cls;
        d.textContent = text;
        tr.appendChild(d);
      }
      td(fmtStrike(r.strike));
      td(fmtNum(r.callOi, 0));
      td(fmtNum(r.putOi, 0));
      td(fmtGamma(r.callGammaComputed));
      td(fmtGamma(r.putGammaComputed));
      td(
        S.gexMode === "split"
          ? fmtCompact(cfg.getCall(r), { prefix: cfg.prefix }) + " / " + fmtCompact(cfg.putShown(r), { prefix: cfg.prefix })
          : fmtCompact(gexValue(r), { prefix: cfg.prefix, forceSign: S.gexMode !== "abs" })
      );
      tbody.appendChild(tr);
    });
  }

  G.renderStats = renderStats;
  G.metricTitle = metricTitle;
  G.renderLegend = renderLegend;
  G.renderChart = renderChart;
  G.renderTable = renderTable;
})();
