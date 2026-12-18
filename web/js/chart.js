// The price chart every tab draws with: candles, volume, level lines and the
// member's indicators, on TradingView's Lightweight Charts
// (web/vendor/lightweight-charts, loaded by index.html before this).
//
//   var chart = ODChart.create(container, {growPanes: true})
//   chart.setBars(payload)        /api/chart/bars's answer
//   chart.setLevels([{price, color, title, solid}])   color: a token name ("--pos");
//                                 dashed unless `solid`
//   chart.showSessions(n)         zoom to the last n sessions (intraday)
//   chart.pick("Click a bar ...")  the next bar clicked: a promise of {t, price}
//                                 (price where the click was, on the price
//                                 pane; null elsewhere); rejects on Esc
//   "odc:bars" on chart.container  new bars are on the chart
//   chart.onClick = fn(param)     a click that isn't answering a pick
//                                 (web/js/drawings.js selects with it)
//
// ODChart.settings is the member's chart settings (server/charts.py),
// shared by every chart on the page: the Chart tab and the GEX tab's price
// chart read the same timeframe and indicators. ODChart.toolbar draws the
// timeframe picker that changes them.
//
// Times: bars carry Eastern wall-clock times ("2026-10-07T09:30:00"). The
// library shows times in UTC, so each is handed over as if it were UTC, and
// the axis reads in Eastern time on any PC.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var LWC = window.LightweightCharts;
  var PRESETS = ["1m", "5m", "15m", "30m", "1h", "4h", "1D", "1W", "1M"];
  var TF_RE = /^\s*(\d{1,3})\s*([mhDWM])\s*$/;

  // The colour tokens are set on .viz-root (css/app.css), not :root.
  function token(name) {
    var root = document.querySelector(".viz-root") || document.documentElement;
    return getComputedStyle(root).getPropertyValue(name).trim() || name;
  }

  function color(c) { return c && c.indexOf("--") === 0 ? token(c) : c; }

  function toTime(t) {
    return Date.UTC(+t.slice(0, 4), +t.slice(5, 7) - 1, +t.slice(8, 10),
                    +t.slice(11, 13) || 0, +t.slice(14, 16) || 0) / 1000;
  }

  function fmt(v, digits) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    return v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function fmtCompact(v) {
    var a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toFixed(2) + "B";
    if (a >= 1e6) return (v / 1e6).toFixed(2) + "M";
    if (a >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(Math.round(v));
  }

  // "5m", "2h", "1D": as server/charts.py (core/bars.py) labels it, or null.
  function parseTf(text) {
    var m = TF_RE.exec(String(text || ""));
    if (!m) return null;
    var n = +m[1], unit = m[2];
    if (n < 1) return null;
    if (unit === "h") { n *= 60; unit = "m"; }
    if (unit === "m" && n > 390) return null;
    if (unit !== "m" && n > (unit === "D" ? 20 : 12)) return null;
    return unit === "m" && n % 60 === 0 ? n / 60 + "h" : n + unit;
  }

  function themeOptions() {
    return {
      layout: {
        background: { type: "solid", color: "transparent" },
        textColor: token("--text-secondary"),
        fontFamily: getComputedStyle(document.body).fontFamily,
        fontSize: 11,
        panes: { separatorColor: token("--grid"), separatorHoverColor: token("--axis") },
      },
      grid: { vertLines: { color: token("--grid") }, horzLines: { color: token("--grid") } },
      rightPriceScale: { borderColor: token("--axis") },
      timeScale: { borderColor: token("--axis") },
      crosshair: {
        vertLine: { color: token("--text-muted"), labelBackgroundColor: token("--text-secondary") },
        horzLine: { color: token("--text-muted"), labelBackgroundColor: token("--text-secondary") },
      },
    };
  }

  function sortMarkers(ms) { return ms.sort(function (a, b) { return a.time - b.time; }); }

  // Drawing the library has no series for, under an indicator's lines: the
  // band between two of them (Pine's fill), and shaded bar columns (bgcolor).
  // A series primitive (Lightweight Charts' plugin interface), on `series`'s
  // price scale.
  //   spec: {a, b, color, colors, opacity}   the band from a to b
  //         {columns: [{on, color, colors, opacity}]}
  function Shade(chart, times, spec, series) {
    this.chart = chart;
    this.times = times;
    this.spec = spec;
    this.series = series;
    var self = this;
    this.views = [{
      zOrder: function () { return "bottom"; },
      renderer: function () {
        return {
          draw: function () {},
          drawBackground: function (target) { target.useBitmapCoordinateSpace(function (scope) { self.paint(scope); }); },
        };
      },
    }];
  }
  Shade.prototype.paneViews = function () { return this.views; };
  Shade.prototype.updateAllViews = function () {};
  Shade.prototype.paint = function (scope) {
    var ctx = scope.context, hr = scope.horizontalPixelRatio, vr = scope.verticalPixelRatio;
    var ts = this.chart.timeScale(), series = this.series, spec = this.spec, times = this.times;
    var range = ts.getVisibleLogicalRange();
    if (!range) return;
    var from = Math.max(0, Math.floor(range.from) - 1), to = Math.min(times.length - 1, Math.ceil(range.to) + 1);
    function x(i) { var c = ts.timeToCoordinate(times[i]); return c === null ? null : c * hr; }
    function y(v) { var c = series.priceToCoordinate(v); return c === null ? null : c * vr; }
    function good(v) { return v !== null && v !== undefined && isFinite(v); }
    if (spec.columns) {
      var half = Math.max(1, ts.options().barSpacing * hr / 2);
      spec.columns.forEach(function (col) {
        ctx.globalAlpha = col.opacity;
        for (var i = from; i <= to; i++) {
          var on = col.on[i];
          if (on === null || on === undefined || on === 0 || on === false) continue;
          var cx = x(i);
          if (cx === null) continue;
          ctx.fillStyle = (col.colors && col.colors[i]) || col.color;
          ctx.fillRect(Math.round(cx - half), 0, Math.ceil(half * 2), scope.bitmapSize.height);
        }
      });
    } else {
      ctx.globalAlpha = spec.opacity;
      for (var k = from; k < to; k++) {
        var a0 = spec.a[k], b0 = spec.b[k], a1 = spec.a[k + 1], b1 = spec.b[k + 1];
        if (!good(a0) || !good(b0) || !good(a1) || !good(b1)) continue;
        var x0 = x(k), x1 = x(k + 1);
        if (x0 === null || x1 === null) continue;
        ctx.fillStyle = (spec.colors && spec.colors[k + 1]) || spec.color;
        ctx.beginPath();
        ctx.moveTo(x0, y(a0)); ctx.lineTo(x1, y(a1)); ctx.lineTo(x1, y(b1)); ctx.lineTo(x0, y(b0));
        ctx.closePath();
        ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
  };

  var charts = [];
  if (window.matchMedia) {
    var dark = window.matchMedia("(prefers-color-scheme: dark)");
    var retheme = function () { charts.forEach(function (c) { c.retheme(); }); };
    if (dark.addEventListener) dark.addEventListener("change", retheme);
  }

  // options.growPanes: grow the chart by PANE_PX for each indicator pane
  // below the price, rather than squeezing them into its height.
  var PANE_PX = 100;

  function create(container, options) {
    options = options || {};
    container.classList.add("odc");
    var host = el("div", "odc-host");
    var legend = el("div", "odc-legend");
    container.appendChild(host);
    container.appendChild(legend);

    var chart = LWC.createChart(host, Object.assign(themeOptions(), {
      autoSize: true,
      localization: { priceFormatter: function (p) { return fmt(p, 2); } },
    }));
    var candles = chart.addSeries(LWC.CandlestickSeries, {
      priceLineVisible: false,
    });
    var volume = null;
    var levels = [], levelLines = [];
    var bars = [], intraday = true, symbol = "", tfLabel = "";
    var offHours = null;   // the shade behind extended-hours bars, when shown

    function candleColors() {
      var up = token("--pos"), down = token("--neg");
      candles.applyOptions({ upColor: up, downColor: down, borderUpColor: up, borderDownColor: down,
                             wickUpColor: up, wickDownColor: down });
    }
    candleColors();

    function volumeColor(b) { return color(b.c >= b.o ? "--pos" : "--neg") + "66"; }

    // Indicators on the chart (setIndicators): what they drew, for the legend.
    var indicators = [], indSeries = [], candlePlugins = [];

    function showLegend(bar) {
      legend.innerHTML = "";
      var head = el("span", "odc-legend-title", symbol + (tfLabel ? " · " + tfLabel : ""));
      legend.appendChild(head);
      if (!bar) return;
      [["O", bar.o], ["H", bar.h], ["L", bar.l], ["C", bar.c]].forEach(function (kv) {
        var item = el("span", "odc-legend-item");
        item.appendChild(el("span", "odc-legend-key", kv[0]));
        item.appendChild(el("span", "", fmt(kv[1], 2)));
        legend.appendChild(item);
      });
      // Cash indices report no volume at all: no "V 0" that reads as a reading.
      if (bar.v > 0) {
        var v = el("span", "odc-legend-item");
        v.appendChild(el("span", "odc-legend-key", "V"));
        v.appendChild(el("span", "", fmtCompact(bar.v)));
        legend.appendChild(v);
      }
      var at = indexOf[toTime(bar.t)];
      if (indicators.length) {
        var line = el("div", "odc-legend-inds");
        indicators.forEach(function (ind) {
          var item = el("span", "odc-legend-item");
          item.appendChild(el("span", "odc-legend-key", ind.label));
          ind.plots.forEach(function (p) {
            if (p.type === "markers" || p.type === "background" || p.empty) return;
            var v = p.values[at];
            var val = el("span", "odc-legend-val", v === null || v === undefined ? "—" : fmt(v, 2));
            val.style.color = p.color;
            item.appendChild(val);
          });
          line.appendChild(item);
        });
        legend.appendChild(line);
      }
    }

    var pendingZoom = null;
    if (window.ResizeObserver) {
      new ResizeObserver(function () {
        if (pendingZoom && host.clientWidth) api.showSessions(pendingZoom.n);
      }).observe(host);
    }

    var byTime = {}, indexOf = {};

    // Picking a bar (api.pick): an anchor now, drawings later.
    var picking = null;     // {resolve, reject, banner, onKey}
    function endPick(why) {
      if (!picking) return;
      var p = picking;
      picking = null;
      p.banner.remove();
      container.classList.remove("odc-picking");
      document.removeEventListener("keydown", p.onKey);
      if (why) p.reject(new Error(why));
      return p;
    }
    chart.subscribeClick(function (param) {
      if (!picking) { if (api.onClick) api.onClick(param); return; }
      if (!param || param.time === undefined) return;
      var bar = byTime[param.time];
      if (!bar) return;
      var onPrice = param.point && !param.paneIndex;
      var price = onPrice ? candles.coordinateToPrice(param.point.y) : null;
      endPick().resolve({ t: bar.t, price: price === null || !isFinite(price) ? null : price });
    });

    chart.subscribeCrosshairMove(function (param) {
      var bar = param && param.time !== undefined ? byTime[param.time] : null;
      showLegend(bar || bars[bars.length - 1]);
    });

    function clearIndicators() {
      indSeries.forEach(function (s) { chart.removeSeries(s); });   // their plugins go with them
      indSeries = [];
      candlePlugins.forEach(function (pl) { pl.detach(); });
      candlePlugins = [];
      while (chart.panes().length > 1) chart.removePane(chart.panes().length - 1);
      indicators = [];
    }

    function drawLevels() {
      levelLines.forEach(function (l) { candles.removePriceLine(l); });
      levelLines = levels.filter(function (l) { return l.price !== null && l.price !== undefined && isFinite(l.price); })
        .map(function (l) {
          return candles.createPriceLine({
            price: l.price, color: color(l.color), lineWidth: 1,
            lineStyle: l.solid ? LWC.LineStyle.Solid : LWC.LineStyle.Dashed,
            axisLabelVisible: true, title: l.title || "",
          });
        });
    }

    var api = {
      chart: chart,
      candles: candles,
      container: container,
      bars: function () { return bars; },
      symbol: function () { return symbol; },

      pick: function (prompt) {
        endPick("cancelled");
        return new Promise(function (resolve, reject) {
          var banner = el("div", "odc-pick");
          banner.appendChild(el("span", "", prompt));
          var cancel = el("button", "odc-tf", "Cancel");
          cancel.type = "button";
          cancel.addEventListener("click", function () { endPick("cancelled"); });
          banner.appendChild(cancel);
          var onKey = function (e) { if (e.key === "Escape") endPick("cancelled"); };
          picking = { resolve: resolve, reject: reject, banner: banner, onKey: onKey };
          container.appendChild(banner);
          container.classList.add("odc-picking");
          document.addEventListener("keydown", onKey);
        });
      },

      setBars: function (payload) {
        var next = (payload && payload.bars) || [];
        // Another symbol or timeframe: drop the old bars' indicator lines
        // first. The library counts bar positions across every series, so
        // lines still on the old times would put showSessions' zoom in the
        // wrong place, and swapping them afterwards can leave 2 bars on
        // screen. onBars below draws them again on the new bars.
        var switched = (payload && payload.symbol || "") !== symbol || (payload && payload.tf || "") !== tfLabel;
        if (switched || (next.length && bars.length && next[0].t !== bars[0].t)) clearIndicators();
        if (switched) endPick("the chart changed");
        // A price scale dragged by hand stops autoscaling, and SPX's range
        // would leave SPY's candles off screen: scale to the new bars.
        // Bars refreshed on the same symbol and timeframe keep the hand scale.
        if (switched) candles.priceScale().applyOptions({ autoScale: true });
        bars = next;
        symbol = (payload && payload.symbol) || "";
        tfLabel = (payload && payload.tf) || "";
        intraday = !payload || payload.intraday !== false;
        chart.applyOptions({ timeScale: { timeVisible: intraday, secondsVisible: false } });
        byTime = {};
        indexOf = {};
        candles.setData(bars.map(function (b, i) {
          var t = toTime(b.t);
          byTime[t] = b;
          indexOf[t] = i;
          return { time: t, open: b.o, high: b.h, low: b.l, close: b.c };
        }));
        var hasVolume = bars.some(function (b) { return b.v > 0; });
        if (hasVolume && !volume) {
          // On the price pane, along its bottom fifth, on a scale of its own.
          volume = chart.addSeries(LWC.HistogramSeries, {
            priceScaleId: "volume", priceFormat: { type: "volume" },
            priceLineVisible: false, lastValueVisible: false,
          });
          volume.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
        } else if (!hasVolume && volume) {
          chart.removeSeries(volume);
          volume = null;
        }
        if (volume) {
          volume.setData(bars.map(function (b) {
            return { time: toTime(b.t), value: b.v > 0 ? b.v : 0, color: volumeColor(b) };
          }));
        }
        // Pre-market and after-hours bars on a faint background, as
        // thinkorswim shades them.
        if (offHours) { candles.detachPrimitive(offHours); offHours = null; }
        if (intraday && payload && payload.extended) {
          var off = bars.map(function (b) { var hm = b.t.slice(11, 16); return hm < "09:30" || hm >= "16:00"; });
          if (off.some(Boolean)) {
            offHours = new Shade(chart, bars.map(function (b) { return toTime(b.t); }),
                                 { columns: [{ on: off, color: token("--text-secondary"), opacity: 0.08 }] }, candles);
            candles.attachPrimitive(offHours);
          }
        }
        showLegend(bars[bars.length - 1]);
        if (api.onBars) api.onBars(bars, payload);
        container.dispatchEvent(new CustomEvent("odc:bars"));
      },

      setLevels: function (list) {
        levels = list || [];
        drawLevels();
      },

      // Indicators worked out for the bars on screen (web/js/indicators.js):
      //   [{label, overlay, levels: [30, 70],
      //     plots: [{key, type, color, values: [..], colors: [..] or null,
      //              shape, position, text, opacity}],   (markers, background)
      //     fills: [{from, to, color, colors, opacity}]}]
      // values line up with the bars, null where there's none. An overlay
      // shares the price's scale; any other gets a pane of its own below.
      setIndicators: function (list) {
        clearIndicators();
        indicators = list || [];
        // A plot with no value on any bar (bands switched off) stays out of the legend.
        indicators.forEach(function (ind) {
          ind.plots.forEach(function (p) {
            p.empty = !p.values.some(function (v) { return v !== null && v !== undefined; });
          });
        });
        var nextPane = 1;
        var times = bars.map(function (b) { return toTime(b.t); });
        var candleMarkers = [], candleShades = [];
        indicators.forEach(function (ind) {
          var pane = ind.overlay ? 0 : nextPane++;
          var byKey = {}, first = null, markers = [], shades = [];
          ind.plots.forEach(function (p) {
            if (p.type === "markers") { markers.push(p); return; }
            if (p.type === "background") { shades.push(p); return; }
            var opts = { color: p.color, priceLineVisible: false, lastValueVisible: !ind.overlay,
                         crosshairMarkerVisible: false };
            if (p.type !== "histogram") opts.lineWidth = 2;
            if (p.type === "dots") { opts.lineVisible = false; opts.pointMarkersVisible = true; opts.pointMarkersRadius = 1.5; }
            var s = chart.addSeries(p.type === "histogram" ? LWC.HistogramSeries : LWC.LineSeries, opts, pane);
            s.setData(times.map(function (t, i) {
              var v = p.values[i];
              if (v === null || v === undefined) return { time: t };
              var c = p.colors && p.colors[i];
              return c ? { time: t, value: v, color: c } : { time: t, value: v };
            }));
            if (!first) {
              first = s;
              (ind.levels || []).forEach(function (lv) {
                s.createPriceLine({ price: lv, color: token("--text-muted"), lineWidth: 1,
                                    lineStyle: LWC.LineStyle.Dotted, axisLabelVisible: false });
              });
            }
            byKey[p.key] = { series: s, plot: p };
            indSeries.push(s);
          });
          // Fills between two of its lines, drawn under them.
          // A fill's edge may be a hidden plot (values only): it's drawn on
          // the other edge's line, whose price scale they share.
          (ind.edges || []).forEach(function (p) { byKey[p.key] = byKey[p.key] || { plot: p }; });
          (ind.fills || []).forEach(function (f) {
            var a = byKey[f.from], b = byKey[f.to];
            var on = a && a.series ? a : b && b.series ? b : null;
            if (!a || !b || !on) return;
            on.series.attachPrimitive(new Shade(chart, times, { a: a.plot.values, b: b.plot.values,
              color: f.color, colors: f.colors, opacity: f.opacity }, on.series));
          });
          // Markers and shaded columns: on the candles for an overlay, else
          // on the indicator's first line (an indicator of only markers in a
          // pane of its own has nothing to put them on).
          var on = ind.overlay ? candles : first;
          if (!on) return;
          var ms = [];
          markers.forEach(function (p) {
            p.values.forEach(function (v, i) {
              if (v === null || v === undefined || v === 0) return;
              ms.push({ time: times[i], position: p.position, shape: p.shape, text: p.text,
                        color: (p.colors && p.colors[i]) || p.color, size: 1 });
            });
          });
          var cols = shades.map(function (p) { return { on: p.values, color: p.color, colors: p.colors, opacity: p.opacity }; });
          if (ind.overlay) {
            candleMarkers = candleMarkers.concat(ms);
            candleShades = candleShades.concat(cols);
          } else {
            if (ms.length) LWC.createSeriesMarkers(first, sortMarkers(ms));
            if (cols.length) first.attachPrimitive(new Shade(chart, times, { columns: cols }, first));
          }
        });
        if (candleMarkers.length) candlePlugins.push(LWC.createSeriesMarkers(candles, sortMarkers(candleMarkers)));
        if (candleShades.length) {
          var shade = new Shade(chart, times, { columns: candleShades }, candles);
          candles.attachPrimitive(shade);
          candlePlugins.push({ detach: function () { candles.detachPrimitive(shade); } });
        }
        var panes = chart.panes();
        if (options.growPanes) container.style.height = panes.length > 1 ? "calc(320px + " + (panes.length - 1) * PANE_PX + "px)" : "";
        if (panes.length > 1) {
          panes[0].setStretchFactor(3);
          for (var i = 1; i < panes.length; i++) panes[i].setStretchFactor(1);
        }
        showLegend(bars[bars.length - 1]);
      },

      // The last n sessions on screen (intraday), else the last ~150 bars.
      // A chart in a hidden tab has no width to zoom in: done when it's shown.
      showSessions: function (n) {
        if (!bars.length) return;
        if (!host.clientWidth) { pendingZoom = { n: n }; return; }
        pendingZoom = null;
        var from = 0;
        if (intraday && n) {
          var days = [];
          bars.forEach(function (b) { var d = b.t.slice(0, 10); if (days[days.length - 1] !== d) days.push(d); });
          var first = days[Math.max(0, days.length - n)];
          for (var i = 0; i < bars.length; i++) { if (bars[i].t.slice(0, 10) >= first) { from = i; break; } }
        } else {
          from = Math.max(0, bars.length - 150);
        }
        chart.timeScale().setVisibleLogicalRange({ from: from - 0.5, to: bars.length + 2 });
      },

      retheme: function () {
        chart.applyOptions(themeOptions());
        candleColors();
        drawLevels();
        if (volume || offHours) {
          api.setBars({ bars: bars, symbol: symbol, tf: tfLabel, intraday: intraday, extended: !!offHours });
        }
        if (api.onRetheme) api.onRetheme();
      },

      destroy: function () {
        charts.splice(charts.indexOf(api), 1);
        chart.remove();
      },
    };
    charts.push(api);
    return api;
  }

  // -- the member's settings (server/charts.py) -----------------------------

  var settings = {
    current: null,      // null until loaded
    loading: null,

    load: function () {
      if (settings.loading) return settings.loading;
      settings.loading = fetch("/api/chart/settings", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (s) { settings.current = s; settings.emit(); return s; })
        .catch(function () {
          settings.current = { timeframe: "5m", timeframes: [], extended: false, overnight: false, indicators: [], editable: false };
          return settings.current;
        });
      return settings.loading;
    },

    // Change some fields, tell every chart, and save (a free copy can't).
    update: function (patch) {
      if (!settings.current || !settings.current.editable) return Promise.resolve(settings.current);
      Object.keys(patch).forEach(function (k) { settings.current[k] = patch[k]; });
      settings.emit();
      var body = Object.assign({}, settings.current);
      delete body.editable;
      return fetch("/api/chart/settings", {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }).then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
          return j;
        });
      });
    },

    emit: function () {
      document.dispatchEvent(new CustomEvent("chart:settings", { detail: settings.current }));
    },
  };

  // -- the timeframe picker -------------------------------------------------
  // Preset buttons, the member's own timeframes (with a × to drop one), and a
  // box to add one ("3m", "2h", "2D"). Picking one saves it as the timeframe
  // for every chart.

  function toolbar(container) {
    container.classList.add("odc-toolbar");
    var group = el("div", "odc-tfs");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "Timeframe");
    var add = el("input", "odc-tf-add");
    add.type = "text";
    add.placeholder = "+ 3m, 2h, 2D";
    add.maxLength = 6;
    add.title = "Add a timeframe: a number and m (minutes), h (hours), D (days), W (weeks) or M (months)";
    var ext = el("button", "odc-tf odc-ext", "Ext hours");
    ext.type = "button";
    ext.title = "Show pre-market and after-hours bars (shaded) on intraday timeframes";
    ext.addEventListener("click", function () {
      note.textContent = "";
      settings.update({ extended: !settings.current.extended }).catch(function (e) { note.textContent = e.message; });
    });
    // A stock's overnight session (20:00-04:00 ET, from 2026-12-06), on top
    // of extended hours: turning it on turns those on too.
    var night = el("button", "odc-tf odc-ext", "Overnight");
    night.type = "button";
    night.title = "Also show stocks' overnight bars, 20:00-04:00 ET (shaded), on intraday timeframes";
    night.addEventListener("click", function () {
      note.textContent = "";
      var on = !(settings.current.extended && settings.current.overnight);
      settings.update(on ? { extended: true, overnight: true } : { overnight: false })
        .catch(function (e) { note.textContent = e.message; });
    });
    var note = el("span", "odc-note");
    container.appendChild(group);
    container.appendChild(add);
    container.appendChild(ext);
    container.appendChild(night);
    container.appendChild(note);

    function draw() {
      var s = settings.current;
      if (!s) return;
      group.innerHTML = "";
      ext.classList.toggle("active", !!s.extended);
      ext.setAttribute("aria-pressed", s.extended ? "true" : "false");
      var nightOn = !!(s.extended && s.overnight);
      night.classList.toggle("active", nightOn);
      night.setAttribute("aria-pressed", nightOn ? "true" : "false");
      var all = PRESETS.concat((s.timeframes || []).filter(function (t) { return PRESETS.indexOf(t) < 0; }));
      all.forEach(function (tf) {
        var b = el("button", "odc-tf" + (tf === s.timeframe ? " active" : ""), tf);
        b.type = "button";
        b.setAttribute("aria-pressed", tf === s.timeframe ? "true" : "false");
        b.addEventListener("click", function () { pick(tf); });
        group.appendChild(b);
        if (PRESETS.indexOf(tf) < 0) {
          var x = el("button", "odc-tf-drop", "×");
          x.type = "button";
          x.title = "Remove " + tf;
          x.addEventListener("click", function () {
            var keep = s.timeframes.filter(function (t) { return t !== tf; });
            settings.update({ timeframes: keep, timeframe: s.timeframe === tf ? "5m" : s.timeframe })
              .catch(function (e) { note.textContent = e.message; });
          });
          group.appendChild(x);
        }
      });
    }

    function pick(tf) {
      note.textContent = "";
      settings.update({ timeframe: tf }).catch(function (e) { note.textContent = e.message; });
    }

    add.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter") return;
      var tf = parseTf(add.value);
      if (!tf) {
        note.textContent = "A number and m, h, D, W or M: 3m, 2h, 2D (up to 6h30m intraday)";
        return;
      }
      add.value = "";
      var s = settings.current, saved = (s.timeframes || []).slice();
      if (PRESETS.indexOf(tf) < 0 && saved.indexOf(tf) < 0) saved.push(tf);
      note.textContent = "";
      settings.update({ timeframes: saved, timeframe: tf }).catch(function (e) { note.textContent = e.message; });
    });

    document.addEventListener("chart:settings", draw);
    draw();
    return { note: note };
  }

  // The /api/chart/bars address for a symbol and timeframe, with extended
  // hours (and a stock's overnight session) when the member's settings ask
  // for them.
  function barsUrl(symbol, tf, extended, overnight) {
    return "/api/chart/bars?symbol=" + encodeURIComponent(symbol) + "&tf=" + encodeURIComponent(tf) +
      (extended ? (overnight ? "&ext=2" : "&ext=1") : "");
  }

  window.ODChart = {
    create: create, settings: settings, toolbar: toolbar, parseTf: parseTf, barsUrl: barsUrl,
    token: token, color: color, toTime: toTime, el: el, fmt: fmt, PRESETS: PRESETS,
  };
})();
