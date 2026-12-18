// Anchored VWAP: volume-weighted average price from an anchor bar onward,
// the running sum of the source price times volume over the running volume.
// The anchor is a bar clicked on the chart (each symbol keeps its own), or
// the start of each session / week / month / quarter / year, the highest
// high or lowest low of the last N bars, or the bar N bars ago. Bands at
// one and two volume-weighted standard deviations, when shown. Nothing for
// a symbol with no volume (cash indices: SPX, NDX). Built in (index.json).
indicator({
  name: "Anchored VWAP",
  short: "AVWAP",
  overlay: true,
  inputs: {
    mode: { label: "Anchor at", type: "choice", default: "Clicked bar",
            options: ["Clicked bar", "Session", "Week", "Month", "Quarter", "Year",
                      "Highest high", "Lowest low", "Bars ago"] },
    anchor: { label: "Clicked bar", type: "anchor" },
    length: { label: "Bars (high, low, ago)", type: "int", default: 100, min: 1, max: 5000 },
    source: { label: "Source", type: "source", default: "hlc3" },
    bands: { label: "Bands", type: "bool", default: false },
    band1: { label: "Band 1 (sd)", type: "number", default: 1, min: 0.1, max: 5, step: 0.1 },
    band2: { label: "Band 2 (sd)", type: "number", default: 2, min: 0.1, max: 5, step: 0.1 },
  },
  plots: {
    vwap: { label: "AVWAP", type: "line", color: "#d9822b" },
    up1: { label: "+1", type: "line", color: "#c8a46a" },
    dn1: { label: "-1", type: "line", color: "#c8a46a" },
    up2: { label: "+2", type: "line", color: "#a8916f" },
    dn2: { label: "-2", type: "line", color: "#a8916f" },
    mark: { label: "Anchor", type: "markers", shape: "arrowUp", position: "belowBar", color: "#d9822b" },
  },
  calc: function (bars, input, ta) {
    var n = bars.length, px = ta.source(bars, input.source);
    var out = { vwap: ta.nulls(n), up1: ta.nulls(n), dn1: ta.nulls(n), up2: ta.nulls(n), dn2: ta.nulls(n),
                mark: ta.nulls(n) };
    var starts = null, from = -1, last = n - 1, len = Math.min(input.length, n);
    switch (input.mode) {
      case "Clicked bar": from = ta.barAt(bars, input.anchor); break;
      case "Session": starts = ta.newSession(bars); break;
      case "Week": case "Month": case "Quarter": case "Year":
        starts = ta.newPeriod(bars, input.mode.toLowerCase()); break;
      case "Highest high": case "Lowest low":
        for (var k = n - len; k <= last; k++) {
          if (k < 0) continue;
          var better = input.mode === "Highest high" ? bars[k].h >= (from < 0 ? -Infinity : bars[from].h)
                                                     : bars[k].l <= (from < 0 ? Infinity : bars[from].l);
          if (better) from = k;   // the latest of equal extremes
        }
        break;
      case "Bars ago": from = n > input.length ? last - input.length : -1; break;
    }
    if (!starts) {
      if (from < 0) return out;
      starts = bars.map(function (b, i) { return i === from; });
      out.mark[from] = true;
    }
    var pv = 0, pv2 = 0, vol = 0, on = false;
    for (var i = 0; i < n; i++) {
      if (starts[i]) { pv = 0; pv2 = 0; vol = 0; on = true; }
      if (!on) continue;
      var v = bars[i].v > 0 ? bars[i].v : 0;
      pv += px[i] * v; pv2 += px[i] * px[i] * v; vol += v;
      if (vol <= 0) continue;
      var mean = pv / vol;
      out.vwap[i] = mean;
      if (input.bands) {
        var sd = Math.sqrt(Math.max(0, pv2 / vol - mean * mean));
        out.up1[i] = mean + input.band1 * sd; out.dn1[i] = mean - input.band1 * sd;
        out.up2[i] = mean + input.band2 * sd; out.dn2[i] = mean - input.band2 * sd;
      }
    }
    return out;
  },
});
