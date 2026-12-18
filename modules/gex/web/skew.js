// The GEX tab's IV-skew chart: computed implied vol per strike
// (StrikeGex.callIvComputed / putIvComputed), already on every stored
// snapshot. No fetch of its own, just a view over data the tab already has.

(function () {
  "use strict";

  var G = window.ODGex, S = G.state;
  var fmtStrike = G.fmtStrike,
      el = G.el,
      filteredStrikes = G.filteredStrikes,
      niceStep = G.niceStep,
      svgEl = G.svgEl,
      buildLineSegments = G.buildLineSegments,
      segmentsToPath = G.segmentsToPath,
      positionTooltipEl = G.positionTooltipEl;

  var ivSkewSvg = document.getElementById("ivSkewChart");
  var ivSkewTooltip = document.getElementById("ivSkewTooltip");
  var ivSkewPlaceholder = document.getElementById("ivSkewPlaceholder");
  var ivSkewLegend = document.getElementById("ivSkewLegend");

  function showIvSkewTooltip(ev, row) {
    if (!ivSkewTooltip) return;
    ivSkewTooltip.innerHTML = "";
    var strong = el("div", "row");
    strong.appendChild(el("span", "strong", "Strike " + fmtStrike(row.strike)));
    ivSkewTooltip.appendChild(strong);

    function row2(labelText, value, dotColor) {
      var r = el("div", "row");
      var key = el("span", "key");
      var dot = el("span", "dot");
      dot.style.background = dotColor;
      key.appendChild(dot);
      key.appendChild(document.createTextNode(labelText));
      r.appendChild(key);
      r.appendChild(el("span", "strong", value === null || value === undefined ? "—" : (value * 100).toFixed(1) + "%"));
      ivSkewTooltip.appendChild(r);
    }
    row2("Call IV", row.callIvComputed, "var(--pos)");
    row2("Put IV", row.putIvComputed, "var(--neg)");

    ivSkewTooltip.classList.add("visible");
    positionTooltipEl(ivSkewTooltip, ev);
  }
  function positionIvSkewTooltip(ev) { positionTooltipEl(ivSkewTooltip, ev); }
  function hideIvSkewTooltip() {
    if (ivSkewTooltip) ivSkewTooltip.classList.remove("visible");
  }

  function renderIvSkewChart(snap) {
    if (!ivSkewSvg) return;
    ivSkewSvg.innerHTML = "";
    if (ivSkewLegend) {
      ivSkewLegend.innerHTML =
        '<span class="item"><span class="line-swatch" style="background:var(--pos)"></span>Call IV</span>' +
        '<span class="item"><span class="line-swatch" style="background:var(--neg)"></span>Put IV</span>';
    }

    var rows = filteredStrikes(snap);
    var withIv = rows.filter(function (r) {
      return (r.callIvComputed !== null && r.callIvComputed !== undefined) ||
        (r.putIvComputed !== null && r.putIvComputed !== undefined);
    });
    if (withIv.length === 0) {
      if (ivSkewPlaceholder) {
        // The server's cross-expiration merge deliberately leaves the per-side IV
        // fields null on a merged row — a strike carries a different T per
        // expiration, so a merged IV wouldn't mean anything. That's the
        // ordinary reason this is empty in "All expirations" mode; a thin
        // chain with no priced contracts in the visible window is the other.
        ivSkewPlaceholder.textContent = snap.expiration === "ALL"
          ? "IV skew isn't meaningful across merged expirations — pick a single expiration."
          : "No priced contracts in range — widen the strike window.";
        ivSkewPlaceholder.style.display = "";
      }
      return;
    }
    if (ivSkewPlaceholder) ivSkewPlaceholder.style.display = "none";

    var W = 960;
    var scale = (ivSkewSvg.getBoundingClientRect().width || W) / W;
    var narrow = scale < 0.6;
    var H = narrow ? 420 : 300;
    ivSkewSvg.setAttribute("viewBox", "0 0 " + W + " " + H);
    var tickFs = Math.max(10, Math.min(30, Math.round(11 / scale)));
    ivSkewSvg.style.setProperty("--tick-fs", tickFs + "px");
    ivSkewSvg.style.setProperty("--marker-fs", tickFs + "px");

    var padL = Math.max(48, Math.round(tickFs * 3.2)), padR = 16, padT = 32, padB = 46;
    var plotW = W - padL - padR;
    var plotH = H - padT - padB;

    var n = rows.length;
    var band = plotW / n;
    function xCenter(i) { return padL + i * band + band / 2; }

    var lo = Infinity, hi = -Infinity;
    rows.forEach(function (r) {
      [r.callIvComputed, r.putIvComputed].forEach(function (v) {
        if (v === null || v === undefined) return;
        lo = Math.min(lo, v);
        hi = Math.max(hi, v);
      });
    });
    if (lo === Infinity) { lo = 0; hi = 1; }
    var ivPad = (hi - lo) * 0.1 || 0.02;
    lo = Math.max(0, lo - ivPad); hi += ivPad;
    function yOf(v) { return padT + plotH - ((v - lo) / (hi - lo || 1)) * plotH; }

    var step = niceStep((hi - lo) / 4) || 0.01;
    for (var v = Math.ceil(lo / step) * step; v <= hi; v += step) {
      var gy = yOf(v);
      ivSkewSvg.appendChild(svgEl("line", { class: "gridline", x1: padL, x2: W - padR, y1: gy, y2: gy }));
      var gLabel = svgEl("text", { class: "tick-label", x: padL - 8, y: gy + 3, "text-anchor": "end" });
      gLabel.textContent = (v * 100).toFixed(0) + "%";
      ivSkewSvg.appendChild(gLabel);
    }

    var labelEvery = Math.max(1, Math.ceil(n / 12));
    rows.forEach(function (r, i) {
      if (i % labelEvery !== 0) return;
      var lbl = svgEl("text", { class: "tick-label", x: xCenter(i), y: H - padB + 14, "text-anchor": "middle" });
      lbl.textContent = fmtStrike(r.strike);
      ivSkewSvg.appendChild(lbl);
    });

    var items = rows.map(function (r, i) { return { r: r, i: i }; });
    function drawSide(pick, color) {
      var segs = buildLineSegments(items, function (o) { return pick(o.r); });
      segs.forEach(function (seg) {
        if (seg.length === 1) {
          ivSkewSvg.appendChild(svgEl("circle", {
            class: "series-point", cx: xCenter(seg[0].item.i), cy: yOf(seg[0].v), r: 3, fill: color,
          }));
          return;
        }
        var d = segmentsToPath([seg], function (o) { return xCenter(o.i); }, yOf);
        ivSkewSvg.appendChild(svgEl("path", { class: "series-line", d: d, stroke: color }));
      });
    }
    drawSide(function (r) { return r.callIvComputed; }, "var(--pos)");
    drawSide(function (r) { return r.putIvComputed; }, "var(--neg)");

    // spot / gamma flip / call / put wall markers — identical geometry to the
    // by-strike chart's (interpolated in band-index space, not strike space,
    // since the axis is categorical and real strikes aren't evenly spaced
    // outside SPX-like symbols).
    var loStrike = rows[0].strike, hiStrike = rows[n - 1].strike;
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
      if (value === null || value === undefined || value < loStrike || value > hiStrike) return;
      var x = xOfStrike(value);
      ivSkewSvg.appendChild(svgEl("line", { class: "marker-line", x1: x, x2: x, y1: padT, y2: H - padB, stroke: color }));
      var mLabel = svgEl("text", { class: "marker-label", x: x, y: labelY, "text-anchor": "middle", fill: color });
      mLabel.textContent = label;
      ivSkewSvg.appendChild(mLabel);
    }
    verticalMarker(snap.spot, "var(--text-secondary)", "Spot", 12);
    verticalMarker(snap.callWall, "var(--pos)", "Call wall", 26);
    verticalMarker(snap.gammaFlip, "var(--good)", "Flip", H - padB + 28);
    verticalMarker(snap.putWall, "var(--neg)", "Put wall", H - padB + 42);

    // Hit band per strike, drawn last (see the session-trend chart in trend.js
    // for why): both series' hover state is read off the same row rather than
    // trying to land a pointer on a 2px line.
    rows.forEach(function (r, i) {
      var hit = svgEl("rect", { x: xCenter(i) - band / 2, y: padT, width: band, height: plotH, fill: "transparent", tabindex: "0" });
      hit.addEventListener("pointerenter", function (ev) { showIvSkewTooltip(ev, r); });
      hit.addEventListener("pointermove", positionIvSkewTooltip);
      hit.addEventListener("pointerleave", hideIvSkewTooltip);
      hit.addEventListener("focus", function (ev) { showIvSkewTooltip(ev, r); });
      hit.addEventListener("blur", hideIvSkewTooltip);
      ivSkewSvg.appendChild(hit);
    });
  }

  G.renderIvSkewChart = renderIvSkewChart;
})();
