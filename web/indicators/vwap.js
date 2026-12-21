// Volume-weighted average price, starting over each session: the running
// sum of typical price (high + low + close) / 3 times volume, over the
// running volume. "Starts at" picks the session: the session open (a
// future's at 18:00 ET: ta.newSession; version 2 -- version 1 started
// futures over at midnight), or 9:30 ET, regular hours only (09:30-16:00
// ET, blank outside them; on daily bars the same as the session open).
// Nothing for a symbol with no volume (cash indices: SPX, NDX), whose bars
// report none. Built in (index.json).
indicator({
  name: "VWAP (session)",
  short: "VWAP",
  overlay: true,
  inputs: {
    start: { label: "Starts at", type: "choice", default: "Session open", options: ["Session open", "9:30 ET"] },
    source: { label: "Source", type: "source", default: "hlc3" },
  },
  plots: {
    vwap: { label: "VWAP", type: "line", color: "#1baf7a" },
  },
  calc: function (bars, input, ta) {
    var px = ta.source(bars, input.source), out = ta.nulls(bars.length), pv = 0, vol = 0;
    var intraday = bars.some(function (b) { return b.t.slice(11, 16) !== "00:00"; });
    if (input.start === "9:30 ET" && intraday) {
      var prevDay = null;
      for (var j = 0; j < bars.length; j++) {
        var hm = bars[j].t.slice(11, 16), day = bars[j].t.slice(0, 10);
        if (hm < "09:30" || hm >= "16:00") continue;   // outside regular hours: blank
        if (day !== prevDay) { pv = 0; vol = 0; prevDay = day; }
        pv += px[j] * bars[j].v;
        vol += bars[j].v;
        out[j] = vol > 0 ? pv / vol : null;
      }
      return { vwap: out };
    }
    var start = ta.newSession(bars);
    for (var i = 0; i < bars.length; i++) {
      if (start[i]) { pv = 0; vol = 0; }
      pv += px[i] * bars[i].v;
      vol += bars[i].v;
      out[i] = vol > 0 ? pv / vol : null;
    }
    return { vwap: out };
  },
});
