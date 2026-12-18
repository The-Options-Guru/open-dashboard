// Indicators: running them, and the panel that adds, sets and writes them.
//
// An indicator is JavaScript (web/js/indicator-lib.js describes the format).
// The built-ins ship in web/indicators/; the member's own, written by them,
// by the AI or pasted from someone else, are kept in their folder
// (server/charts.py). Whoever wrote it, an indicator's code runs only in the
// sandbox below, never in this page:
//
//   - a hidden <iframe sandbox="allow-scripts">: its own opaque origin, so it
//     can't read this page, its storage or the app's cookies; and a Content
//     Security Policy of default-src 'none', so it can't fetch, open sockets,
//     load images or scripts from anywhere (the app's own API included);
//   - inside it, a Worker per indicator, which the frame ends if a run takes
//     longer than RUN_MS (an endless loop can't freeze the app).
//
// Bars go in, numbers come out, and what comes out is checked here before
// it's drawn. The server also refuses any change asked for from another
// origin (server/guard.py), which the sandbox's "null" origin is.
//
//   ODIndicators.attach(chart, panelContainer)   a chart's indicators, and its panel

(function () {
  "use strict";

  var ODC = window.ODChart;
  if (!ODC) return;
  var el = ODC.el;

  var RUN_MS = 3000;
  var SOURCES = ["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"];
  var INPUT_TYPES = ["int", "number", "source", "bool", "choice", "anchor"];
  // An anchor's value: a bar's Eastern time, as bars carry it.
  var ANCHOR_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/;
  var PLOT_TYPES = ["line", "histogram", "dots", "markers", "background"];
  var SHAPES = ["circle", "square", "arrowUp", "arrowDown"];
  // Pine's shape names, as the nearest the chart has.
  var SHAPE_ALIAS = { triangleup: "arrowUp", triangledown: "arrowDown", labelup: "arrowUp", labeldown: "arrowDown",
                      arrowup: "arrowUp", arrowdown: "arrowDown", diamond: "square", xcross: "circle", cross: "circle",
                      flag: "square" };
  var POSITIONS = ["aboveBar", "belowBar", "inBar"];
  var HEX = /^#[0-9a-fA-F]{6}$/;
  // A colour per bar may carry its own alpha: #rrggbbaa, or rgb()/rgba().
  var BAR_COLOR = /^(#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(,\s*(0|1|0?\.\d+)\s*)?\))$/;
  var ORIGIN_NOTE = { ai: "Written by the AI", imported: "Pasted in from someone else", mine: "" };
  // Said wherever an AI-written or pasted-in indicator is shown: the checks
  // here catch code that fails or draws the wrong shape, not wrong math.
  var UNCHECKED = "Not checked: an indicator can draw and still compute the wrong thing. Compare its " +
                  "values with the original (TradingView, thinkorswim) on a few bars before relying on it.";
  var MODEL_KEY = "od.aiModel";   // the AI tab's model picker (modules/ai/web/ai.js)
  var SHARE_FORMAT = "open-dashboard-indicator";

  // -- the sandbox -------------------------------------------------------------

  var FRAME = [
    "<!doctype html><meta charset='utf-8'>",
    "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; script-src 'unsafe-inline' blob:; worker-src blob:\">",
    "<script>",
    "var lib = '', workers = {};",
    "var TAIL = '\\n;\\nonmessage = function (ev) { var m = ev.data; try {' +",
    "  ' if (!defined) throw new Error(\"the code never calls indicator({...})\");' +",
    "  ' if (m.op === \"describe\") { postMessage({ def: JSON.parse(JSON.stringify({ name: defined.name, short: defined.short,' +",
    "  ' overlay: defined.overlay, inputs: defined.inputs, plots: defined.plots, levels: defined.levels, fills: defined.fills,' +",
    "  ' calc: typeof defined.calc })) }); return; }' +",
    "  ' postMessage({ plots: defined.calc(m.bars, m.input, ta) });' +",
    "  ' } catch (e) { postMessage({ error: String(e && e.message || e) }); } };';",
    "function worker(code) {",
    "  if (!workers[code]) {",
    "    var url = URL.createObjectURL(new Blob([lib + '\\n;\\n' + code + TAIL], { type: 'text/javascript' }));",
    "    workers[code] = new Worker(url);",
    "    URL.revokeObjectURL(url);",
    "  }",
    "  return workers[code];",
    "}",
    "function drop(code) { if (workers[code]) { workers[code].terminate(); delete workers[code]; } }",
    "var busy = Promise.resolve();",
    "onmessage = function (ev) {",
    "  var m = ev.data || {};",
    "  if (m.op === 'lib') { lib = String(m.lib); return; }",
    "  if (m.op === 'forget') { drop(m.code); return; }",
    // One run at a time per frame: a worker answers its own runs in order,
    // but two runs of one code at once would share its onmessage.
    "  busy = busy.then(function () { return new Promise(function (done) {",
    "    var w;",
    "    function reply(r) { clearTimeout(timer); r.id = m.id; parent.postMessage(r, '*'); done(); }",
    "    var timer = setTimeout(function () { drop(m.code); reply({ error: 'took longer than " + RUN_MS / 1000 + " seconds' }); }, " + RUN_MS + ");",
    "    try { w = worker(m.code); } catch (e) { return reply({ error: String(e.message || e) }); }",
    "    w.onmessage = function (r) { reply(r.data && typeof r.data === 'object' ? r.data : { error: 'no answer' }); };",
    "    w.onerror = function (e) { e.preventDefault(); drop(m.code); reply({ error: e.message || 'the code has an error' }); };",
    "    w.postMessage({ op: m.op, bars: m.bars, input: m.input });",
    "  }); });",
    "};",
    "<\/script>",
  ].join("\n");

  var sandbox = (function () {
    var frame = null, ready = null, seq = 0, waiting = {};

    function start() {
      if (ready) return ready;
      ready = fetch("/js/indicator-lib.js", { cache: "no-store" })
        .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.text(); })
        .then(function (lib) {
          return new Promise(function (resolve) {
            frame = document.createElement("iframe");
            frame.setAttribute("sandbox", "allow-scripts");
            frame.setAttribute("aria-hidden", "true");
            frame.tabIndex = -1;
            frame.style.display = "none";
            frame.srcdoc = FRAME;
            frame.onload = function () {
              frame.contentWindow.postMessage({ op: "lib", lib: lib }, "*");
              resolve();
            };
            document.body.appendChild(frame);
          });
        });
      return ready;
    }

    window.addEventListener("message", function (ev) {
      // Only the frame's answers, and only to questions asked.
      if (!frame || ev.source !== frame.contentWindow) return;
      var d = ev.data;
      if (!d || typeof d !== "object" || !waiting[d.id]) return;
      var w = waiting[d.id];
      delete waiting[d.id];
      w(d);
    });

    function ask(op, code, bars, input) {
      return start().then(function () {
        return new Promise(function (resolve, reject) {
          var id = ++seq;
          waiting[id] = function (d) { if (d.error) reject(new Error(String(d.error))); else resolve(d); };
          frame.contentWindow.postMessage({ id: id, op: op, code: code, bars: bars, input: input }, "*");
        });
      });
    }

    return {
      describe: function (code) { return ask("describe", code).then(function (d) { return checkDef(d.def); }); },
      run: function (code, bars, input) { return ask("run", code, bars, input).then(function (d) { return d.plots; }); },
      forget: function (code) { if (frame) frame.contentWindow.postMessage({ op: "forget", code: code }, "*"); },
    };
  })();

  // -- checking what the sandbox says ---------------------------------------

  function text(v, max) { return typeof v === "string" ? v.slice(0, max) : ""; }
  function num(v) { return typeof v === "number" && isFinite(v) ? v : null; }

  // An indicator's description, as this page will trust it: plain fields of
  // the right kinds, or an Error saying what's wrong.
  function checkDef(d) {
    if (!d || typeof d !== "object") throw new Error("the code's indicator({...}) is empty");
    if (d.calc !== "function") throw new Error("the indicator has no calc function");
    var def = { name: text(d.name, 80).trim(), short: text(d.short, 16).trim(), overlay: d.overlay !== false,
                inputs: [], plots: [], levels: [] };
    if (!def.name) throw new Error("the indicator needs a name");
    if (!def.short) def.short = def.name.slice(0, 16);
    var inputs = d.inputs && typeof d.inputs === "object" ? d.inputs : {};
    Object.keys(inputs).slice(0, 20).forEach(function (key) {
      var i = inputs[key] || {};
      if (INPUT_TYPES.indexOf(i.type) < 0) throw new Error("input " + key + ": type is one of " + INPUT_TYPES.join(", "));
      var inp = { key: text(key, 40), label: text(i.label, 40) || key, type: i.type,
                  min: num(i.min), max: num(i.max), step: num(i.step) };
      if (i.type === "choice") {
        inp.options = (Array.isArray(i.options) ? i.options : []).map(function (o) { return text(String(o), 40); }).slice(0, 30);
        if (!inp.options.length) throw new Error("input " + key + ": a choice needs options");
      }
      inp.default = clean(inp, i.default);
      def.inputs.push(inp);
    });
    var plots = d.plots && typeof d.plots === "object" ? d.plots : {};
    Object.keys(plots).slice(0, 12).forEach(function (key) {
      var p = plots[key] || {};
      var plot = { key: text(key, 40), label: text(p.label, 40) || key,
                   type: PLOT_TYPES.indexOf(p.type) >= 0 ? p.type : "line",
                   color: HEX.test(p.color || "") ? p.color : "#2a78d6" };
      plot.hidden = p.hidden === true;
      plot.offset = Math.max(-500, Math.min(500, Math.round(num(p.offset) || 0)));
      if (plot.type === "markers") {
        var shape = SHAPES.indexOf(p.shape) >= 0 ? p.shape : SHAPE_ALIAS[String(p.shape || "").toLowerCase()];
        plot.shape = shape || "circle";
        plot.position = POSITIONS.indexOf(p.position) >= 0 ? p.position : "aboveBar";
        plot.text = text(p.text, 12);
      }
      if (plot.type === "background") plot.opacity = opacity(p.opacity, 0.15);
      def.plots.push(plot);
    });
    if (!def.plots.length) throw new Error("the indicator draws nothing: give it plots");
    def.fills = (Array.isArray(d.fills) ? d.fills : []).slice(0, 6).map(function (f, i) {
      f = f || {};
      // An edge that isn't one of its plots is taken as a hidden line (as a
      // Pine plot with display.none), which calc must still return.
      [f.from, f.to].forEach(function (k) {
        if (typeof k !== "string" || !k) throw new Error("fill " + (i + 1) + ": from and to name two plots");
        var p = def.plots.filter(function (p) { return p.key === k; })[0];
        if (!p) def.plots.push({ key: text(k, 40), label: k, type: "line", color: "#898781", hidden: true, offset: 0 });
        else if (p.type === "markers" || p.type === "background") {
          throw new Error("fill " + (i + 1) + ": " + k + " has no line to fill to");
        }
      });
      return { key: text(f.key, 40) || "fill" + (i + 1), from: f.from, to: f.to,
               color: HEX.test(f.color || "") ? f.color : "#2a78d6", opacity: opacity(f.opacity, 0.12) };
    });
    def.levels = (Array.isArray(d.levels) ? d.levels : []).map(num).filter(function (v) { return v !== null; }).slice(0, 10);
    return def;
  }

  function opacity(v, fallback) {
    v = num(v);
    return v === null ? fallback : Math.max(0, Math.min(1, v));
  }

  // A value for an input, of its type and within its limits.
  function clean(inp, v) {
    switch (inp.type) {
      case "int":
      case "number": {
        var n = Number(v);
        if (!isFinite(n)) n = inp.min !== null ? inp.min : 0;
        if (inp.type === "int") n = Math.round(n);
        if (inp.min !== null) n = Math.max(inp.min, n);
        if (inp.max !== null) n = Math.min(inp.max, n);
        return n;
      }
      case "source": return SOURCES.indexOf(v) >= 0 ? v : "close";
      case "bool": return !!v;
      case "choice": return inp.options.indexOf(v) >= 0 ? v : inp.options[0];
      case "anchor": return typeof v === "string" && ANCHOR_TIME.test(v) ? v : null;
    }
    return null;
  }

  // An indicator's inputs: its params, and for an anchor the bar clicked on
  // this symbol (`anchors`: {key: time} for the symbol on the chart).
  function inputsOf(def, params, anchors) {
    var out = {};
    def.inputs.forEach(function (inp) {
      if (inp.type === "anchor") { out[inp.key] = clean(inp, anchors && anchors[inp.key]); return; }
      out[inp.key] = params && params[inp.key] !== undefined ? clean(inp, params[inp.key]) : inp.default;
    });
    return out;
  }

  // calc's answer as the chart will draw it, or an Error.
  // calc's answer as the chart will draw it ({plots, fills}), or an Error.
  function checkPlots(def, out, n) {
    if (!out || typeof out !== "object") throw new Error("calc returned nothing");
    var colors = out.colors && typeof out.colors === "object" ? out.colors : {};
    function barColors(key) {
      var c = colors[key];
      if (!Array.isArray(c)) return null;
      if (c.length !== n) throw new Error("colors." + key + " has " + c.length + " values for " + n + " bars");
      return c.map(function (v) { return typeof v === "string" && BAR_COLOR.test(v) ? v : null; });
    }
    var plots = def.plots.map(function (p) {
      var vals = out[p.key];
      if (!Array.isArray(vals)) throw new Error("calc returned no " + p.key);
      if (vals.length !== n) throw new Error(p.key + " has " + vals.length + " values for " + n + " bars");
      var flags = p.type === "markers" || p.type === "background";
      return Object.assign({}, p, {
        // A marker or a shaded column is on or off: true, or any number but 0.
        values: shift(flags ? vals.map(function (v) { return v === true || (num(v) !== null && v !== 0) ? 1 : null; })
                            : vals.map(num), p.offset),
        colors: shift(barColors(p.key), p.offset),
      });
    });
    var fills = def.fills.map(function (f) { return Object.assign({}, f, { colors: barColors(f.key) }); });
    // Hidden plots are worked out for fills, never drawn.
    return { plots: plots.filter(function (p) { return !p.hidden; }), fills: fills,
             edges: plots.filter(function (p) { return p.hidden; }) };
  }

  // A plot moved `by` bars (negative: earlier), as Pine's offset.
  function shift(xs, by) {
    if (!xs || !by) return xs;
    return xs.map(function (v, i) { var j = i - by; return j >= 0 && j < xs.length ? xs[j] : null; });
  }

  // Why an indicator drew nothing, when the bars or its anchor say: no
  // volume (a VWAP on SPX), no anchor set on this symbol, or one before
  // the first bar loaded. Null when it drew something, or there's no
  // telling.
  function blank(def, input, bars, plots) {
    var drawn = plots.some(function (p) {
      return p.type !== "markers" && p.type !== "background" &&
        p.values.some(function (v) { return v !== null && v !== undefined; });
    });
    if (drawn || !bars.length) return null;
    var anchors = def.inputs.filter(function (i) { return i.type === "anchor"; });
    if (!anchors.length) return null;
    if (!bars.some(function (b) { return b.v > 0; })) {
      return "these bars carry no volume (a cash index such as SPX or NDX): try SPY, QQQ or the future";
    }
    var missing = anchors.filter(function (i) { return input[i.key] === null; });
    if (missing.length) return "no anchor on this symbol yet: press Set anchor, then click a bar";
    var early = anchors.filter(function (i) { return input[i.key] < bars[0].t; });
    if (early.length) {
      return "its anchor (" + input[early[0].key].replace("T", " ").slice(0, 16) + ") is before the first bar " +
             "loaded: pick a longer timeframe to reach it";
    }
    return null;
  }

  function summary(def, input) {
    // An anchored one is told apart by where it's anchored, not its numbers.
    if (def.inputs.some(function (i) { return i.type === "anchor"; })) {
      var how = def.inputs.filter(function (i) { return i.type === "choice"; })[0];
      return def.short + (how ? " " + input[how.key] : "");
    }
    var shown = def.inputs.filter(function (i) { return i.type === "int" || i.type === "number"; })
      .map(function (i) { return input[i.key]; });
    return def.short + (shown.length ? " " + shown.join(" ") : "");
  }

  // -- the catalog: built-ins and the member's own --------------------------

  var catalog = {
    list: [],          // [{id, code, builtin, name?, origin?, verified?, version?, def?, error?}]
    byId: {},
    ready: false,      // loaded at least once
    loading: null,

    load: function (force) {
      if (catalog.loading && !force) return catalog.loading;
      catalog.loading = fetch("/api/chart/indicators", { cache: "no-store" })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; }); })
        .then(function (j) {
          var list = j.builtin.map(function (b) { return Object.assign({ builtin: true }, b); })
            .concat(j.mine.map(function (m) { return Object.assign({ builtin: false }, m); }));
          return Promise.all(list.map(function (entry) {
            var old = catalog.byId[entry.id];
            if (old && old.code === entry.code && (old.def || old.error)) {
              entry.def = old.def; entry.error = old.error;
              return entry;
            }
            if (old && old.code !== entry.code) sandbox.forget(old.code);
            return sandbox.describe(entry.code)
              .then(function (def) { entry.def = def; })
              .catch(function (e) { entry.error = e.message; })
              .then(function () { return entry; });
          }));
        })
        .then(function (list) {
          catalog.list = list;
          catalog.byId = {};
          list.forEach(function (e) { catalog.byId[e.id] = e; });
          catalog.ready = true;
          document.dispatchEvent(new CustomEvent("chart:indicators"));
          return list;
        });
      return catalog.loading;
    },

    title: function (e) { return e.builtin ? e.def ? e.def.name : e.id : e.name; },
  };

  function getJSON(r) {
    return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "HTTP " + r.status); return j; });
  }

  function saveMine(id, body) {
    return fetch("/api/chart/indicators/" + encodeURIComponent(id), {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    }).then(getJSON);
  }

  function newId() {
    var a = new Uint8Array(6);
    crypto.getRandomValues(a);
    return "my." + Array.prototype.map.call(a, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }

  function newUid() { return newId().slice(3); }

  // -- one chart's indicators -----------------------------------------------

  function attach(chart, panelHost) {
    var preview = null;      // {code, def} while the editor previews
    var runSeq = 0;
    var problems = {};       // uid -> why it isn't drawn

    function active() {
      var s = ODC.settings.current;
      return s && s.editable ? (s.indicators || []) : [];
    }

    function redraw() {
      // Until the list arrives, every saved one would read as not installed.
      if (!catalog.ready && active().length) return Promise.resolve();
      var bars = chart.bars(), mine = ++runSeq;
      var jobs = active().filter(function (a) { return !a.hidden; }).map(function (a) {
        var entry = catalog.byId[a.id];
        if (!entry) return Promise.resolve({ uid: a.uid, error: "not installed (" + a.id + ")" });
        if (entry.error) return Promise.resolve({ uid: a.uid, error: entry.error });
        return compute(entry.code, entry.def, bars, a.params, a.style, a.uid, anchorsHere(a));
      });
      if (preview) jobs.push(compute(preview.code, preview.def, bars, preview.params, {}, "preview"));
      if (!bars.length) { chart.setIndicators([]); return Promise.resolve(); }
      return Promise.all(jobs).then(function (done) {
        if (mine !== runSeq) return;
        problems = {};
        var drawn = [];
        done.forEach(function (d) {
          if (d.error) problems[d.uid] = d.error;
          else drawn.push(d);
        });
        chart.setIndicators(drawn);
        if (panel) panel.problems(problems);
      });
    }

    // An indicator's anchors on the symbol on the chart: {key: time}.
    function anchorsHere(a) {
      return (a.anchors && a.anchors[chart.symbol()]) || {};
    }

    function compute(code, def, bars, params, style, uid, anchors) {
      var input = inputsOf(def, params, anchors);
      return sandbox.run(code, bars, input).then(function (out) {
        var got = checkPlots(def, out, bars.length);
        var why = blank(def, input, bars, got.plots);
        if (why) return { uid: uid, error: why };
        got.plots.concat(got.fills).forEach(function (p) { if (style && HEX.test(style[p.key] || "")) p.color = style[p.key]; });
        return { uid: uid, label: summary(def, input), overlay: def.overlay, levels: def.levels,
                 plots: got.plots, fills: got.fills, edges: got.edges };
      }).catch(function (e) { return { uid: uid, error: e.message }; });
    }

    chart.onBars = function () { redraw(); };
    document.addEventListener("chart:settings", function () { redraw(); });
    document.addEventListener("chart:indicators", function () { redraw(); });

    var panel = panelHost ? makePanel(panelHost, {
      redraw: redraw,
      setPreview: function (p) { preview = p; return redraw(); },
      bars: function () { return chart.bars(); },
      symbol: function () { return chart.symbol(); },
      pick: function (prompt) { return chart.pick(prompt); },
    }) : null;

    ODC.settings.load().then(function (s) {
      if (s && s.editable) catalog.load().catch(function (e) { if (panel) panel.note(e.message); });
    });
    return { redraw: redraw };
  }

  // -- the panel ---------------------------------------------------------------

  function makePanel(host, chartSide) {
    host.classList.add("odi");
    var toggle = el("button", "odc-tf odi-toggle", "Indicators");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    var body = el("div", "odi-panel");
    body.hidden = true;
    // Beside it while an indicator on the chart takes an anchor: click it,
    // then a bar (the first such indicator; each one's own row has a button too).
    var anchorBtn = el("button", "odc-tf odi-anchor", "Set anchor");
    anchorBtn.type = "button";
    anchorBtn.hidden = true;
    anchorBtn.addEventListener("click", function () {
      var first = anchored()[0];
      if (first) pickAnchor(first.a.uid, first.key, first.name);
    });
    host.appendChild(toggle);
    host.appendChild(anchorBtn);
    host.appendChild(body);
    function showAnchorBtn() { anchorBtn.hidden = !anchored().length; }
    document.addEventListener("chart:settings", showAnchorBtn);
    document.addEventListener("chart:indicators", showAnchorBtn);
    toggle.addEventListener("click", function () {
      body.hidden = !body.hidden;
      toggle.setAttribute("aria-expanded", body.hidden ? "false" : "true");
      toggle.classList.toggle("active", !body.hidden);
      if (!body.hidden) draw();
    });

    var noteEl = el("p", "odi-note");
    var problems = {};
    var editing = null;      // the editor's state, or null

    function settingsList() { return (ODC.settings.current && ODC.settings.current.indicators) || []; }

    // The shown indicators that take an anchor: [{a, key, name}].
    function anchored() {
      var out = [];
      settingsList().forEach(function (a) {
        var entry = catalog.byId[a.id];
        if (a.hidden || !entry || !entry.def) return;
        entry.def.inputs.forEach(function (inp) {
          if (inp.type === "anchor") out.push({ a: a, key: inp.key, name: catalog.title(entry) });
        });
      });
      return out;
    }

    // Set (t, a bar's time) or clear (null) an indicator's anchor on the
    // symbol on the chart. Found by uid: the list may change meanwhile.
    function setAnchor(uid, key, t) {
      var sym = chartSide.symbol();
      if (!sym) return Promise.resolve();
      var l = settingsList().slice(), idx = -1;
      l.forEach(function (x, i) { if (x.uid === uid) idx = i; });
      if (idx < 0) return Promise.resolve();
      var copy = Object.assign({}, l[idx]);
      var anchors = Object.assign({}, copy.anchors || {});
      var here = Object.assign({}, anchors[sym] || {});
      if (t) here[key] = t; else delete here[key];
      if (Object.keys(here).length) anchors[sym] = here; else delete anchors[sym];
      copy.anchors = anchors;
      l[idx] = copy;
      return save(l);
    }

    function pickAnchor(uid, key, name) {
      var sym = chartSide.symbol();
      chartSide.pick("Click the bar to anchor " + name + " on " + sym)
        .then(function (at) { return setAnchor(uid, key, at.t); })
        .catch(function () {});   // cancelled: nothing changes
    }
    function save(list) { return ODC.settings.update({ indicators: list }).catch(function (e) { note(e.message); }); }
    function note(msg) { noteEl.textContent = msg || ""; }

    function draw() {
      if (body.hidden) return;
      body.innerHTML = "";
      if (editing) { body.appendChild(editor()); return; }
      body.appendChild(activeList());
      body.appendChild(addRow());
      body.appendChild(mineList());
      body.appendChild(noteEl);
    }

    // On this chart: each with its inputs, colours, hide and remove.
    function activeList() {
      var box = el("div", "odi-section");
      box.appendChild(el("h3", "odi-title", "On the chart"));
      var list = settingsList();
      if (!list.length) box.appendChild(el("p", "odi-empty", "None yet: add one below."));
      list.forEach(function (a, idx) {
        var entry = catalog.byId[a.id];
        var row = el("div", "odi-row" + (a.hidden ? " odi-hidden" : ""));
        var head = el("div", "odi-row-head");
        var name = entry ? catalog.title(entry) : a.id;
        head.appendChild(el("span", "odi-name", name));
        if (entry && !entry.builtin && (entry.origin === "ai" || entry.origin === "imported")) {
          var tag = el("span", "odi-tag odi-unchecked", (entry.origin === "ai" ? "AI" : "Pasted in") + " \u00b7 unchecked");
          tag.title = UNCHECKED;
          head.appendChild(tag);
        }
        if (entry && entry.builtin && entry.verified) head.appendChild(el("span", "odi-tag odi-verified", "verified"));
        var spacer = el("span", "odi-spacer");
        head.appendChild(spacer);
        head.appendChild(button(a.hidden ? "Show" : "Hide", function () {
          var l = settingsList().slice(); l[idx] = Object.assign({}, a, { hidden: !a.hidden }); save(l);
        }));
        head.appendChild(button("Remove", function () {
          var l = settingsList().slice(); l.splice(idx, 1); save(l);
        }));
        row.appendChild(head);
        if (problems[a.uid]) row.appendChild(el("p", "odi-problem", "Not drawn: " + problems[a.uid]));
        if (entry && entry.def) row.appendChild(inputsRow(entry.def, a, idx));
        box.appendChild(row);
      });
      return box;
    }

    function inputsRow(def, a, idx) {
      var wrap = el("div", "odi-inputs");
      var input = inputsOf(def, a.params);
      function set(key, value, part) {
        var l = settingsList().slice();
        var copy = Object.assign({}, l[idx]);
        copy[part] = Object.assign({}, copy[part] || {});
        copy[part][key] = value;
        l[idx] = copy;
        save(l);
      }
      def.inputs.forEach(function (inp) {
        if (inp.type === "anchor") { wrap.appendChild(anchorField(inp)); return; }
        var f = el("label", "odi-field");
        f.appendChild(el("span", "", inp.label));
        var c;
        if (inp.type === "source" || inp.type === "choice") {
          c = el("select");
          (inp.type === "source" ? SOURCES : inp.options).forEach(function (o) {
            var opt = el("option", "", o); opt.value = o; c.appendChild(opt);
          });
          c.value = input[inp.key];
          c.addEventListener("change", function () { set(inp.key, c.value, "params"); });
        } else if (inp.type === "bool") {
          c = el("input"); c.type = "checkbox"; c.checked = !!input[inp.key];
          c.addEventListener("change", function () { set(inp.key, c.checked, "params"); });
        } else {
          c = el("input"); c.type = "number"; c.value = input[inp.key];
          if (inp.min !== null) c.min = inp.min;
          if (inp.max !== null) c.max = inp.max;
          c.step = inp.type === "int" ? 1 : (inp.step || "any");
          c.addEventListener("change", function () { set(inp.key, clean(inp, c.value), "params"); });
        }
        f.appendChild(c);
        wrap.appendChild(f);
      });
      function anchorField(inp) {
        var sym = chartSide.symbol();
        var t = ((a.anchors || {})[sym] || {})[inp.key];
        var f = el("div", "odi-field odi-anchor-field");
        f.appendChild(el("span", "", inp.label + (sym ? " on " + sym : "")));
        f.appendChild(el("span", "odi-anchor-at", t ? t.replace("T", " ").slice(0, 16) + " ET" : "not set"));
        f.appendChild(button("Pick on chart", function () {
          pickAnchor(a.uid, inp.key, catalog.title(catalog.byId[a.id]) || a.id);
        }));
        if (t) f.appendChild(button("Clear", function () { setAnchor(a.uid, inp.key, null); }));
        return f;
      }
      def.plots.concat(def.fills).forEach(function (p) {
        var f = el("label", "odi-field");
        f.appendChild(el("span", "", p.label || "Fill"));
        var c = el("input"); c.type = "color";
        c.value = (a.style && HEX.test(a.style[p.key] || "")) ? a.style[p.key] : p.color;
        c.addEventListener("change", function () { set(p.key, c.value, "style"); });
        f.appendChild(c);
        wrap.appendChild(f);
      });
      return wrap;
    }

    function addRow() {
      var box = el("div", "odi-section odi-add");
      var pick = el("select");
      pick.setAttribute("aria-label", "Indicator to add");
      [["Built in", true], ["Yours", false]].forEach(function (g) {
        var group = el("optgroup");
        group.label = g[0];
        catalog.list.filter(function (e) { return e.builtin === g[1]; }).forEach(function (e) {
          var o = el("option", "", catalog.title(e) + (e.error ? " (has an error)" : ""));
          o.value = e.id;
          o.disabled = !!e.error;
          group.appendChild(o);
        });
        if (group.children.length) pick.appendChild(group);
      });
      box.appendChild(pick);
      box.appendChild(button("Add", function () {
        if (!pick.value) return;
        var l = settingsList().slice();
        l.push({ uid: newUid(), id: pick.value, params: {}, style: {}, hidden: false });
        save(l);
      }));
      return box;
    }

    // The member's own: write, edit, share, remove; or paste one in.
    function mineList() {
      var box = el("div", "odi-section");
      box.appendChild(el("h3", "odi-title", "Your indicators"));
      var mine = catalog.list.filter(function (e) { return !e.builtin; });
      if (!mine.length) box.appendChild(el("p", "odi-empty", "Write one, ask the AI for one, or paste in one a member shared."));
      mine.forEach(function (e) {
        var row = el("div", "odi-row-head");
        row.appendChild(el("span", "odi-name", e.name));
        if (ORIGIN_NOTE[e.origin]) row.appendChild(el("span", "odi-tag", ORIGIN_NOTE[e.origin]));
        if (e.error) row.appendChild(el("span", "odi-problem", e.error));
        row.appendChild(el("span", "odi-spacer"));
        row.appendChild(button("Edit", function () { openEditor({ id: e.id, name: e.name, code: e.code, origin: e.origin }); }));
        row.appendChild(button("Copy to share", function () { share(e); }));
        row.appendChild(button("Delete", function () { remove(e); }));
        box.appendChild(row);
      });
      var bar = el("div", "odi-buttons");
      bar.appendChild(button("Ask the AI for one", function () {
        openEditor({ id: null, name: "", code: "", origin: "mine" });
        var a = body.querySelector(".odi-ai-ask");
        if (a) a.focus();
      }));
      bar.appendChild(button("Write one", function () {
        openEditor({ id: null, name: "", code: STARTER, origin: "mine" });
      }));
      bar.appendChild(button("Paste a TradingView script", function () {
        openEditor({ id: null, name: "", code: "", origin: "ai", pineMode: true });
      }));
      bar.appendChild(button("Paste one in", function () { openEditor({ id: null, name: "", code: "", origin: "imported", importing: true }); }));
      var file = el("input");
      file.type = "file";
      file.accept = ".json,.txt,.js";
      file.hidden = true;
      file.addEventListener("change", function () {
        var f = file.files && file.files[0];
        if (!f) return;
        f.text().then(function (t) { openEditor(Object.assign({ id: null, origin: "imported" }, unpack(t))); });
      });
      bar.appendChild(file);
      bar.appendChild(button("Open a file", function () { file.click(); }));
      box.appendChild(bar);
      return box;
    }

    function share(e) {
      var text = JSON.stringify({ format: SHARE_FORMAT, version: 1, name: e.name, code: e.code }, null, 1);
      var done = function () { note("Copied “" + e.name + "”: paste it to whoever you're sharing with."); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () { showText(text); });
      } else {
        showText(text);
      }
    }

    function showText(text) {
      var t = el("textarea", "odi-code");
      t.value = text;
      t.readOnly = true;
      body.appendChild(t);
      t.select();
      note("Copy the text above to share it.");
    }

    function remove(e) {
      var inUse = settingsList().some(function (a) { return a.id === e.id; });
      if (!removeArmed[e.id]) {
        removeArmed[e.id] = true;
        note("Press Delete again to remove “" + e.name + "” for good" + (inUse ? " (it's on the chart: it comes off too)." : "."));
        setTimeout(function () { delete removeArmed[e.id]; }, 5000);
        return;
      }
      delete removeArmed[e.id];
      fetch("/api/chart/indicators/" + encodeURIComponent(e.id), { method: "DELETE" })
        .then(getJSON)
        .then(function () {
          if (inUse) save(settingsList().filter(function (a) { return a.id !== e.id; }));
          return catalog.load(true);
        })
        .then(function () { note("Deleted “" + e.name + "”."); draw(); })
        .catch(function (err) { note(err.message); });
    }
    var removeArmed = {};

    // -- the editor ----------------------------------------------------------
    // Code is always shown before it's saved, whoever wrote it.

    function openEditor(state) {
      editing = Object.assign({ status: "", def: null }, state);
      draw();
    }

    function closeEditor() {
      editing = null;
      chartSide.setPreview(null);
      draw();
    }

    // A line of help with a "?" to the rest in the Help tab (js/help.js).
    function helped(text, helpId) {
      var p = el("p", "odi-help", text + " ");
      var q = el("button", "help-q", "?");
      q.type = "button";
      q.title = "More in Help";
      q.setAttribute("aria-label", "Help");
      q.setAttribute("data-help", helpId);
      p.appendChild(q);
      return p;
    }

    function editor() {
      var box = el("div", "odi-section odi-editor");
      box.appendChild(el("h3", "odi-title", editing.id ? "Edit “" + editing.name + "”" :
                                            editing.importing ? "Paste in an indicator" :
                                            editing.pineMode ? "Convert a TradingView script" : "New indicator"));
      if (editing.importing) {
        box.appendChild(el("p", "odi-help",
          "Paste what another member copied with “Copy to share”, or an indicator's code. " +
          "Read it before saving: it runs only in the indicator sandbox, which can't reach the network, " +
          "your keys or files, but check it does what it says."));
      }
      if (ORIGIN_NOTE[editing.origin] && !editing.pineMode) {
        box.appendChild(el("p", "odi-tag-line", ORIGIN_NOTE[editing.origin] + ". " + UNCHECKED));
      }
      if (!editing.importing) box.appendChild(aiBox());
      if (editing.aiNote) box.appendChild(el("p", "odi-help", editing.aiNote));
      if (editing.pineMode) {   // nothing to show or save until it's converted
        var waiting = el("p", "odi-status" + (editing.statusBad ? " odi-problem" : ""), editing.status);
        editing.statusEl = waiting;
        var close = el("div", "odi-buttons");
        close.appendChild(button("Close", closeEditor));
        box.appendChild(waiting);
        box.appendChild(close);
        return box;
      }
      var name = el("input", "odi-name-input");
      name.type = "text";
      name.placeholder = "Name";
      name.maxLength = 80;
      name.value = editing.name || "";
      name.addEventListener("input", function () { editing.name = name.value; });
      var code = el("textarea", "odi-code");
      code.spellcheck = false;
      code.value = editing.code || "";
      code.setAttribute("aria-label", "Indicator code");
      code.addEventListener("input", function () {
        editing.code = code.value;
        if (editing.importing) {
          var got = unpack(code.value);
          if (got.name && !name.value) { name.value = got.name; editing.name = got.name; }
        }
      });
      code.addEventListener("keydown", function (ev) {
        if (ev.key === "Tab") {   // a tab key types two spaces, not leaves the box
          ev.preventDefault();
          var s = code.selectionStart;
          code.value = code.value.slice(0, s) + "  " + code.value.slice(code.selectionEnd);
          code.selectionStart = code.selectionEnd = s + 2;
          editing.code = code.value;
        }
      });
      box.appendChild(name);
      box.appendChild(code);
      var status = el("p", "odi-status" + (editing.statusBad ? " odi-problem" : ""), editing.status);
      editing.statusEl = status;
      var bar = el("div", "odi-buttons");
      bar.appendChild(button("Preview on the chart", function () { preview(); }));
      bar.appendChild(button("Save", function () { saveEditor(); }, "od-primary"));
      bar.appendChild(button("Close", closeEditor));
      box.appendChild(bar);
      box.appendChild(status);
      box.appendChild(helped("It runs in a sandbox with no network, keys or files.",
                             "help-chart-writing-an-indicator"));
      return box;
    }

    // Ask the member's AI model (the AI tab's connection) to write the
    // indicator, change the one in the editor, or answer a question about
    // it. What it writes goes into the editor and onto the chart as a
    // preview; saving is still the member's click. Its answers in words
    // stay above the box, and go back with the next question.
    function aiBox() {
      if (editing.pineMode) return pineBox();
      var wrap = el("div", "odi-ai");
      var changing = function () { return !!(editing.code && editing.code.trim() && editing.code !== STARTER); };
      (editing.aiTalk || []).forEach(function (m) {
        if (m.shown) wrap.appendChild(el("p", "odi-ai-" + (m.role === "user" ? "q" : "a"), m.shown));
      });
      var ask = el("textarea", "odi-ai-ask");
      ask.rows = 2;
      ask.maxLength = 2000;
      ask.placeholder = changing() ? "What to change, or a question, e.g. “make the line dashed red” or “how do I read this?”"
                                   : "Describe the indicator, or ask about one, e.g. “Keltner channels, 20 EMA with 2 ATR bands”";
      ask.value = editing.aiAsk || "";
      ask.setAttribute("aria-label", "What to ask the AI");
      ask.addEventListener("input", function () { editing.aiAsk = ask.value; });
      var go = button(changing() ? "Ask the AI" : "Ask the AI to write it", function () {
        if (!ask.value.trim()) { setStatus("Say what the indicator should show, or ask a question, first.", true); return; }
        askAI(ask.value, changing() ? editing.code : null, null, go);
      }, "od-primary");
      var row = el("div", "odi-buttons");
      row.appendChild(go);
      if (editing.lastError && changing()) {
        row.appendChild(button("Ask the AI to fix the error", function () {
          askAI("Fix the error.", editing.code, editing.lastError, go);
        }));
      }
      wrap.appendChild(ask);
      wrap.appendChild(row);
      wrap.appendChild(helped("Goes to your own AI provider: your words, and the code when changing it. " +
                              "Read what it writes before saving.", "help-chart-writing-one-with-ai"));
      return wrap;
    }

    // A TradingView script's Pine code, converted by the member's AI model.
    // Once converted, the editor is the usual one, "Ask the AI" included,
    // for fixing what didn't carry over.
    function pineBox() {
      var wrap = el("div", "odi-ai");
      wrap.appendChild(helped("Paste all of the script's “Source code”. Someone else's script is " +
                              "theirs: its license says what you may do with it.",
                              "help-chart-converting-a-tradingview-script"));
      var pine = el("textarea", "odi-code odi-pine");
      pine.spellcheck = false;
      pine.placeholder = "//@version=5\nindicator(\"...\", overlay=true)\n...";
      pine.value = editing.pine || "";
      pine.setAttribute("aria-label", "The TradingView script's Pine code");
      pine.addEventListener("input", function () { editing.pine = pine.value; });
      var notes = el("input", "odi-name-input");
      notes.type = "text";
      notes.maxLength = 2000;
      notes.placeholder = "Anything to change while converting (optional)";
      notes.value = editing.aiAsk || "";
      notes.addEventListener("input", function () { editing.aiAsk = notes.value; });
      var go = button("Convert it with the AI", function () {
        if (!pine.value.trim()) { setStatus("Paste the script's Pine code first.", true); return; }
        askAI(notes.value, null, null, go, pine.value);
      }, "od-primary");
      wrap.appendChild(pine);
      wrap.appendChild(notes);
      var row = el("div", "odi-buttons");
      row.appendChild(go);
      wrap.appendChild(row);
      wrap.appendChild(el("p", "odi-help",
        "Goes to your own AI provider: the script and your note. What this app can't draw is left out " +
        "and noted at the top of the result."));
      return wrap;
    }

    function askAI(request, code, problem, go, pine) {
      // Every AI button, so a second click can't send a second request.
      var buttons = Array.prototype.slice.call(go.parentNode.querySelectorAll("button"));
      buttons.forEach(function (b) { b.disabled = true; });
      setStatus(pine ? "Converting with your AI model… (a long script on a free model can take a few minutes)"
                     : "Asking your AI model… (a free model can take a minute)");
      var talk = (editing.aiTalk || []).map(function (m) { return { role: m.role, content: m.content }; });
      var body = pine ? { pine: pine, request: request }
                      : { request: request, code: code, problem: problem, talk: talk };
      // The AI tab's pick, with the connection it was made for: the server
      // leaves it out when another connection serves now.
      var picked = "";
      try { picked = localStorage.getItem(MODEL_KEY) || ""; } catch (e) { /* none: the connection's own */ }
      var pick = null;
      try { pick = JSON.parse(picked); } catch (e) { /* an older copy's bare id */ }
      if (pick && typeof pick === "object") {
        if (typeof pick.model === "string") body.model = pick.model;
        if (typeof pick.connection === "string") body.connection = pick.connection;
      } else if (picked) {
        body.model = picked;
      }
      fetch("/api/chart/ai-indicator", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }).then(getJSON).then(function (r) {
        if (!editing) return;
        // Kept for the next question; only what was asked shows, not the
        // code sent with it.
        var said = function (role, content, shown) {
          editing.aiTalk = (editing.aiTalk || []).concat([{ role: role, content: content, shown: shown }]).slice(-8);
        };
        if (!pine && !problem) said("user", request.trim(), request.trim());
        // Models asked first that didn't answer (busy, gone), as the AI tab
        // says them, so a pick passed over isn't a mystery.
        var skipped = (r.skipped || []).map(function (s) { return " Skipped " + s.model + ": " + s.error; }).join("");
        if (r.answer) {
          said("assistant", r.answer, r.answer);
          editing.aiAsk = "";
          editing.aiNote = "";
          editing.status = "Answered by " + r.model + ". The code is unchanged." + skipped;
          editing.statusBad = false;
          draw();
          return;
        }
        if (!pine && !problem) said("assistant", "(Wrote the code now in the editor.)", "Wrote the code: it's in the editor and previewing on the chart.");
        editing.code = r.code;
        editing.origin = "ai";
        editing.importing = false;
        editing.pineMode = false;
        editing.lastError = null;
        editing.aiAsk = "";
        editing.aiNote = (pine ? "Converted by " : "Written by ") + r.model +
          ". Preview it, read the code, then save it or ask for changes." + skipped;
        draw();
        preview();
      }).catch(function (e) {
        if (!editing) return;
        buttons.forEach(function (b) { b.disabled = false; });
        setStatus(/llm/.test(e.message) || /503/.test(e.message)
          ? "No AI connected: add one on the Connections tab (the AI tab uses the same)."
          : "The AI couldn't write it: " + e.message, true);
      });
    }

    function setStatus(msg, bad) {
      editing.status = msg;
      editing.statusBad = !!bad;
      if (editing.statusEl) {
        editing.statusEl.textContent = msg;
        editing.statusEl.classList.toggle("odi-problem", !!bad);
      }
    }

    // Shared text ({"format": ...}) or bare code.
    function unpack(t) {
      try {
        var j = JSON.parse(t);
        if (j && j.format === SHARE_FORMAT && typeof j.code === "string") {
          return { name: typeof j.name === "string" ? j.name : "", code: j.code };
        }
      } catch (e) { /* not shared text: code */ }
      return { name: "", code: t };
    }

    function codeNow() { return editing.importing ? unpack(editing.code).code : editing.code; }

    function check() {
      var code = codeNow();
      if (!code.trim()) return Promise.reject(new Error("there's no code"));
      return sandbox.describe(code).then(function (def) {
        var bars = chartSide.bars();
        if (!bars.length) return def;
        return sandbox.run(code, bars, inputsOf(def, {})).then(function (out) {
          checkPlots(def, out, bars.length);
          return def;
        });
      });
    }

    function preview() {
      setStatus("Checking…");
      check().then(function (def) {
        editing.def = def;
        if (!editing.name) {
          editing.name = def.name;
          var n = body.querySelector(".odi-name-input");
          if (n) n.value = def.name;
        }
        return chartSide.setPreview({ code: codeNow(), def: def, params: {} }).then(function () {
          setStatus("Previewing “" + def.name + "” on the chart (not saved).");
        });
      }).catch(function (e) {
        var hadFix = !!editing.lastError;
        editing.lastError = e.message;
        setStatus(e.message, true);
        if (!hadFix) draw();   // shows "fix the error"
      });
    }

    function saveEditor() {
      setStatus("Checking…");
      var code = codeNow();
      check().then(function (def) {
        var id = editing.id || newId();
        var isNew = !editing.id;
        return saveMine(id, { name: (editing.name || def.name).trim(), code: code, origin: editing.origin })
          .then(function () { return catalog.load(true); })
          .then(function () {
            if (isNew) {
              var l = settingsList().slice();
              l.push({ uid: newUid(), id: id, params: {}, style: {}, hidden: false });
              save(l);
            }
            note("Saved “" + (editing.name || def.name) + "”" + (isNew ? " and put it on the chart." : "."));
            closeEditor();
          });
      }).catch(function (e) { setStatus("Not saved: " + e.message, true); });
    }

    function button(label, fn, cls) {
      var b = el("button", "od-button odi-button" + (cls ? " " + cls : ""), label);
      b.type = "button";
      b.addEventListener("click", fn);
      return b;
    }

    // Redrawn as settings, the list or problems change, except while the
    // editor is open: rebuilding it would take the cursor out of the code.
    function refresh() { if (!editing) draw(); }
    document.addEventListener("chart:settings", refresh);
    document.addEventListener("chart:indicators", refresh);

    return {
      problems: function (p) { problems = p; refresh(); },
      note: note,
      openEditor: openEditor,
      editing: function () { return editing; },
      setStatus: setStatus,
      redraw: draw,
    };
  }

  var STARTER = [
    "indicator({",
    "  name: \"My indicator\",",
    "  short: \"MINE\",",
    "  overlay: true,",
    "  inputs: {",
    "    length: { label: \"Length\", type: \"int\", default: 20, min: 1, max: 500 },",
    "  },",
    "  plots: {",
    "    line: { label: \"Line\", type: \"line\", color: \"#f0a020\" },",
    "  },",
    "  calc: function (bars, input, ta) {",
    "    return { line: ta.sma(ta.source(bars, \"close\"), input.length) };",
    "  },",
    "});",
    "",
  ].join("\n");

  window.ODIndicators = {
    attach: attach, catalog: catalog, sandbox: sandbox, checkDef: checkDef, checkPlots: checkPlots, inputsOf: inputsOf,
  };
})();
