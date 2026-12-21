// Order flow: the arithmetic behind the order-flow cards (orderflow.js), kept
// free of the page so it can be tested (tests/js/orderflow.test.js). It
// works on a symbol's OWN prints, a future's contracts or a stock's shares,
// as /api/m/flow/stock serves them: one row per minute, each with its
// price levels, [price, ask, nearAsk, mid, nearBid, bid, none].
//
// Rules that are easy to undo:
//
//  - **Bought is at or near the ask, sold at or near the bid.** Mid and
//    no-quote prints are volume but never delta: splitting them would invent
//    a direction (the same rule as the aggressor-flow chart).
//  - **Everything is causal.** A bar's bias and its signs use only that bar
//    and the ones before it, so a finished session reads exactly as it did
//    live. Nothing here may look ahead.
//  - **A missing minute is not a quiet one.** Bars exist only where minutes
//    were recorded; a bar after a hole says so (`gapBefore`), and one short
//    of minutes says so (`short`).
//  - **Signs are found only at a recent high or low.** Flow in the middle of
//    a range is noise; the three signs are what a turn is made of, so they
//    are looked for where a turn would be.
(function () {
  "use strict";
  var OD = window.OpenDashboard = window.OpenDashboard || {};

  var MINUTE = 60000;
  // The bias flips when cumulative delta comes this share of a day's volume
  // off its extreme. On /ES that is about 10,000 contracts on a
  // 1.9M-contract day (measured 2026-11-13 and 11-16: 0.53%).
  var SHIFT_SHARE = 0.0055;
  // Signs: how many earlier bars set "usual" and the recent high and low.
  var LOOK = 20;
  var MIN_HISTORY = 8;
  var HEAVY_DELTA = 2;      // delta this many times the usual counts as heavy
  var DRY_VOLUME = 0.4;     // a new high or low on this share of usual volume
  // Row steps offered for the footprint, in ticks: ones that land on round
  // prices. A quarter tick (/ES) steps 0.25, 0.5, 1, 2, 5, 10...; any other
  // (a stock's cent) 1, 2, 5, 10...
  var STEPS = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
  var QUARTER_STEPS = [1, 2, 4, 8, 20, 40, 100, 200, 400, 1000, 2000, 4000];
  // A bar's drawn range leaves out this share of its volume at each end: a
  // late off-exchange print far from the market isn't where it traded.
  var TRIM = 0.005;

  function columnIndex(cols) {
    var ix = {};
    (cols || []).forEach(function (name, i) { ix[name] = i; });
    return ix;
  }

  function median(values) {
    if (!values.length) return 0;
    var s = values.slice().sort(function (a, b) { return a - b; });
    var mid = s.length >> 1;
    return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
  }

  /** The smallest step between two traded prices: 0.25 on /ES, 0.01 on a
   *  stock. 0.01 when there is nothing to tell from. */
  function tickOf(minuteList, ix) {
    var best = Infinity;
    minuteList.forEach(function (m) {
      for (var i = 1; i < m.levels.length; i++) {
        var d = m.levels[i][ix.price] - m.levels[i - 1][ix.price];
        if (d > 1e-9 && d < best) best = d;
      }
    });
    return isFinite(best) ? Math.round(best * 10000) / 10000 : 0.01;
  }

  /**
   * Minutes (oldest first) -> bars of `bucketMin` minutes, oldest first.
   * Each: { t0, n, buy, sell, unk, vol, delta, cvd, open, close, lo, hi,
   * loT, hiT, levels: Map(price -> [buy, sell, unk]), gapBefore, short }.
   * `close` is the last minute's recorded price when it has one, else that
   * minute's average traded price; `open` is the bar before's close when
   * the two touch, else the first minute's average. lo/hi are every traded
   * price, loT/hiT the same with the thin ends trimmed (TRIM). Prices are
   * null in a bar where nothing traded and nothing was quoted.
   */
  function buildBars(minuteList, ix, bucketMin) {
    var size = bucketMin * MINUTE;
    var bars = [];
    var cur = null;
    minuteList.forEach(function (m) {
      var t0 = Math.floor(m.minuteMs / size) * size;
      if (!cur || cur.t0 !== t0) {
        cur = { t0: t0, n: 0, buy: 0, sell: 0, unk: 0, vol: 0, delta: 0, cvd: 0, open: null, close: null,
                lo: null, hi: null, loT: null, hiT: null, levels: new Map(), gapBefore: false, short: false,
                first: null, dHi: 0, dLo: 0 };
        bars.push(cur);
      }
      cur.n++;
      var pv = 0, v = 0;
      m.levels.forEach(function (r) {
        var p = r[ix.price];
        var b = r[ix.ask] + r[ix.nearAsk], s = r[ix.bid] + r[ix.nearBid], u = r[ix.mid] + r[ix.none];
        var t = b + s + u;
        if (!t) return;
        var cell = cur.levels.get(p);
        if (!cell) { cell = [0, 0, 0]; cur.levels.set(p, cell); }
        cell[0] += b; cell[1] += s; cell[2] += u;
        cur.buy += b; cur.sell += s; cur.unk += u;
        pv += p * t; v += t;
        if (cur.lo === null || p < cur.lo) cur.lo = p;
        if (cur.hi === null || p > cur.hi) cur.hi = p;
      });
      // Delta's high and low within the bar, as seen at each minute's end:
      // the tape is kept per minute, so a turn inside one minute is missed.
      var d = cur.buy - cur.sell;
      if (d > cur.dHi) cur.dHi = d;
      if (d < cur.dLo) cur.dLo = d;
      var avg = v ? pv / v : null;
      if (cur.first === null && avg !== null) cur.first = avg;
      var last = typeof m.last === "number" ? m.last : avg;
      if (last !== null) cur.close = last;
    });
    var cvd = 0;
    bars.forEach(function (b, i) {
      var prev = bars[i - 1];
      b.vol = b.buy + b.sell + b.unk;
      b.delta = b.buy - b.sell;
      cvd += b.delta;
      b.cvd = cvd;
      b.gapBefore = !!prev && b.t0 - prev.t0 > size;
      b.short = b.n < bucketMin;
      var touching = prev && !b.gapBefore && prev.close !== null;
      b.open = touching ? prev.close : (b.first !== null ? b.first : b.close);
      if (b.close === null) b.close = b.open;
      trimRange(b);
      delete b.first;
    });
    return bars;
  }

  /** loT/hiT: the bar's range without the thinnest TRIM of volume at each
   *  end, but never narrower than its open and close. */
  function trimRange(b) {
    if (b.lo === null) { b.loT = b.hiT = null; return; }
    var prices = Array.from(b.levels.keys()).sort(function (x, y) { return x - y; });
    var cut = b.vol * TRIM;
    var acc = 0, lo = prices[0], hi = prices[prices.length - 1];
    for (var i = 0; i < prices.length; i++) {
      var c = b.levels.get(prices[i]);
      acc += c[0] + c[1] + c[2];
      if (acc > cut) { lo = prices[i]; break; }
    }
    acc = 0;
    for (var j = prices.length - 1; j >= 0; j--) {
      var d = b.levels.get(prices[j]);
      acc += d[0] + d[1] + d[2];
      if (acc > cut) { hi = prices[j]; break; }
    }
    b.loT = lo;
    b.hiT = hi;
  }

  /** 12,345 -> 12,000: two significant figures, so the size reads as a size. */
  function roundNice(n) {
    if (!(n > 0)) return 0;
    var mag = Math.pow(10, Math.max(0, Math.floor(Math.log10(n)) - 1));
    return Math.max(1, Math.round(n / mag) * mag);
  }

  /** The bias shift used when the member sets none: SHIFT_SHARE of the
   *  earlier day's volume, so it holds still through a live session; of
   *  this day's own when there is no earlier one. */
  function autoShift(priorVolume, bars) {
    var ref = priorVolume > 0 ? priorVolume : bars.reduce(function (a, b) { return a + b.vol; }, 0);
    return roundNice(ref * SHIFT_SHARE);
  }

  /**
   * Which side holds the bias at each bar: 1 buyers, -1 sellers, 0 not yet
   * decided. It flips when cumulative delta comes `shift` off the extreme it
   * reached under the present bias. Returns { bias: [per bar], flips:
   * [{ i, dir }] }.
   */
  function biasOf(bars, shift) {
    var bias = [], flips = [];
    var state = 0, hi = 0, lo = 0;
    bars.forEach(function (b, i) {
      var c = b.cvd;
      if (!(shift > 0)) { bias.push(0); return; }
      var next = state;
      if (state >= 0 && c > hi) hi = c;
      if (state <= 0 && c < lo) lo = c;
      if (state === 0) {
        if (c - lo >= shift) next = 1;
        else if (hi - c >= shift) next = -1;
      } else if (state === 1 && hi - c >= shift) next = -1;
      else if (state === -1 && c - lo >= shift) next = 1;
      if (next !== state) {
        state = next;
        hi = lo = c;
        flips.push({ i: i, dir: state });
      }
      bias.push(state);
    });
    return { bias: bias, flips: flips };
  }

  /**
   * The signs of a turn, oldest first: { i, kind, side, at }. `side` is
   * which way the sign leans (1 up, -1 down); `at` the high or low it was
   * seen at.
   *   absorb  heavy buying into a recent high that price didn't follow
   *           (or selling into a low): someone took the other side
   *   step    the other side arriving in force at that high or low, and
   *           price going with it
   *   dry     a new high or low on a fraction of the usual volume: nobody
   *           would trade there
   * "Usual" is the median of the LOOK bars before, and the high and low
   * are theirs too. A bar short of minutes, or with too little history,
   * gets none.
   */
  function findSigns(bars) {
    var out = [];
    for (var i = 0; i < bars.length; i++) {
      var b = bars[i];
      if (b.short || b.lo === null || b.open === null) continue;
      var prior = [];
      for (var j = i - 1; j >= 0 && prior.length < LOOK; j--) {
        if (bars[j + 1].gapBefore) break;   // a hole: what came before it isn't "recent"
        if (bars[j].lo !== null) prior.push(bars[j]);
      }
      if (prior.length < MIN_HISTORY) continue;
      var usualDelta = median(prior.map(function (p) { return Math.abs(p.delta); }));
      var usualVol = median(prior.map(function (p) { return p.vol; }));
      if (!(usualVol > 0)) continue;
      var hi = Math.max.apply(null, prior.map(function (p) { return p.hiT; }));
      var lo = Math.min.apply(null, prior.map(function (p) { return p.loT; }));
      var atHigh = b.hiT >= hi, atLow = b.loT <= lo;
      if (!atHigh && !atLow) continue;
      var move = b.close - b.open;
      var heavy = Math.abs(b.delta) >= HEAVY_DELTA * Math.max(usualDelta, 1) && b.vol >= usualVol;
      if (atHigh && heavy && b.delta > 0 && move <= 0) out.push({ i: i, kind: "absorb", side: -1, at: b.hiT });
      else if (atLow && heavy && b.delta < 0 && move >= 0) out.push({ i: i, kind: "absorb", side: 1, at: b.loT });
      else if (atHigh && heavy && b.delta < 0 && move < 0) out.push({ i: i, kind: "step", side: -1, at: b.hiT });
      else if (atLow && heavy && b.delta > 0 && move > 0) out.push({ i: i, kind: "step", side: 1, at: b.loT });
      else if (b.vol <= DRY_VOLUME * usualVol && atHigh !== atLow) {
        out.push({ i: i, kind: "dry", side: atHigh ? -1 : 1, at: atHigh ? b.hiT : b.loT });
      }
    }
    return out;
  }

  /**
   * The footprint of bars[from..to]: volume at each price, bought against
   * sold, bar by bar. Prices are grouped into rows of `step` (a whole number
   * of ticks, the smallest of STEPS giving at most `maxRows` rows), over
   * the bars' trimmed ranges; volume outside that is counted in `outside`,
   * not drawn. `win` ({ lo, hi }, optional) zooms the prices: exactly
   * that range, what's outside it simply off screen. Returns { step, rows
   * (prices, highest first), cols: [{ bar, cells: Map(row -> [buy, sell,
   * unk]), poc }], profile: Map(row -> [buy, sell, unk]), maxCell,
   * maxProfile, outside, fitLo, fitHi (the range unzoomed) }, or null with
   * nothing traded.
   */
  function footprint(bars, from, to, tick, maxRows, win) {
    var shown = bars.slice(Math.max(0, from), to + 1).filter(function (b) { return b.lo !== null; });
    if (!shown.length) return null;
    var lo = Math.min.apply(null, shown.map(function (b) { return b.loT; }));
    var hi = Math.max.apply(null, shown.map(function (b) { return b.hiT; }));
    // Zoomed prices: exactly the window asked for, traded in or not, and
    // what falls outside it is off screen, not "far from the market".
    var fitLo = lo, fitHi = hi;
    var zoomed = !!(win && win.hi > win.lo);
    if (zoomed) { lo = win.lo; hi = win.hi; }
    var loTick = Math.round(lo / tick), hiTick = Math.round(hi / tick);
    var steps = Math.round(tick * 100) === 25 ? QUARTER_STEPS : STEPS;
    var mult = steps[steps.length - 1];
    for (var k = 0; k < steps.length; k++) {
      if (Math.floor(hiTick / steps[k]) - Math.floor(loTick / steps[k]) + 1 <= maxRows) { mult = steps[k]; break; }
    }
    var rowOf = function (price) { return Math.floor(Math.round(price / tick) / mult + 1e-9); };
    var loRow = rowOf(lo), hiRow = rowOf(hi);
    var price = function (row) { return Math.round(row * mult * tick * 10000) / 10000; };
    var rows = [];
    for (var r = hiRow; r >= loRow; r--) rows.push(price(r));
    var profile = new Map();
    var maxCell = 0, outside = 0;
    var cols = shown.map(function (b) {
      var cells = new Map();
      b.levels.forEach(function (c, p) {
        var row = rowOf(p);
        if (row < loRow || row > hiRow) { if (!zoomed) outside += c[0] + c[1] + c[2]; return; }
        var key = price(row);
        var cell = cells.get(key);
        if (!cell) { cell = [0, 0, 0]; cells.set(key, cell); }
        var all = profile.get(key);
        if (!all) { all = [0, 0, 0]; profile.set(key, all); }
        for (var n = 0; n < 3; n++) { cell[n] += c[n]; all[n] += c[n]; }
      });
      var poc = null, best = 0;
      cells.forEach(function (c, key) {
        var t = c[0] + c[1] + c[2];
        if (t > best || (t === best && poc !== null && key > poc)) { best = t; poc = key; }
        if (t > maxCell) maxCell = t;
      });
      return { bar: b, cells: cells, poc: poc };
    });
    var maxProfile = 0;
    profile.forEach(function (c) { maxProfile = Math.max(maxProfile, c[0] + c[1] + c[2]); });
    return { step: price(1), rows: rows, cols: cols, profile: profile, maxCell: maxCell,
             maxProfile: Math.max(1, maxProfile), outside: outside, fitLo: fitLo, fitHi: fitHi };
  }

  /**
   * Each bar's `volAvg`: the average volume of the last n bars that traded,
   * up to and including it (fewer at the start), for the volume panel's
   * line. A bar where nothing traded (the recorder running before the
   * market, a pause) isn't counted, or it would drag the average to zero.
   */
  function volumeAverage(bars, n) {
    var last = [], sum = 0;
    bars.forEach(function (b) {
      if (b.vol > 0) {
        last.push(b.vol);
        sum += b.vol;
        if (last.length > n) sum -= last.shift();
      }
      b.volAvg = last.length ? sum / last.length : 0;
    });
    return bars;
  }

  // ---- range bars and large orders (server/prints.py) -------------------

  // Range sizes offered, in ticks. The auto one aims at about a bar per
  // recorded minute; estimated from the minutes' own ranges, which measured
  // within 3x of the real count (2026-11-16: /ES 16 ticks, 836 bars).
  var RANGE_TICKS = [2, 4, 5, 8, 10, 12, 16, 20, 25, 40, 50, 80, 100, 160, 200, 400, 500, 1000, 2000];

  /** The range sizes to offer, in ticks, with the auto one: { auto, choices }. */
  function rangeChoices(minuteList, ix, tick) {
    var path = 0;
    minuteList.forEach(function (m) {
      var lo = Infinity, hi = -Infinity;
      m.levels.forEach(function (r) {
        var t = r[ix.ask] + r[ix.nearAsk] + r[ix.mid] + r[ix.nearBid] + r[ix.bid] + r[ix.none];
        if (!t) return;
        if (r[ix.price] < lo) lo = r[ix.price];
        if (r[ix.price] > hi) hi = r[ix.price];
      });
      if (hi >= lo) path += (hi - lo) / tick;
    });
    var target = Math.max(1, minuteList.length);
    var at = RANGE_TICKS.length - 1;
    for (var i = 0; i < RANGE_TICKS.length; i++) {
      if (path / RANGE_TICKS[i] <= target) { at = i; break; }
    }
    return { auto: RANGE_TICKS[at], choices: RANGE_TICKS.slice(Math.max(0, at - 2), at + 3) };
  }

  /**
   * The server's range bars -> the bars buildBars makes, so the footprint
   * draws either. A range bar's range is its own (no trim: nothing away
   * from the quote gets into one). `off` is volume reported away from the
   * quote, counted but on no level. Cumulative delta runs from the first.
   */
  function fromRangeBars(list) {
    var cvd = 0;
    return list.map(function (r) {
      var levels = new Map();
      r.levels.forEach(function (l) { levels.set(l[0], [l[1], l[2], l[3]]); });
      var vol = r.buy + r.sell + r.unk;
      cvd += r.buy - r.sell;
      return { t0: r.t0, t1: r.t1, n: 1, buy: r.buy, sell: r.sell, unk: r.unk, off: r.off || 0, vol: vol,
               delta: r.buy - r.sell, cvd: cvd, open: r.open, close: r.close, lo: r.low, hi: r.high,
               loT: r.low, hiT: r.high, levels: levels, gapBefore: !!r.gapBefore, short: false,
               range: true, closed: r.closed !== false,
               // Exact, print by print (an older server sends neither).
               dHi: typeof r.dHigh === "number" ? r.dHigh : Math.max(0, r.buy - r.sell),
               dLo: typeof r.dLow === "number" ? r.dLow : Math.min(0, r.buy - r.sell) };
    });
  }

  /** A large order's label: what it was, never a direction it hadn't. One
   *  that isn't a trade at that moment says what its sale conditions call
   *  it (server/prints.py `tag`): package, avg, priced or late; late when
   *  it has none, only its distance from the quote. A package is a hedge
   *  once the options trade it fits is found beside it (`leg`). */
  var NOT_NOW = { "package": 1, avg: 1, priced: 1, late: 1 };
  function orderKind(o) {
    if (o.auction) return "auction";
    if (o.off && o.tag === "package" && o.leg) return "hedge";
    if (o.off) return NOT_NOW[o.tag] ? o.tag : "late";
    return o.side > 0 ? "bought" : o.side < 0 ? "sold" : "mid";
  }

  /** An option's name from its contract symbol (ROOT YYMMDD C|P strike x
   *  1000, 8 digits): "SPY 780C Sep 17 '27". */
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function contractName(contract, expiration, right, strike) {
    var root = String(contract || "").slice(0, -15) || String(contract || "");
    var d = String(expiration || "").split("-");
    var when = d.length === 3 ? MONTHS[parseInt(d[1], 10) - 1] + " " + parseInt(d[2], 10) + " '" + d[0].slice(2) : "";
    return root + " " + (+strike) + (right || "") + (when ? " " + when : "");
  }

  /** The size choices around the auto one: half, it, double, five times. */
  function sizeChoices(auto) {
    if (!(auto > 0)) return [];
    var nice = function (n) { return Math.max(1, roundNice(n)); };
    return [nice(auto / 2), auto, nice(auto * 2), nice(auto * 5)].filter(function (v, i, a) {
      return a.indexOf(v) === i;
    });
  }

  /** Decimals a price needs at this tick: 2 for 0.25 and 0.01, 0 for 1. */
  function decimalsOf(tick) {
    var s = String(Math.round(tick * 10000) / 10000);
    var dot = s.indexOf(".");
    return dot < 0 ? 0 : Math.max(2, s.length - dot - 1);
  }

  OD.orderflow = {
    columnIndex: columnIndex, median: median, tickOf: tickOf, buildBars: buildBars, roundNice: roundNice,
    autoShift: autoShift, biasOf: biasOf, findSigns: findSigns, footprint: footprint, volumeAverage: volumeAverage, decimalsOf: decimalsOf,
    rangeChoices: rangeChoices, fromRangeBars: fromRangeBars, orderKind: orderKind, contractName: contractName,
    sizeChoices: sizeChoices,
    RANGE_TICKS: RANGE_TICKS,
    SHIFT_SHARE: SHIFT_SHARE, LOOK: LOOK,
  };
})();
