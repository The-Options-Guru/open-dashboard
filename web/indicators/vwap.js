// Volume-weighted average price, starting over each session (a future's at
// 18:00 ET: ta.newSession; version 2 -- version 1 started futures over at
// midnight): the running sum of typical price (high + low + close) / 3
// times volume, over the running volume. Nothing for a symbol with no
// volume (cash indices: SPX, NDX), whose bars report none. Built in
// (index.json).
indicator({
  name: "VWAP (session)",
  short: "VWAP",
  overlay: true,
  inputs: {
    source: { label: "Source", type: "source", default: "hlc3" },
  },
  plots: {
    vwap: { label: "VWAP", type: "line", color: "#1baf7a" },
  },
  calc: function (bars, input, ta) {
    var px = ta.source(bars, input.source), start = ta.newSession(bars);
    var out = ta.nulls(bars.length), pv = 0, vol = 0;
    for (var i = 0; i < bars.length; i++) {
      if (start[i]) { pv = 0; vol = 0; }
      pv += px[i] * bars[i].v;
      vol += bars[i].v;
      out[i] = vol > 0 ? pv / vol : null;
    }
    return { vwap: out };
  },
});
