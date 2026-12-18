// Exponential moving average: alpha 2/(length+1), seeded with the first
// `length` values' simple average. Built in (index.json).
indicator({
  name: "Exponential moving average",
  short: "EMA",
  overlay: true,
  inputs: {
    length: { label: "Length", type: "int", default: 9, min: 1, max: 1000 },
    source: { label: "Source", type: "source", default: "close" },
  },
  plots: {
    ema: { label: "EMA", type: "line", color: "#a5399c" },
  },
  calc: function (bars, input, ta) {
    return { ema: ta.ema(ta.source(bars, input.source), input.length) };
  },
});
