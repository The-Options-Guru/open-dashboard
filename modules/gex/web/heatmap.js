// The GEX tab's heatmap: GEX or open interest, strikes x expirations.

(function () {
  "use strict";

  var G = window.ODGex, S = G.state;
  var todayET = G.todayET,
      fmtCompact = G.fmtCompact,
      fmtCellValue = G.fmtCellValue,
      fmtNum = G.fmtNum,
      fmtStrike = G.fmtStrike,
      el = G.el,
      filteredStrikes = G.filteredStrikes,
      svgEl = G.svgEl,
      positionTooltipEl = G.positionTooltipEl,
      metricConfig = G.metricConfig;

  var heatmapSvg = document.getElementById("heatmap");
  var heatmapPlaceholder = document.getElementById("heatmapPlaceholder");
  var heatmapMetricSelect = document.getElementById("heatmapMetricSelect");
  var heatmapTitle = document.getElementById("heatmapTitle");
  var heatmapHint = document.getElementById("heatmapHint");
  var heatmapLegend = document.getElementById("heatmapLegend");
  var legendMin = document.getElementById("legendMin");
  var legendMax = document.getElementById("legendMax");
  var legendGradientRect = document.getElementById("legendGradientRect");
  var heatmapTooltip = document.getElementById("heatmapTooltip");

  var heatmapMetric = "gex"; // "gex" | "oi"

  var hoveredCell = null;
  function showHeatmapTooltip(ev, strike, expiration, topValue, bottomValue, cellEl, cfg) {
    if (hoveredCell) hoveredCell.classList.remove("hovered");
    hoveredCell = cellEl;
    cellEl.classList.add("hovered");

    heatmapTooltip.innerHTML = "";
    var strong = el("div", "row");
    strong.appendChild(el("span", "strong", "Strike " + fmtStrike(strike)));
    heatmapTooltip.appendChild(strong);

    function row2(labelText, valueText, dotColor) {
      var r = el("div", "row");
      var key = el("span", "key");
      var dot = el("span", "dot");
      dot.style.background = dotColor;
      key.appendChild(dot);
      key.appendChild(document.createTextNode(labelText));
      r.appendChild(key);
      r.appendChild(el("span", "strong", valueText));
      heatmapTooltip.appendChild(r);
    }

    function fmtVal(v) {
      if (v === undefined || v === null) return "no data";
      return fmtCompact(v, { prefix: cfg.prefix, forceSign: cfg.diverging });
    }
    function dotFor(v, fixedColor) {
      if (v === undefined || v === null) return "var(--text-muted)";
      if (!cfg.diverging) return fixedColor;
      return v >= 0 ? "var(--pos)" : "var(--neg)";
    }

    row2("Expiration", expiration, "var(--accent-line)");
    if (cfg.bottomLabel) {
      row2(cfg.topLabel + " (top half)", fmtVal(topValue), dotFor(topValue, cfg.topColor));
      row2(cfg.bottomLabel + " (bottom half)", fmtVal(bottomValue), dotFor(bottomValue, cfg.bottomColor));
    } else {
      row2(cfg.topLabel, fmtVal(topValue), dotFor(topValue, cfg.topColor));
    }

    heatmapTooltip.classList.add("visible");
    positionTooltipEl(heatmapTooltip, ev);
  }

  function positionHeatmapTooltip(ev) {
    positionTooltipEl(heatmapTooltip, ev);
  }

  function hideHeatmapTooltip() {
    heatmapTooltip.classList.remove("visible");
    if (hoveredCell) { hoveredCell.classList.remove("hovered"); hoveredCell = null; }
  }

  var MAX_HEATMAP_ROWS = 60;

  // Gaps between heatmap cells, in viewBox units. These are deliberately
  // unequal: the gap BETWEEN strikes is several times the gap between a
  // strike's own call/put halves, so the two halves read as one strike rather
  // than as two anonymous bands continuous with the rows above and below.
  // Equal 1px gaps everywhere is what made it impossible to tell which half
  // belonged to which strike.
  //
  // 1px was also too thin to survive the viewBox scaling: the SVG is authored
  // 960 wide and usually renders narrower, so a 1px gap lands on well under a
  // device pixel and greys out into the fill instead of separating it.
  var HEATMAP_ROW_GAP = 3;   // between strikes
  var HEATMAP_SPLIT_GAP = 1; // between the call and put halves of one strike
  var HEATMAP_COL_GAP = 2;   // between expirations

  function heatmapCellColor(value, maxAbs, diverging, fixedPole) {
    if (value === undefined || value === null) return "transparent";
    var t = Math.min(1, Math.abs(value) / maxAbs);
    var pct = Math.round(t * 100);
    var pole = heatmapPole(value, diverging, fixedPole);
    return "color-mix(in oklab, " + pole + " " + pct + "%, var(--diverge-mid))";
  }

  function heatmapPole(value, diverging, fixedPole) {
    return diverging ? (value >= 0 ? "var(--pos)" : "var(--neg)") : fixedPole;
  }

  // The cells are painted with color-mix(), which the browser resolves
  // internally and never hands back, so a label's contrast colour is decided
  // by redoing the mix here from the raw theme variables. Approximating
  // oklab's mix with an sRGB lerp is fine for a black-or-white decision: the
  // two only disagree near the crossover, where either choice reads.
  function heatmapPalette(sourceEl) {
    // Read off the chart element itself, not documentElement — the theme
    // variables are declared on .viz-root, so :root resolves them all to "".
    var cs = getComputedStyle(sourceEl || heatmapSvg);
    return {
      "var(--pos)": parseCssColor(cs.getPropertyValue("--pos")),
      "var(--neg)": parseCssColor(cs.getPropertyValue("--neg")),
      // Keyed by the literal pole string, so every pole any config can return
      // needs an entry here. A missing one is not a crash — heatmapLabelFill
      // falls through to --text-primary — which is exactly why it is easy to
      // miss: in-cell numbers silently stop picking white/black by contrast.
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
      if (parts.length >= 3 && parts.slice(0, 3).every(function (v) { return !isNaN(v); })) {
        return [parts[0], parts[1], parts[2]];
      }
    }
    return null;
  }

  function relLuminance(rgb) {
    var c = rgb.map(function (v) {
      v = Math.min(255, Math.max(0, v)) / 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  }

  // 0.1791 is where white-on-colour and black-on-colour have equal WCAG
  // contrast, so it is the right place to switch between them.
  function heatmapLabelFill(value, maxAbs, diverging, fixedPole, palette) {
    var pole = palette[heatmapPole(value, diverging, fixedPole)];
    if (!pole || !palette.mid) return "var(--text-primary)";
    var t = Math.min(1, Math.abs(value) / maxAbs);
    var mixed = palette.mid.map(function (m, i) { return m + (pole[i] - m) * t; });
    return relLuminance(mixed) > 0.1791 ? "#101010" : "#ffffff";
  }

  // In-cell numeric label, or null when the cell is too small to hold one
  // legibly — at 60 strike rows the cells are ~14px tall, and the label is
  // dropped there rather than shrunk into illegibility. Zero and missing
  // values are left blank so near-empty cells stay visually quiet.
  function heatmapCellLabel(value, cellH, cellW, maxAbs, cfg, pole, palette) {
    if (value === null || value === undefined || isNaN(value) || value === 0) return null;
    var fs = Math.floor(Math.min(11, cellH * 0.66));
    if (fs < 7) return null;
    var text = fmtCellValue(value, cfg.prefix);
    if (!fitsCell(text, fs, cellW)) {
      // Drop the currency prefix before dropping the number itself.
      text = fmtCellValue(value, "");
      if (!fitsCell(text, fs, cellW)) return null;
    }
    var label = svgEl("text", {
      class: "heatmap-value",
      "text-anchor": "middle",
      "dominant-baseline": "central",
      "font-size": fs,
      fill: heatmapLabelFill(value, maxAbs, cfg.diverging, pole, palette),
    });
    label.textContent = text;
    return label;
  }

  function fitsCell(text, fontSize, cellW) {
    return text.length * fontSize * 0.62 + 4 <= cellW;
  }

  // Which field(s) a heatmap cell shows and how to color/label them, per
  // selected metric. GEX fills the whole cell with the computed value
  // (diverging by sign, net/abs per the main toggle) — it used to split
  // computed vs vendor, but vendor greeks are no longer shipped in the
  // snapshot at all, so there is nothing to compare against. Open interest
  // splits the cell call vs put instead — always >= 0, so colored
  // sequentially with a fixed call/put-tinted pole rather than by sign.
  // (Volume, the other split metric, is the Flow tab's since 2026-10-13.)
  function heatmapMetricConfig() {
    if (heatmapMetric === "oi") {
      return {
        title: "Open interest heatmap — strikes × expirations",
        hint: "top = call OI · bottom = put OI · * = today (0DTE)",
        topLabel: "Call OI", bottomLabel: "Put OI",
        prefix: "", diverging: false,
        topColor: "var(--pos)", bottomColor: "var(--neg)",
        getTop: function (p) { return p.callOi; },
        getBottom: function (p) { return p.putOi; },
      };
    }
    // The heatmap's GEX metric follows the by-strike chart's net/total choice,
    // but has no split of its own to follow: a cell is already split call/put
    // for the OI metric, and GEX fills the whole cell. So "split"
    // reads here as net, which is what the pre-existing `=== "abs"` test does
    // on its own — stated rather than left to fall out.
    // The metric is the Greek picker's (common.js metricConfig).
    var isAbsMode = S.gexMode === "abs";
    var shapeWord = isAbsMode ? "total" : "net";
    var greek = metricConfig();
    return {
      title: greek.name + " heatmap — strikes × expirations",
      hint: (greek.key === "gex" ? "" : greek.unit + " · ") + "* = today (0DTE)",
      topLabel: greek.name + " " + shapeWord, bottomLabel: null,
      prefix: "$", diverging: !isAbsMode,
      // Only consulted in abs mode (diverging picks its own pole by sign);
      // matches legendGradientSequential, which also runs mid -> --pos.
      topColor: "var(--pos)", bottomColor: null,
      getTop: function (p) { return isAbsMode ? greek.pointAbs(p) : greek.pointNet(p); },
      getBottom: null,
    };
  }

  function renderHeatmap(snap) {
    // The first metric is whichever greek the picker shows.
    var first = heatmapMetricSelect.querySelector('option[value="gex"]');
    if (first) first.textContent = metricConfig().name;
    var hasData = snap.byExpiration && snap.byExpiration.length > 0;
    heatmapPlaceholder.style.display = hasData ? "none" : "";
    heatmapSvg.style.display = hasData ? "" : "none";
    heatmapLegend.style.display = hasData ? "" : "none";
    heatmapSvg.innerHTML = "";
    if (!hasData) return;

    var cfg = heatmapMetricConfig();
    heatmapTitle.textContent = cfg.title;
    heatmapHint.textContent = cfg.hint;

    // Same nearest-to-spot strike selection as the main chart, further
    // capped so rows stay tall enough to read even at "All" strikes, and
    // ordered high-to-low down the chart — see heatmapRowOrder().
    var strikeRows = heatmapRowOrder(snap, filteredStrikes(snap));

    var expirations = snap.byExpiration.map(function (e) { return e.expiration; });
    var valueMaps = {};
    snap.byExpiration.forEach(function (e) {
      var m = new Map();
      e.points.forEach(function (p) {
        m.set(p.strike, { top: cfg.getTop(p), bottom: cfg.getBottom ? cfg.getBottom(p) : null });
      });
      valueMaps[e.expiration] = m;
    });

    var maxAbs = 0;
    strikeRows.forEach(function (r) {
      expirations.forEach(function (exp) {
        var v = valueMaps[exp].get(r.strike);
        if (!v) return;
        if (v.top !== undefined && v.top !== null) maxAbs = Math.max(maxAbs, Math.abs(v.top));
        if (v.bottom !== undefined && v.bottom !== null) maxAbs = Math.max(maxAbs, Math.abs(v.bottom));
      });
    });
    if (maxAbs === 0) maxAbs = 1;
    legendMin.textContent = cfg.diverging ? fmtCompact(-maxAbs, { prefix: cfg.prefix }) : "0";
    legendMax.textContent = fmtCompact(maxAbs, { prefix: cfg.prefix, forceSign: cfg.diverging });
    legendGradientRect.setAttribute("fill", cfg.diverging ? "url(#legendGradientDiverging)" : "url(#legendGradientSequential)");

    // As wide as it's shown, from 960: across a wide screen the cells widen
    // and the rows and text keep their size, where a fixed 960 would scale
    // the whole map up, twice as tall. Hidden, it measures 0 and takes 960;
    // dashboard.js redraws it when the tab comes on screen.
    var W = Math.max(960, Math.round(heatmapSvg.getBoundingClientRect().width || 0));
    // A split metric (OI) puts two values in one row, so each row needs
    // more height than a single-value GEX row before the in-cell numbers are
    // big enough to read.
    // The taller cap keeps the halves ~11px even at the 60-row maximum, which
    // is the point at which the in-cell numbers would otherwise be dropped.
    // Both numbers grew with HEATMAP_ROW_GAP: the gap is carved out of the
    // row, so widening it without this would have shrunk the halves below
    // that threshold and silently dropped every in-cell number at 60 rows.
    var rowUnit = cfg.getBottom ? 28 : 22;
    var H = Math.max(220, Math.min(cfg.getBottom ? 1600 : 1000, strikeRows.length * rowUnit + 70));
    heatmapSvg.setAttribute("viewBox", "0 0 " + W + " " + H);

    var padL = 68, padR = 16, padT = 22, padB = 30;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;
    var colW = plotW / expirations.length;
    var rowH = plotH / strikeRows.length;
    var todayEt = todayET();
    var palette = heatmapPalette();

    strikeRows.forEach(function (r, ri) {
      expirations.forEach(function (exp, ci) {
        var v = valueMaps[exp].get(r.strike) || {};
        var cellX = padL + ci * colW;
        var cellY = padT + ri * rowH;
        var cellW = Math.max(0, colW - HEATMAP_COL_GAP);
        // The row gap is taken out of the bottom of each row, so what is left
        // is the strike's own painted height.
        var bodyH = Math.max(0, rowH - HEATMAP_ROW_GAP);

        // One entry per painted half (or the single full-height cell): the
        // rect plus what the in-cell number needs to know to place itself.
        var cells;
        if (cfg.getBottom) {
          var halfH = Math.max(0, (bodyH - HEATMAP_SPLIT_GAP) / 2);
          cells = [
            { value: v.top, pole: cfg.topColor, y: cellY, h: halfH },
            { value: v.bottom, pole: cfg.bottomColor, y: cellY + halfH + HEATMAP_SPLIT_GAP, h: halfH },
          ];
        } else {
          cells = [{ value: v.top, pole: cfg.topColor, y: cellY, h: bodyH }];
        }

        cells.forEach(function (cell) {
          var rect = svgEl("rect", {
            class: "heatmap-cell", x: cellX, y: cell.y, width: cellW, height: cell.h,
            // Softens the corners just enough that each half reads as its own
            // chip rather than as a slab butted against its neighbours.
            rx: 1.5, ry: 1.5,
            fill: heatmapCellColor(cell.value, maxAbs, cfg.diverging, cell.pole),
          });
          rect.setAttribute("tabindex", "0");
          rect.addEventListener("pointerenter", function (ev) { showHeatmapTooltip(ev, r.strike, exp, v.top, v.bottom, rect, cfg); });
          rect.addEventListener("pointermove", positionHeatmapTooltip);
          rect.addEventListener("pointerleave", hideHeatmapTooltip);
          rect.addEventListener("focus", function (ev) { showHeatmapTooltip(ev, r.strike, exp, v.top, v.bottom, rect, cfg); });
          rect.addEventListener("blur", hideHeatmapTooltip);
          heatmapSvg.appendChild(rect);

          var label = heatmapCellLabel(cell.value, cell.h, cellW, maxAbs, cfg, cell.pole, palette);
          if (label) {
            label.setAttribute("x", cellX + cellW / 2);
            label.setAttribute("y", cell.y + cell.h / 2);
            heatmapSvg.appendChild(label);
          }
        });
      });
    });

    // column labels (expiration dates, short — MM-DD, "today" tagged)
    expirations.forEach(function (exp, ci) {
      var label = svgEl("text", {
        class: "tick-label",
        x: padL + ci * colW + colW / 2,
        y: padT - 8,
        "text-anchor": "middle",
      });
      label.textContent = exp.slice(5) + (exp === todayEt ? "*" : "");
      heatmapSvg.appendChild(label);
    });

    // The strike row spot sits nearest to — the anchor the whole grid is read
    // against, and impossible to pick out before this: the rows are a plain
    // ladder of numbers with nothing saying where the money currently is.
    var spotRow = nearestStrikeIndex(strikeRows, snap.spot);

    // row labels (strikes, sparse)
    var labelEvery = Math.max(1, Math.ceil(strikeRows.length / 25));
    strikeRows.forEach(function (r, ri) {
      // The spot row is always labelled, whatever the sparse cadence says —
      // it is the one row whose number always has to be readable.
      var isSpotRow = ri === spotRow;
      if (ri % labelEvery !== 0 && !isSpotRow) return;
      var label = svgEl("text", {
        class: "tick-label" + (isSpotRow ? " spot-row-label" : ""),
        x: padL - 8,
        // Centred on the painted body, not on the row slot — the row gap is
        // carved off the bottom, so the two centres differ by half the gap.
        y: padT + ri * rowH + (rowH - HEATMAP_ROW_GAP) / 2 + 3,
        "text-anchor": "end",
      });
      label.textContent = fmtStrike(r.strike);
      heatmapSvg.appendChild(label);
    });

    renderHeatmapSpotMarker(snap, strikeRows, spotRow, padL, padT, padR, W, rowH);
  }

  // Index of the strike closest to `value`, or -1 if there is nothing to pick.
  function nearestStrikeIndex(rows, value) {
    if (!rows.length || value === null || value === undefined || isNaN(value)) return -1;
    var best = -1, bestD = Infinity;
    rows.forEach(function (r, i) {
      var d = Math.abs(r.strike - value);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best;
  }

  // Two marks, because "where is spot" and "which strike is that" are
  // different questions: a dashed line at the interpolated spot price (so its
  // position between two strikes is honest), and a highlight band behind the
  // nearest strike's row (so the row itself is identifiable at a glance).
  function renderHeatmapSpotMarker(snap, strikeRows, spotRow, padL, padT, padR, W, rowH) {
    if (spotRow < 0) return;
    var plotR = W - padR;

    // Frame around the nearest strike row. Stroked, not filled: SVG paints in
    // document order and this goes on last, so a filled band would sit on top
    // of the cells it is meant to point at. It sits in the row gaps we just
    // opened up, which is the space that makes it legible as a frame.
    var bandY = padT + spotRow * rowH - 1;
    var bandH = rowH - HEATMAP_ROW_GAP + 2;
    heatmapSvg.appendChild(svgEl("rect", {
      class: "heatmap-spot-band",
      x: padL - 2, y: bandY, width: plotR - padL + 4, height: bandH,
      rx: 2.5, ry: 2.5,
    }));

    // The rows are a categorical axis — one equal band per strike regardless
    // of the gap between strike prices — so spot has to be interpolated in
    // index space, the same way xOfStrike() does it on the main chart.
    // Spreading it across the strike *range* only lines up when strikes are
    // evenly spaced, which SPX is and most single names are not.
    var y = yOfStrike(snap.spot, strikeRows, padT, rowH);
    if (y === null) return;
    heatmapSvg.appendChild(svgEl("line", {
      class: "marker-line", x1: padL, x2: plotR, y1: y, y2: y,
      stroke: "var(--text-secondary)",
    }));
    // Centred on the line rather than sitting above it: the line lands
    // wherever spot falls inside the row, so an offset label collides with
    // the row frame or the row above whenever spot is near a strike. Centred,
    // it tracks the line at any position — at the cost of the dashes running
    // through the text, which the knockout below removes.
    var tag = svgEl("text", {
      class: "marker-label",
      x: plotR - 4, y: y,
      "text-anchor": "end",
      "dominant-baseline": "central",
      fill: "var(--text-secondary)",
    });
    tag.textContent = "Spot " + fmtNum(snap.spot, 2);
    heatmapSvg.appendChild(tag);

    // getBBox needs a laid-out element, so this runs after the append and is
    // guarded — if it throws the label simply keeps the dashes behind it.
    try {
      var bb = tag.getBBox();
      var bg = svgEl("rect", {
        x: bb.x - 3, y: bb.y - 1, width: bb.width + 6, height: bb.height + 2,
        rx: 2, ry: 2, fill: "var(--surface-1)",
      });
      bg.setAttribute("pointer-events", "none");
      heatmapSvg.insertBefore(bg, tag);
    } catch (e) { /* not laid out yet — cosmetic only */ }
  }

  // Row-centre y for a price, interpolated between neighbouring strike rows.
  //
  // Clamps at both ends: a single "spot is here" marker carries its own label
  // naming the real number, so pinning it to the edge is better than
  // dropping it off-chart. (The Flow tab's volume-flow spot line, a line over
  // time with no labels, needs null there instead; volume.js has its own.)
  //
  // Reads the row order off the rows themselves rather than assuming one. The
  // heatmap runs high→low (see heatmapRowOrder), but this stays order-agnostic
  // because the alternative is a function that silently plots upside down if a
  // caller ever hands it an ascending list — which is exactly the bug this was
  // written out of.
  function yOfStrike(value, rows, padT, rowH) {
    if (value === null || value === undefined || isNaN(value) || !rows.length) return null;
    function centerOf(i) { return padT + i * rowH + (rowH - HEATMAP_ROW_GAP) / 2; }
    var firstS = rows[0].strike, lastS = rows[rows.length - 1].strike;
    var desc = lastS < firstS;
    // Past the row-0 end of the axis.
    if (desc ? value >= firstS : value <= firstS) return centerOf(0);
    // Past the far end.
    if (desc ? value <= lastS : value >= lastS) return centerOf(rows.length - 1);
    for (var i = 1; i < rows.length; i++) {
      var cur = rows[i].strike;
      if (desc ? cur <= value : cur >= value) {
        var prev = rows[i - 1].strike;
        var t = cur === prev ? 0 : (value - prev) / (cur - prev);
        return centerOf(i - 1) + t * (centerOf(i) - centerOf(i - 1));
      }
    }
    return centerOf(rows.length - 1);
  }

  // Strike rows for either heatmap, highest at the top.
  //
  // Both charts place row `ri` at `padT + ri * rowH`, so the row order *is* the
  // y-axis direction. filteredStrikes() returns ascending, which put the lowest
  // strike at the top — self-consistent while every mark on the chart was
  // static, and plainly wrong the moment the volume-flow spot overlay started
  // drawing a price path across it: spot rising rendered as a line falling.
  // Fixed here, at the one place the direction is decided, rather than by
  // negating it in the overlay — which would have left the cells themselves
  // still upside down under a now-correct line.
  function heatmapRowOrder(snap, rows) {
    var out = rows;
    if (out.length > MAX_HEATMAP_ROWS) {
      out = out
        .slice()
        .sort(function (a, b) { return Math.abs(a.strike - snap.spot) - Math.abs(b.strike - snap.spot); })
        .slice(0, MAX_HEATMAP_ROWS);
    }
    return out.slice().sort(function (a, b) { return b.strike - a.strike; });
  }

  heatmapMetricSelect.addEventListener("change", function () {
    heatmapMetric = heatmapMetricSelect.value;
    if (S.snapshot) renderHeatmap(S.snapshot);
  });

  G.renderHeatmap = renderHeatmap;
})();
