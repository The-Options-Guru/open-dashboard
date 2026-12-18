// What an indicator's code can call. Put in front of every indicator's code
// inside the sandbox's worker (web/js/indicators.js), and in front of the
// built-ins' tests (tests/test_indicators.py runs them under Node).
//
// An indicator is one call:
//
//   indicator({
//     name: "Simple moving average",     // shown in the list
//     short: "SMA",                      // shown on the chart
//     overlay: true,                     // on the price; false: its own pane
//     inputs: {                          // what the member can set
//       length: { label: "Length", type: "int", default: 20, min: 1, max: 1000 },
//       source: { label: "Source", type: "source", default: "close" },
//     },
//     plots: {                           // what it draws
//       sma: { label: "SMA", type: "line", color: "#f0a020" },
//     },
//     levels: [],                        // flat lines in its own pane: [30, 70]
//     calc: function (bars, input, ta) {
//       return { sma: ta.sma(ta.source(bars, input.source), input.length) };
//     },
//   });
//
// `bars` are {t, o, h, l, c, v}, oldest first, t in Eastern time
// ("2026-10-07T09:30:00"; a daily bar's at midnight). calc returns one array
// per plot, as long as `bars`, with null where there's no value yet.
//
// Input types: int, number (min, max, step), source (open, high, low,
// close, hl2, hlc3, ohlc4), bool, choice (options: [...]), anchor.
//
// An anchor is a bar the member clicks on the chart ("Set anchor"), kept
// for each symbol on its own: input.<key> is that bar's time
// ("2026-11-09T10:35:00"), or null when none is set for this symbol yet.
// It holds on any timeframe: ta.barAt(bars, input.anchor) is the bar it
// falls in (-1 when it's before the first bar). An anchored VWAP:
//
//   inputs: { anchor: { label: "Anchor", type: "anchor" } },
//   calc: function (bars, input, ta) {
//     var from = ta.barAt(bars, input.anchor);   // ...sum from there
//
// Plot types:
//   line, histogram, dots   a value per bar
//   markers    a shape on each bar whose value is true (or any number but
//               0): shape "circle" | "square" | "arrowUp" | "arrowDown",
//               position "aboveBar" | "belowBar" | "inBar", text (up to 12
//               characters). Pine's plotshape. On the candles when overlay;
//               otherwise on the indicator's first line.
//   background  shades each bar's column whose value is true (Pine's
//               bgcolor), in the plot's colour at `opacity` (0.15).
// Any plot may have offset: -5 (drawn 5 bars earlier; Pine's offset) and
// hidden: true (worked out but not drawn: a fill's edge, say).
//
// Colour per bar (Pine's color = cond ? a : b): calc may also return
// `colors: { <plot key>: ["#26a69a", null, ...] }`, "#rrggbb", "#rrggbbaa"
// or "rgba(r, g, b, a)"; null keeps the plot's own colour.
//
// A fuller example: a band with a cloud coloured by trend, and markers
// where the price closes outside it.
//
//   indicator({
//     name: "Band cloud", short: "BAND", overlay: true,
//     inputs: { length: { label: "Length", type: "int", default: 20, min: 2 } },
//     plots: {
//       upper: { label: "Upper", type: "line", color: "#2a78d6" },
//       lower: { label: "Lower", type: "line", color: "#2a78d6" },
//       mid:   { label: "Middle", type: "line", color: "#898781", hidden: true },
//       above: { label: "Closed above", type: "markers", shape: "arrowDown",
//                position: "aboveBar", color: "#e4572e" },
//     },
//     fills: [{ key: "cloud", from: "upper", to: "lower", color: "#2a78d6", opacity: 0.1 }],
//     calc: function (bars, input, ta) {
//       var close = ta.source(bars, "close");
//       var mid = ta.sma(close, input.length), dev = ta.stdev(close, input.length);
//       var upper = ta.add(mid, ta.mul(2, dev)), lower = ta.sub(mid, ta.mul(2, dev));
//       return {
//         upper: upper, lower: lower, mid: mid,
//         above: close.map(function (c, i) { return upper[i] !== null && c > upper[i]; }),
//         colors: { cloud: close.map(function (c, i) { return mid[i] === null ? null : c > mid[i] ? "#26a69a" : "#ef5350"; }) },
//       };
//     },
//   });
//
// Shading between two line plots (Pine's fill):
//   fills: [{ key: "cloud", from: "upper", to: "lower", color: "#2a78d6", opacity: 0.12 }]
// and `colors: { cloud: [...] }` colours it bar by bar.
//
// ta also has Pine's ta.* by name (rsi, atr, crossover, pivothigh,
// supertrend, ...): see below.

