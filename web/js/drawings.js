// Drawings: trend lines, price levels and Fibonacci retracements the member
// puts on a chart with clicks (chart.pick in web/js/chart.js).
//
// They're kept in the member's chart settings (server/charts.py, drawings),
// per symbol: {SYMBOL: [{id, type, points: [{t, p}], ext?, color?}]}. A point
// is a bar's Eastern time and a price, so a line drawn on the 5-minute chart
// lands in the same place on the hourly one, and the Chart tab and the GEX
// tab's price chart show the same drawings.
//
//   ODDrawings.attach(chart, toolbarContainer)
//
// Click a drawing to select it: Delete removes it, Esc lets go. Drag a
// selected one's point to move that point, or a line to move it all; one
// that isn't selected never moves, so panning across it is safe.

(function () {
  "use strict";

  var ODC = window.ODChart;
  if (!ODC) return;
  var el = ODC.el;

  var NAMES = { trend: "Trend line", hline: "Level", fib: "Fibonacci" };
  // Retracement ratios, from the second point (0) back to the first (1), as
  // TradingView and thinkorswim draw them.
  var FIB = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
  var HIT_PX = 6;
  var MAX_PER_SYMBOL = 100;   // server/charts.py MAX_DRAWINGS_PER_SYMBOL

  function newId() {
    return Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
  }

  function allDrawings() { return (ODC.settings.current && ODC.settings.current.drawings) || {}; }

  // -- where a point goes ------------------------------------------------------
  // A bar time as a place on the time axis: the bar holding it, and how far
  // into that bar it is, so a point from a shorter timeframe lands inside the
  // longer bar. Past the loaded bars (either end) it's counted in typical
  // bars, which skips nothing for nights and weekends: a line reaching back
  // past the loaded bars is close, not exact.

  function Axis(bars) {
    this.secs = bars.map(function (b) { return ODC.toTime(b.t); });
    var gaps = [];
    for (var i = 1; i < this.secs.length; i++) gaps.push(this.secs[i] - this.secs[i - 1]);
    gaps.sort(function (a, b) { return a - b; });
    this.step = gaps.length ? gaps[gaps.length >> 1] || 60 : 60;
  }
  Axis.prototype.logical = function (t) {
    var s = ODC.toTime(t), xs = this.secs, n = xs.length;
    if (!n) return null;
    if (s < xs[0]) return (s - xs[0]) / this.step;
    var lo = 0, hi = n - 1;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (xs[mid] <= s) lo = mid; else hi = mid - 1;
    }
    if (lo === n - 1) return lo + (s - xs[lo]) / this.step;
    var f = (s - xs[lo]) / Math.min(xs[lo + 1] - xs[lo], this.step);
    return lo + Math.min(f, 0.999);
  };
  // And back: a place on the time axis as a bar time, to the minute (a
  // point dragged past the last bar counts on in typical bars).
  Axis.prototype.time = function (l) {
    var xs = this.secs, n = xs.length, s;
    if (!n) return null;
    if (l <= 0) s = xs[0] + l * this.step;
    else if (l >= n - 1) s = xs[n - 1] + (l - (n - 1)) * this.step;
    else {
      var i = Math.floor(l);
      s = xs[i] + (l - i) * Math.min(xs[i + 1] - xs[i], this.step);
    }
    return new Date(Math.round(s / 60) * 60000).toISOString().slice(0, 19);
  };

  // -- drawing them (a Lightweight Charts series primitive on the candles) --

  function Layer(chart, state) {
    this.c = chart;
    this.state = state;
    this.axis = null;
    this.axisFor = null;
    this.requestUpdate = null;
    var self = this;
    this.view = {
      zOrder: function () { return "top"; },
      renderer: function () {
        return { draw: function (target) {
          target.useMediaCoordinateSpace(function (scope) { self.paint(scope.context); });
        } };
      },
    };
  }
  Layer.prototype.attached = function (p) { this.requestUpdate = p.requestUpdate; };
  Layer.prototype.detached = function () { this.requestUpdate = null; };
  Layer.prototype.update = function () { if (this.requestUpdate) this.requestUpdate(); };
  Layer.prototype.updateAllViews = function () {};
  Layer.prototype.paneViews = function () { return [this.view]; };

  // The symbol's drawings, with the one being dragged where it is now.
  Layer.prototype.here = function () {
    var list = allDrawings()[this.c.symbol()] || [], drag = this.state.drag;
    if (!drag || !drag.now) return list;
    return list.map(function (d) { return d.id === drag.now.id ? drag.now : d; });
  };

  Layer.prototype.axisNow = function () {
    var bars = this.c.bars();
    if (this.axisFor !== bars) { this.axis = new Axis(bars); this.axisFor = bars; }
    return this.axis;
  };

  // A point as {x, y} on the price pane, or null.
  Layer.prototype.xy = function (pt) {
    var l = pt.l !== undefined ? pt.l : this.axisNow().logical(pt.t);
    if (l === null) return null;
    // The library places whole bars only (part of a bar comes back as 0):
    // in between, measured from the bar before.
    var ts = this.c.chart.timeScale(), whole = Math.floor(l);
    var x0 = ts.logicalToCoordinate(whole), x1 = ts.logicalToCoordinate(whole + 1);
    var x = x0 === null || x1 === null ? null : x0 + (l - whole) * (x1 - x0);
    var y = this.c.candles.priceToCoordinate(pt.p);
    return x === null || y === null ? null : { x: x, y: y };
  };

  // What a drawing is on screen: {id, color, lines: [{x1, y1, x2, y2, dash,
  // label}], handles: [{x, y}]}, or null when it can't be placed.
  Layer.prototype.shape = function (d) {
    var width = this.c.chart.timeScale().width();
    var color = d.color || ODC.token("--accent-line");
    var out = { id: d.id, color: color, lines: [], handles: [] };
    if (d.type === "hline") {
      var y = this.c.candles.priceToCoordinate(d.points[0].p);
      if (y === null) return null;
      out.lines.push({ x1: 0, y1: y, x2: width, y2: y });
      return out;
    }
    var a = this.xy(d.points[0]), b = d.points[1] ? this.xy(d.points[1]) : null;
    if (!a || !b) return null;
    out.handles = [a, b];
    if (d.type === "trend") {
      var end = b;
      // Extended: on past the second point to the chart's edge.
      if (d.ext && b.x !== a.x) {
        var edge = b.x > a.x ? width : 0;
        end = { x: edge, y: a.y + (b.y - a.y) * (edge - a.x) / (b.x - a.x) };
      }
      out.lines.push({ x1: a.x, y1: a.y, x2: end.x, y2: end.y });
      return out;
    }
    // Fibonacci: the move as a dotted diagonal, each level from where the
    // move starts on to the right edge.
    out.lines.push({ x1: a.x, y1: a.y, x2: b.x, y2: b.y, dash: true });
    var left = Math.min(a.x, b.x), p1 = d.points[0].p, p0 = d.points[1].p;
    var series = this.c.candles;
    FIB.forEach(function (r) {
      var price = p0 - (p0 - p1) * r, fy = series.priceToCoordinate(price);
      if (fy === null) return;
      out.lines.push({ x1: left, y1: fy, x2: width, y2: fy, faint: r !== 0 && r !== 1,
                       label: Math.round(r * 1000) / 10 + "%  " + ODC.fmt(price, 2) });
    });
    return out;
  };

  Layer.prototype.shapes = function () {
    var self = this, out = [];
    this.here().forEach(function (d) { var s = self.shape(d); if (s) out.push(s); });
    var pend = this.state.pending;
    if (pend && pend.b) {
      var s = this.shape({ id: "", type: pend.type, points: [pend.a, pend.b] });
      if (s) { s.pending = true; out.push(s); }
    }
    return out;
  };

  Layer.prototype.paint = function (ctx) {
    var selected = this.state.selected;
    ctx.save();
    ctx.font = "11px " + getComputedStyle(document.body).fontFamily;
    ctx.textBaseline = "bottom";
    this.shapes().forEach(function (s) {
      var on = s.id && s.id === selected;
      ctx.strokeStyle = s.color;
      ctx.fillStyle = s.color;
      s.lines.forEach(function (ln) {
        ctx.globalAlpha = ln.faint ? 0.7 : 1;
        ctx.lineWidth = on ? 2.5 : 1.5;
        ctx.setLineDash(ln.dash || s.pending ? [4, 4] : []);
        ctx.beginPath();
        ctx.moveTo(ln.x1, ln.y1);
        ctx.lineTo(ln.x2, ln.y2);
        ctx.stroke();
        if (ln.label) ctx.fillText(ln.label, ln.x1 + 4, ln.y1 - 2);
      });
      ctx.globalAlpha = 1;
      ctx.setLineDash([]);
      if (on || s.pending) {
        ctx.fillStyle = ODC.token("--page");
        s.handles.forEach(function (h) {
          ctx.beginPath();
          ctx.arc(h.x, h.y, 4, 0, 2 * Math.PI);
          ctx.fill();
          ctx.stroke();
        });
      }
    });
    ctx.restore();
  };

  // A level's price on the axis, as an indicator's last value shows.
  Layer.prototype.priceAxisViews = function () {
    var series = this.c.candles;
    return this.here().filter(function (d) { return d.type === "hline"; }).map(function (d) {
      var p = d.points[0].p, color = d.color || ODC.token("--accent-line");
      return {
        coordinate: function () { var y = series.priceToCoordinate(p); return y === null ? -100 : y; },
        text: function () { return ODC.fmt(p, 2); },
        textColor: function () { return "#ffffff"; },
        backColor: function () { return color; },
        visible: function () { return true; },
        tickVisible: function () { return true; },
      };
    });
  };

  function nearSegment(px, py, ln) {
    var dx = ln.x2 - ln.x1, dy = ln.y2 - ln.y1, len = dx * dx + dy * dy;
    var t = len ? Math.max(0, Math.min(1, ((px - ln.x1) * dx + (py - ln.y1) * dy) / len)) : 0;
    var cx = ln.x1 + t * dx - px, cy = ln.y1 + t * dy - py;
    return cx * cx + cy * cy <= HIT_PX * HIT_PX;
  }

  // What's at x, y on the price pane: {id, handle} (handle: the point's
  // index, or -1 for the drawing's line), or null. The selected drawing's
  // points first, as they're what a drag grabs.
  Layer.prototype.hitAt = function (x, y) {
    var shapes = this.shapes(), selected = this.state.selected, i, j, s;
    for (i = 0; i < shapes.length; i++) {
      s = shapes[i];
      if (s.pending || s.id !== selected) continue;
      for (j = 0; j < s.handles.length; j++) {
        var dx = s.handles[j].x - x, dy = s.handles[j].y - y;
        if (dx * dx + dy * dy <= (HIT_PX + 2) * (HIT_PX + 2)) return { id: s.id, handle: j };
      }
    }
    for (i = shapes.length - 1; i >= 0; i--) {
      s = shapes[i];
      if (s.pending) continue;
      for (j = 0; j < s.lines.length; j++) {
        if (nearSegment(x, y, s.lines[j])) return { id: s.id, handle: -1 };
      }
    }
    return null;
  };

  // Which drawing is under the mouse: the chart's click hands its id back
  // as hoveredObjectId. Only the selected one can be moved, so only its
  // cursor says so; the others show they can be clicked.
  Layer.prototype.hitTest = function (x, y) {
    var hit = this.hitAt(x, y);
    if (!hit) return null;
    var cursor = hit.id !== this.state.selected ? "pointer" : hit.handle >= 0 ? "move" : "grab";
    return { cursorStyle: cursor, externalId: hit.id, zOrder: "top" };
  };

  // -- the buttons, and clicks on the chart ----------------------------------

  function attach(chart, host) {
    var state = { selected: null, pending: null, drag: null };
    var layer = new Layer(chart, state);
    chart.candles.attachPrimitive(layer);

    var bar = el("div", "odd");
    var buttons = {};
    ["trend", "hline", "fib"].forEach(function (type) {
      var b = el("button", "odc-tf", NAMES[type]);
      b.type = "button";
      b.title = type === "hline" ? "Draw a price level: click a price on the chart"
        : "Draw a " + NAMES[type].toLowerCase() + ": click two points on the chart";
      b.addEventListener("click", function () { draw(type); });
      buttons[type] = b;
      bar.appendChild(b);
    });
    var clearBtn = el("button", "odc-tf", "Clear drawings");
    clearBtn.type = "button";
    clearBtn.title = "Remove every drawing on this symbol";
    // Twice to be sure: the first click asks, the second clears.
    var clearArmed = null;
    function disarm() {
      clearTimeout(clearArmed);
      clearArmed = null;
      clearBtn.textContent = "Clear drawings";
      clearBtn.classList.remove("odd-armed");
    }
    clearBtn.addEventListener("click", function () {
      var sym = chart.symbol(), n = layer.here().length;
      if (!sym || !n) return;
      if (!clearArmed) {
        clearBtn.textContent = "Click again to remove " + n + " on " + sym;
        clearBtn.classList.add("odd-armed");
        clearArmed = setTimeout(disarm, 4000);
        return;
      }
      disarm();
      select(null);
      save(sym, []);
    });
    bar.appendChild(clearBtn);

    // While one is selected: its colour, extend (a trend line) and remove.
    var sel = el("span", "odd-selected");
    var selName = el("span", "odd-selected-name");
    var colorIn = el("input", "odd-color");
    colorIn.type = "color";
    colorIn.title = "Colour";
    var extBtn = el("button", "odc-tf", "Extend");
    extBtn.type = "button";
    extBtn.title = "Run the line on past its second point to the chart's edge";
    var removeBtn = el("button", "odc-tf", "Remove");
    removeBtn.type = "button";
    removeBtn.title = "Remove it (Delete key)";
    [selName, colorIn, extBtn, removeBtn].forEach(function (n) { sel.appendChild(n); });
    sel.hidden = true;
    bar.appendChild(sel);
    var noteEl = el("span", "odc-note");
    bar.appendChild(noteEl);
    host.appendChild(bar);

    function note(msg) { noteEl.textContent = msg || ""; }

    function save(sym, list) {
      var next = Object.assign({}, allDrawings());
      if (list.length) next[sym] = list; else delete next[sym];
      return ODC.settings.update({ drawings: next }).catch(function (e) { note(e.message); });
    }

    function find(id) {
      var list = layer.here();
      for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
      return null;
    }

    // Change the selected drawing (fn gets a copy) and save it.
    function change(fn) {
      var sym = chart.symbol();
      var list = layer.here().map(function (d) {
        if (d.id !== state.selected) return d;
        var copy = Object.assign({}, d);
        fn(copy);
        return copy;
      });
      return save(sym, list);
    }

    function refresh() {
      var d = state.selected ? find(state.selected) : null;
      if (state.selected && !d) state.selected = null;
      clearBtn.hidden = !layer.here().length;
      sel.hidden = !d;
      if (d) {
        selName.textContent = NAMES[d.type] + ":";
        colorIn.value = d.color || toHex(ODC.token("--accent-line"));
        extBtn.hidden = d.type !== "trend";
        extBtn.classList.toggle("active", !!d.ext);
        extBtn.setAttribute("aria-pressed", d.ext ? "true" : "false");
      }
      layer.update();
    }

    function select(id) {
      state.selected = id && find(id) ? id : null;
      refresh();
    }

    function removeSelected() {
      var id = state.selected;
      if (!id) return;
      state.selected = null;
      save(chart.symbol(), layer.here().filter(function (d) { return d.id !== id; }));
    }

    colorIn.addEventListener("change", function () {
      var c = colorIn.value;
      change(function (d) { d.color = c; });
    });
    extBtn.addEventListener("click", function () {
      change(function (d) { if (d.ext) delete d.ext; else d.ext = true; });
    });
    removeBtn.addEventListener("click", removeSelected);

    chart.onClick = function (param) {
      select(param && param.hoveredObjectId ? String(param.hoveredObjectId) : null);
    };
    document.addEventListener("keydown", function (e) {
      if (!state.selected || state.pending) return;
      var t = e.target, typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
      if (typing) return;
      if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); removeSelected(); }
      else if (e.key === "Escape") select(null);
    });

    // Dragging: a point of the selected drawing moves that point (snapped to
    // a bar), a line moves the whole drawing, a level moves up and down. The
    // press is kept from the chart, which would otherwise pan; the drawing is
    // saved when the button comes up. A drawing that isn't selected never
    // moves: a press on it pans the chart as anywhere else (a Fibonacci's
    // levels cross most of the chart), and a click selects it. Nothing moves
    // until the mouse has gone DRAG_PX, so a click doesn't nudge it.
    var DRAG_PX = 4;
    var paneEl = chart.container.querySelector(".odc-host");
    function panePoint(e) {
      var r = paneEl.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }
    function dragStart(e) {
      if (e.button !== 0 || state.pending || bar.hidden || chart.container.classList.contains("odc-picking")) return;
      var at = panePoint(e);
      if (at.x > chart.chart.timeScale().width()) return;   // on the price scale
      var hit = layer.hitAt(at.x, at.y);
      if (!hit || hit.id !== state.selected) return;
      var d = find(hit.id);
      if (!d) return;
      e.preventDefault();
      e.stopPropagation();
      var axis = layer.axisNow(), ts = chart.chart.timeScale();
      state.drag = {
        d: d, handle: hit.handle, now: null, pointerId: e.pointerId, x0: at.x, y0: at.y,
        l0: ts.coordinateToLogical(at.x), p0: chart.candles.coordinateToPrice(at.y),
        ls: d.points.map(function (pt) { return axis.logical(pt.t); }),
      };
      paneEl.style.cursor = hit.handle >= 0 ? "move" : "grabbing";
      window.addEventListener("pointermove", dragMove, true);
      window.addEventListener("pointerup", dragEnd, true);
      window.addEventListener("pointercancel", dragEnd, true);
    }
    function dragMove(e) {
      var drag = state.drag;
      if (!drag || e.pointerId !== drag.pointerId) return;
      e.preventDefault();
      var at = panePoint(e), axis = layer.axisNow();
      if (!drag.now && Math.abs(at.x - drag.x0) < DRAG_PX && Math.abs(at.y - drag.y0) < DRAG_PX) return;
      var l = chart.chart.timeScale().coordinateToLogical(at.x);
      var p = chart.candles.coordinateToPrice(at.y);
      if (l === null || p === null || drag.l0 === null || drag.p0 === null) return;
      var round = function (v) { return Math.round(v * 1e4) / 1e4; };
      var now = Object.assign({}, drag.d), dBars = Math.round(l - drag.l0), dP = p - drag.p0;
      now.points = drag.d.points.map(function (pt, i) {
        if (drag.d.type === "hline") return { t: pt.t, p: round(pt.p + dP) };
        if (drag.handle >= 0) {
          if (i !== drag.handle) return pt;
          return { t: axis.time(Math.round(l)) || pt.t, p: round(p) };
        }
        return { t: dBars ? axis.time(drag.ls[i] + dBars) || pt.t : pt.t, p: round(pt.p + dP) };
      });
      drag.now = now;
      layer.update();
    }
    function dragEnd(e) {
      var drag = state.drag;
      if (!drag || e.pointerId !== drag.pointerId) return;
      window.removeEventListener("pointermove", dragMove, true);
      window.removeEventListener("pointerup", dragEnd, true);
      window.removeEventListener("pointercancel", dragEnd, true);
      paneEl.style.cursor = "";
      var moved = drag.now && JSON.stringify(drag.now.points) !== JSON.stringify(drag.d.points);
      var sym = chart.symbol(), list = layer.here();   // with the dragged one where it was let go
      state.drag = null;
      if (moved) save(sym, list); else layer.update();
    }
    // Before the chart sees the press (capture), so a drag doesn't pan it.
    paneEl.addEventListener("pointerdown", dragStart, true);
    paneEl.addEventListener("mousedown", function (e) { if (state.drag) e.stopPropagation(); }, true);
    paneEl.addEventListener("touchstart", function (e) { if (state.drag) e.stopPropagation(); }, true);

    // The second point follows the mouse until it's clicked.
    chart.chart.subscribeCrosshairMove(function (param) {
      if (!state.pending) return;
      var p = param && param.point ? chart.candles.coordinateToPrice(param.point.y) : null;
      state.pending.b = param && param.logical !== undefined && p !== null && !param.paneIndex
        ? { l: param.logical, p: p } : null;
      layer.update();
    });

    function draw(type) {
      var sym = chart.symbol();
      if (!sym || !chart.bars().length) return;
      if (layer.here().length >= MAX_PER_SYMBOL) {
        note("Up to " + MAX_PER_SYMBOL + " drawings on a symbol: remove some first");
        return;
      }
      note("");
      select(null);
      var need = type === "hline" ? 1 : 2, pts = [];
      Object.keys(buttons).forEach(function (k) { buttons[k].classList.toggle("active", k === type); });
      function next() {
        var prompt = type === "hline" ? "Click the price for the level"
          : pts.length ? "Click the second point" : "Click where the " + NAMES[type].toLowerCase() + " starts";
        return chart.pick(prompt).then(function (at) {
          if (at.price === null) { note("Click on the price chart, not a pane below it"); return next(); }
          note("");
          pts.push({ t: at.t, p: Math.round(at.price * 1e4) / 1e4 });
          if (pts.length < need) {
            state.pending = { type: type, a: pts[0], b: null };
            return next();
          }
        });
      }
      next().then(function () {
        var d = { id: newId(), type: type, points: pts };
        state.pending = null;
        // Not left selected: the next drag on the chart pans it, rather than
        // moving what was just placed. A click on it selects it.
        return save(sym, layer.here().concat([d]));
      }).catch(function () {}).then(function () {   // cancelled: nothing changes
        state.pending = null;
        Object.keys(buttons).forEach(function (k) { buttons[k].classList.remove("active"); });
        layer.update();
      });
    }

    document.addEventListener("chart:settings", refresh);
    chart.container.addEventListener("odc:bars", function () {
      if (state.selected && !find(state.selected)) state.selected = null;   // another symbol
      refresh();
    });
    ODC.settings.load().then(function (s) {
      bar.hidden = !(s && s.editable);
      refresh();
    });
  }

  // An <input type=color> takes #rrggbb only.
  function toHex(c) {
    if (/^#[0-9a-fA-F]{6}$/.test(c)) return c;
    var m = /rgba?\((\d+),\s*(\d+),\s*(\d+)/.exec(c);
    if (!m) return "#7f7f7f";
    return "#" + [m[1], m[2], m[3]].map(function (v) { return ("0" + (+v).toString(16)).slice(-2); }).join("");
  }

  window.ODDrawings = { attach: attach, Axis: Axis };
})();
