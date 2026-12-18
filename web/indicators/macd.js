// MACD: the fast EMA less the slow one, its EMA as the signal line, and the
// difference between them as a histogram. Built in (index.json).
indicator({
  name: "MACD",
  short: "MACD",
  overlay: false,
  inputs: {
    fast: { label: "Fast length", type: "int", default: 12, min: 1, max: 500 },
    slow: { label: "Slow length", type: "int", default: 26, min: 1, max: 500 },
    signal: { label: "Signal length", type: "int", default: 9, min: 1, max: 500 },
    source: { label: "Source", type: "source", default: "close" },
  },
  plots: {
    hist: { label: "Histogram", type: "histogram", color: "#898781" },
    macd: { label: "MACD", type: "line", color: "#2a78d6" },
    signal: { label: "Signal", type: "line", color: "#e4572e" },
  },
  levels: [0],
  calc: function (bars, input, ta) {
    var src = ta.source(bars, input.source);
    var macd = ta.sub(ta.ema(src, input.fast), ta.ema(src, input.slow));
    var signal = ta.ema(macd, input.signal);
    return { macd: macd, signal: signal, hist: ta.sub(macd, signal) };
  },
});