var ta = (function () {
  "use strict";

  function nulls(n) { var a = new Array(n); for (var i = 0; i < n; i++) a[i] = null; return a; }
  function ok(v) { return v !== null && v !== undefined && isFinite(v); }

  var lib = {
    nulls: nulls,

    // A bar's price: "close", "hl2", ...
    source: function (bars, name) {
      return bars.map(function (b) {
        switch (name) {
          case "open": return b.o;
          case "high": return b.h;
          case "low": return b.l;
          case "hl2": return (b.h + b.l) / 2;
          case "hlc3": return (b.h + b.l + b.c) / 3;
          case "ohlc4": return (b.o + b.h + b.l + b.c) / 4;
          case "volume": return b.v;
          default: return b.c;
        }
      });
    },

    // Simple average of the last n values; null until there are n.
    sma: function (xs, n) {
      var out = nulls(xs.length), sum = 0, count = 0;
      for (var i = 0; i < xs.length; i++) {
        if (!ok(xs[i])) { sum = 0; count = 0; continue; }
        sum += xs[i]; count++;
        if (count > n) { sum -= xs[i - n]; count = n; }
        if (count === n) out[i] = sum / n;
      }
      return out;
    },

    // Exponential average, alpha 2/(n+1), seeded with the first n values'
    // simple average (as thinkorswim and TradingView do).
    ema: function (xs, n) { return smoothed(xs, n, 2 / (n + 1)); },

    // Wilder's average (RSI, ATR): alpha 1/n, seeded the same way.
    rma: function (xs, n) { return smoothed(xs, n, 1 / n); },

    // Weighted average: the newest value weighs n, the oldest 1.
    wma: function (xs, n) {
      var out = nulls(xs.length), den = n * (n + 1) / 2;
      for (var i = n - 1; i < xs.length; i++) {
        var s = 0, good = true;
        for (var k = 0; k < n; k++) {
          var v = xs[i - k];
          if (!ok(v)) { good = false; break; }
          s += v * (n - k);
        }
        if (good) out[i] = s / den;
      }
      return out;
    },

    // Population standard deviation of the last n values (Bollinger Bands').
    stdev: function (xs, n) {
      var out = nulls(xs.length), mean = lib.sma(xs, n);
      for (var i = n - 1; i < xs.length; i++) {
        if (mean[i] === null) continue;
        var s = 0;
        for (var k = 0; k < n; k++) { var d = xs[i - k] - mean[i]; s += d * d; }
        out[i] = Math.sqrt(s / n);
      }
      return out;
    },

    highest: function (xs, n) { return windowed(xs, n, Math.max); },
    lowest: function (xs, n) { return windowed(xs, n, Math.min); },

    // The difference from n bars back (1 by default); null until there is one.
    // Pine's ta.change.
    change: function (xs, n) {
      n = n || 1;
      return xs.map(function (v, i) { return i >= n && ok(v) && ok(xs[i - n]) ? v - xs[i - n] : null; });
    },

    // True range: the bar's range, stretched to the previous close.
    tr: function (bars) {
      return bars.map(function (b, i) {
        if (!i) return b.h - b.l;
        var pc = bars[i - 1].c;
        return Math.max(b.h - b.l, Math.abs(b.h - pc), Math.abs(b.l - pc));
      });
    },

    // The trading day each bar belongs to ("2026-11-10"). A future's session
    // starts at 18:00 ET the evening before, so its evening bars count to
    // the next day; a stock's, and any daily bar's, is its own date.
    // Futures are told by their bars: only they trade from 20:00 to 04:00.
    sessionDay: function (bars) {
      // (A daily bar's midnight stamp isn't a trading time.)
      var futures = bars.some(function (b) {
        var hm = b.t.slice(11, 16);
        return hm !== "00:00" && (hm >= "20:00" || hm < "04:00");
      });
      return bars.map(function (b) {
        var d = b.t.slice(0, 10);
        return futures && b.t.slice(11, 16) >= "18:00" ? nextDay(d) : d;
      });
    },

    // Whether each bar opens a new session (its trading day differs from
    // the one before: ta.sessionDay).
    newSession: function (bars) {
      var day = lib.sessionDay(bars);
      return bars.map(function (b, i) { return !i || day[i] !== day[i - 1]; });
    },

    // Whether each bar opens a new "week" | "month" | "quarter" | "year",
    // by trading day (a future's Sunday evening opens Monday's week).
    newPeriod: function (bars, period) {
      var key = lib.sessionDay(bars).map(function (d) {
        if (period === "week") return mondayOf(d);
        if (period === "month") return d.slice(0, 7);
        if (period === "quarter") return d.slice(0, 4) + "Q" + Math.floor((+d.slice(5, 7) - 1) / 3);
        if (period === "year") return d.slice(0, 4);
        return d;
      });
      return bars.map(function (b, i) { return !i || key[i] !== key[i - 1]; });
    },

    // The bar a time falls in: the last bar starting at or before it, -1
    // when it's before the first bar or missing. An anchor's bar.
    barAt: function (bars, t) {
      if (typeof t !== "string" || !bars.length || t < bars[0].t) return -1;
      var lo = 0, hi = bars.length - 1;
      while (lo < hi) {
        var mid = (lo + hi + 1) >> 1;
        if (bars[mid].t <= t) lo = mid; else hi = mid - 1;
      }
      return lo;
    },

    // Arithmetic on series, value by value: either side may be an array or a
    // plain number, and null on either side gives null. (In JavaScript,
    // 2 * anArray is NaN, not Pine's series math: use ta.mul(2, anArray).)
    add: function (a, b) { return arith(a, b, function (x, y) { return x + y; }); },
    sub: function (a, b) { return arith(a, b, function (x, y) { return x - y; }); },
    mul: function (a, b) { return arith(a, b, function (x, y) { return x * y; }); },
    div: function (a, b) { return arith(a, b, function (x, y) { return y === 0 ? null : x / y; }); },

    // -- Pine Script's ta.* by its names, computed as TradingView does ----------
    // Series are arrays as long as the bars; b may also be a plain number
    // where Pine allows one (ta.crossover(rsi, 70)).

    // Wilder's RSI (Pine's ta.rsi).
    rsi: function (xs, n) {
      var ch = lib.change(xs);
      var up = smoothed(ch.map(function (d) { return d === null ? null : Math.max(d, 0); }), n, 1 / n);
      var down = smoothed(ch.map(function (d) { return d === null ? null : Math.max(-d, 0); }), n, 1 / n);
      return up.map(function (u, i) {
        if (u === null || down[i] === null) return null;
        return down[i] === 0 ? 100 : 100 - 100 / (1 + u / down[i]);
      });
    },

    // Average true range: Wilder's average of the true range (ta.atr).
    atr: function (bars, n) { return smoothed(lib.tr(bars), n, 1 / n); },

    // The change from n bars back (ta.mom), and as a percent of then (ta.roc).
    mom: function (xs, n) { return lib.change(xs, n); },
    roc: function (xs, n) {
      return xs.map(function (v, i) {
        return i >= n && ok(v) && ok(xs[i - n]) && xs[i - n] !== 0 ? 100 * (v - xs[i - n]) / xs[i - n] : null;
      });
    },

    // The sum of the last n values (math.sum).
    sum: function (xs, n) {
      var s = lib.sma(xs, n);
      return s.map(function (v) { return v === null ? null : v * n; });
    },

    // Mean absolute deviation from the n-bar average (ta.dev).
    dev: function (xs, n) {
      var out = nulls(xs.length), mean = lib.sma(xs, n);
      for (var i = n - 1; i < xs.length; i++) {
        if (mean[i] === null) continue;
        var s = 0;
        for (var k = 0; k < n; k++) s += Math.abs(xs[i - k] - mean[i]);
        out[i] = s / n;
      }
      return out;
    },

    // Commodity channel index (ta.cci): (x - average) / (0.015 x mean deviation).
    cci: function (xs, n) {
      var mean = lib.sma(xs, n), d = lib.dev(xs, n);
      return xs.map(function (v, i) {
        return mean[i] === null || !d[i] ? null : (v - mean[i]) / (0.015 * d[i]);
      });
    },

    // Stochastic %K (ta.stoch): where x sits in the n-bar high-low range, 0-100.
    stoch: function (xs, highs, lows, n) {
      var hh = lib.highest(highs, n), ll = lib.lowest(lows, n);
      return xs.map(function (v, i) {
        if (hh[i] === null || ll[i] === null || !ok(v)) return null;
        var range = hh[i] - ll[i];
        return range === 0 ? null : 100 * (v - ll[i]) / range;
      });
    },

    // Volume-weighted average (ta.vwma): sma(x * volume) / sma(volume).
    vwma: function (xs, vols, n) {
      var pv = lib.sma(xs.map(function (v, i) { return ok(v) && ok(vols[i]) ? v * vols[i] : null; }), n);
      var vv = lib.sma(vols, n);
      return pv.map(function (p, i) { return p === null || !vv[i] ? null : p / vv[i]; });
    },

    // Hull moving average (ta.hma): wma(2 wma(n/2) - wma(n), sqrt(n)).
    hma: function (xs, n) {
      var half = lib.wma(xs, Math.floor(n / 2)), full = lib.wma(xs, n);
      var diff = half.map(function (h, i) { return h === null || full[i] === null ? null : 2 * h - full[i]; });
      return lib.wma(diff, Math.floor(Math.sqrt(n)));
    },

    // Least-squares line through the last n values, read at the newest bar
    // less `offset` (ta.linreg).
    linreg: function (xs, n, offset) {
      offset = offset || 0;
      var out = nulls(xs.length);
      for (var i = n - 1; i < xs.length; i++) {
        var sx = 0, sy = 0, sxy = 0, sxx = 0, good = true;
        for (var k = 0; k < n; k++) {
          var y = xs[i - n + 1 + k];
          if (!ok(y)) { good = false; break; }
          sx += k; sy += y; sxy += k * y; sxx += k * k;
        }
        if (!good) continue;
        var slope = (n * sxy - sx * sy) / (n * sxx - sx * sx || 1);
        var icept = (sy - slope * sx) / n;
        out[i] = icept + slope * (n - 1 - offset);
      }
      return out;
    },

    // a crossed above b on this bar (ta.crossover), below (ta.crossunder),
    // either way (ta.cross): true or false per bar.
    crossover: function (a, b) { return crossed(a, b, 1); },
    crossunder: function (a, b) { return crossed(a, b, -1); },
    cross: function (a, b) { return crossed(a, b, 0); },

    // Higher than every one of the n before it (ta.rising); lower (ta.falling).
    rising: function (xs, n) { return beyond(xs, n, 1); },
    falling: function (xs, n) { return beyond(xs, n, -1); },

    // Bars since the condition was last true; null before it ever was
    // (ta.barssince).
    barssince: function (conds) {
      var last = null;
      return conds.map(function (c, i) { if (c) last = i; return last === null ? null : i - last; });
    },

    // x when the condition was last true (occurrence 0), or the time before
    // that (1, ...) (ta.valuewhen).
    valuewhen: function (conds, xs, occurrence) {
      occurrence = occurrence || 0;
      var seen = [];
      return conds.map(function (c, i) {
        if (c) seen.push(xs[i]);
        var at = seen.length - 1 - occurrence;
        return at >= 0 && ok(seen[at]) ? seen[at] : null;
      });
    },

    // A pivot high: a value higher than the `left` before it and the `right`
    // after it. As in Pine (ta.pivothigh), it's known only `right` bars
    // later, so the value is reported on that bar, not the pivot's own.
    pivothigh: function (xs, left, right) { return pivot(xs, left, right, 1); },
    pivotlow: function (xs, left, right) { return pivot(xs, left, right, -1); },

    // Supertrend (ta.supertrend): {line, direction}; direction -1 while the
    // line is below the price (an uptrend), 1 while above, as Pine's.
    supertrend: function (bars, factor, n) {
      var atr = lib.atr(bars, n), size = bars.length;
      var line = nulls(size), dir = nulls(size);
      var upper = null, lower = null;
      for (var i = 0; i < size; i++) {
        if (atr[i] === null) continue;
        var src = (bars[i].h + bars[i].l) / 2, prevClose = i ? bars[i - 1].c : bars[i].c;
        var up = src + factor * atr[i], lo = src - factor * atr[i];
        var prevUpper = upper, prevLower = lower;
        lower = prevLower === null || lo > prevLower || prevClose < prevLower ? lo : prevLower;
        upper = prevUpper === null || up < prevUpper || prevClose > prevUpper ? up : prevUpper;
        var d;
        if (i === 0 || atr[i - 1] === null) d = 1;
        else if (line[i - 1] === prevUpper) d = bars[i].c > upper ? -1 : 1;
        else d = bars[i].c < lower ? 1 : -1;
        dir[i] = d;
        line[i] = d === -1 ? lower : upper;
      }
      return { line: line, direction: dir };
    },

    // Nulls (Pine's na) as `fill` (0 by default) (nz).
    // The average of its arguments, series or numbers, value by value
    // (math.avg; Pine v4's avg).
    avg: function () {
      var args = Array.prototype.slice.call(arguments);
      var sum = args.reduce(function (s, a) { return s === null ? a : lib.add(s, a); }, null);
      return lib.div(sum, args.length);
    },

    // Whether a value is missing (na).
    na: function (v) { return !ok(v); },

    // A single value too, as Pine's: ta.nz(val[i - 1]).
    nz: function (xs, fill) {
      fill = fill === undefined ? 0 : fill;
      if (!Array.isArray(xs)) return ok(xs) ? xs : fill;
      return xs.map(function (v) { return ok(v) ? v : fill; });
    },
  };
  return lib;

  function at(b, i) { return typeof b === "number" ? b : b[i]; }

  function dayShift(d, n) {
    var t = new Date(Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) + n * 86400000);
    return t.toISOString().slice(0, 10);
  }
  function nextDay(d) { return dayShift(d, 1); }
  function mondayOf(d) {
    var wd = new Date(Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10))).getUTCDay();
    return dayShift(d, -((wd + 6) % 7));
  }

  function arith(a, b, op) {
    var n = Array.isArray(a) ? a.length : Array.isArray(b) ? b.length : 1;
    var out = nulls(n);
    for (var i = 0; i < n; i++) {
      var x = at(a, i), y = at(b, i);
      if (ok(x) && ok(y)) { var r = op(x, y); out[i] = ok(r) ? r : null; }
    }
    return out;
  }

  function crossed(a, b, way) {
    return a.map(function (v, i) {
      if (!i) return false;
      var now = at(b, i), then = at(b, i - 1), prev = a[i - 1];
      if (!ok(v) || !ok(now) || !ok(prev) || !ok(then)) return false;
      var over = v > now && prev <= then, under = v < now && prev >= then;
      return way > 0 ? over : way < 0 ? under : over || under;
    });
  }

  function beyond(xs, n, way) {
    return xs.map(function (v, i) {
      if (i < n || !ok(v)) return false;
      for (var k = 1; k <= n; k++) {
        var p = xs[i - k];
        if (!ok(p) || (way > 0 ? v <= p : v >= p)) return false;
      }
      return true;
    });
  }

  function pivot(xs, left, right, way) {
    var out = nulls(xs.length);
    for (var i = left; i + right < xs.length; i++) {
      var v = xs[i], is = ok(v);
      for (var k = 1; is && k <= left; k++) is = ok(xs[i - k]) && (way > 0 ? v > xs[i - k] : v < xs[i - k]);
      for (k = 1; is && k <= right; k++) is = ok(xs[i + k]) && (way > 0 ? v >= xs[i + k] : v <= xs[i + k]);
      if (is) out[i + right] = v;
    }
    return out;
  }

  function smoothed(xs, n, alpha) {
    var out = nulls(xs.length), prev = null, seed = 0, count = 0;
    for (var i = 0; i < xs.length; i++) {
      var v = xs[i];
      if (!ok(v)) continue;
      if (prev === null) {
        seed += v; count++;
        if (count === n) { prev = seed / n; out[i] = prev; }
        continue;
      }
      prev = alpha * v + (1 - alpha) * prev;
      out[i] = prev;
    }
    return out;
  }

  function windowed(xs, n, pick) {
    var out = nulls(xs.length);
    for (var i = n - 1; i < xs.length; i++) {
      var best = null;
      for (var k = 0; k < n; k++) {
        var v = xs[i - k];
        if (!ok(v)) { best = null; break; }
        best = best === null ? v : pick(best, v);
      }
      out[i] = best;
    }
    return out;
  }
})();

// The indicator the code defines; read by whoever ran it.
var defined = null;
function indicator(def) { defined = def; }
