// Simple moving average. Built in (index.json).
indicator({
  name: "Simple moving average",
  short: "SMA",
  overlay: true,
  inputs: {
    length: { label: "Length", type: "int", default: 20, min: 1, max: 1000 },
    source: { label: "Source", type: "source", default: "close" },
  },
  plots: {
    sma: { label: "SMA", type: "line", color: "#f0a020" },
  },
  calc: function (bars, input, ta) {
    return { sma: ta.sma(ta.source(bars, input.source), input.length) };
  },
});
