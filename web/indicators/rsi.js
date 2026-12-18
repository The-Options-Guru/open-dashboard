// Relative strength index, Wilder's: average gain over average loss, both
// Wilder-smoothed (alpha 1/length), as 0-100. Built in (index.json).
indicator({
  name: "Relative strength index",
  short: "RSI",
  overlay: false,
  inputs: {
    length: { label: "Length", type: "int", default: 14, min: 2, max: 500 },
    source: { label: "Source", type: "source", default: "close" },
  },
  plots: {
    rsi: { label: "RSI", type: "line", color: "#a5399c" },
  },
  levels: [30, 70],
  calc: function (bars, input, ta) {
    var ch = ta.change(ta.source(bars, input.source));
    var up = ta.rma(ch.map(function (d) { return d === null ? null : Math.max(d, 0); }), input.length);
    var down = ta.rma(ch.map(function (d) { return d === null ? null : Math.max(-d, 0); }), input.length);
    return {
      rsi: up.map(function (u, i) {
        if (u === null || down[i] === null) return null;
        return down[i] === 0 ? 100 : 100 - 100 / (1 + u / down[i]);
      }),
    };
  },
});
