// Bollinger Bands: a simple average, and bands a number of standard
// deviations (population, as thinkorswim and TradingView use) either side.
// Built in (index.json).
indicator({
  name: "Bollinger Bands",
  short: "BB",
  overlay: true,
  inputs: {
    length: { label: "Length", type: "int", default: 20, min: 2, max: 1000 },
    mult: { label: "Deviations", type: "number", default: 2, min: 0.1, max: 10, step: 0.1 },
    source: { label: "Source", type: "source", default: "close" },
  },
  plots: {
    upper: { label: "Upper", type: "line", color: "#2a78d6" },
    mid: { label: "Middle", type: "line", color: "#898781" },
    lower: { label: "Lower", type: "line", color: "#2a78d6" },
  },
  calc: function (bars, input, ta) {
    var src = ta.source(bars, input.source);
    var mid = ta.sma(src, input.length), dev = ta.stdev(src, input.length);
    return {
      mid: mid,
      upper: mid.map(function (m, i) { return m === null ? null : m + input.mult * dev[i]; }),
      lower: mid.map(function (m, i) { return m === null ? null : m - input.mult * dev[i]; }),
    };
  },
});
