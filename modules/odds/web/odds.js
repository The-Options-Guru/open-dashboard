// The Odds tab, from /api/m/odds/: a prediction market's open events in one
// category (Fed and rates, the economy, yields, oil...), busiest first,
// each with its outcomes' chances and how far they moved in a day and a
// week. "Chart" draws how the likeliest outcomes' chances moved (history).
//
// Odds move all day, so while the tab is on screen it asks again every two
// minutes (the server keeps a reply that long). The Find box filters what's
// on screen, without asking.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var getJSON = OpenDashboard.util.getJSON;

  var $ = function (id) { return document.getElementById(id); };
  var listEl = $("oddsItems");
  if (!listEl) return;
  var panel = listEl.closest(".module-panel") || document;
  var API = "/api/m/odds/";
  var REFRESH_MS = 2 * 60 * 1000;
  var SHOWN = 8;          // outcomes listed before "Show all"
  var CHARTED = 4;        // the likeliest outcomes drawn
  var SVG = "http://www.w3.org/2000/svg";

  var replies = {};       // category -> {body, at}
  var open = {};          // event id -> true: its chart is shown
  var whole = {};         // event id -> true: every outcome listed
  var histories = {};     // outcome id + ":" + days -> {points, at} or {error, at}
  var asking = {};        // the same keys, while their history is being fetched
  var seq = 0;
  var timer = null;

  function tabShown() { return panel === document || !panel.hidden; }
  function category() { return $("oddsCategory").value; }
  function days() { return $("oddsDays").value; }

  function svg(tag, attrs) {
    var e = document.createElementNS(SVG, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }

  function status(text, error) {
    $("oddsStatus").textContent = text || "";
    $("oddsStatus").classList.toggle("error", !!error);
  }

  function chance(c) {
    if (c < 0.005) return "<1%";
    if (c > 0.995) return ">99%";
    return Math.round(c * 100) + "%";
  }
  // A move in percentage points; "" for none worth showing.
  function move(d) {
    if (d == null || Math.abs(d) < 0.005) return "";
    return (d > 0 ? "+" : "−") + Math.round(Math.abs(d) * 100) + " pts";
  }
  function moveClass(d) { return d == null || Math.abs(d) < 0.005 ? "odds-flat" : d > 0 ? "odds-up" : "odds-down"; }
  function money(v) {
    var a = Math.abs(v || 0);
    if (a >= 1e9) return "$" + (v / 1e9).toFixed(1) + "B";
    if (a >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
    if (a >= 1e3) return "$" + (v / 1e3).toFixed(0) + "K";
    return "$" + Math.round(v || 0);
  }
  function ends(epoch) {
    if (!epoch) return "";
    var d = new Date(epoch * 1000);
    return "ends " + d.toLocaleDateString("en-US", { month: "short", day: "numeric",
      year: d.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined });
  }
  function ago(ms) {
    var s = Math.max(0, (Date.now() - ms) / 1000);
    return s < 60 ? "just now" : Math.floor(s / 60) + "m ago";
  }

  // -- the list --------------------------------------------------------------------

  function matches(e, find) {
    if (!find) return true;
    if (e.title.toUpperCase().indexOf(find) >= 0) return true;
    return e.outcomes.some(function (o) { return o.label.toUpperCase().indexOf(find) >= 0; });
  }

  function outcomeRow(o) {
    var tr = el("tr");
    var label = el("td", "odds-label", o.label);
    label.title = o.label;
    tr.appendChild(label);
    var barCell = el("td", "odds-bar-cell");
    var bar = el("div", "odds-bar");
    var fill = el("span");
    fill.style.width = Math.max(0, Math.min(100, o.chance * 100)).toFixed(1) + "%";
    bar.appendChild(fill);
    barCell.appendChild(bar);
    tr.appendChild(barCell);
    tr.appendChild(el("td", "odds-chance", chance(o.chance)));
    tr.appendChild(el("td", moveClass(o.day_change), move(o.day_change)));
    tr.appendChild(el("td", moveClass(o.week_change), move(o.week_change)));
    return tr;
  }

  function card(e) {
    var box = el("div", "odds-event");
    var head = el("div", "odds-head");
    var title = el("a", "odds-event-title", e.title);
    if (/^https:\/\//.test(e.url)) {
      title.href = e.url;
      title.target = "_blank";
      title.rel = "noopener noreferrer";
      title.title = "Open on the prediction market's site";
    }
    head.appendChild(title);
    box.appendChild(head);
    box.appendChild(el("div", "odds-meta",
      [ends(e.ends), money(e.volume_24h) + " traded in 24h", money(e.volume) + " in all"].filter(Boolean).join(" · ")));

    var t = el("table", "odds-table");
    var hr = el("tr");
    ["Outcome", "", "Chance", "Day", "Week"].forEach(function (h) { hr.appendChild(el("th", null, h)); });
    t.appendChild(hr);
    var rows = whole[e.id] ? e.outcomes : e.outcomes.slice(0, SHOWN);
    rows.forEach(function (o) { t.appendChild(outcomeRow(o)); });
    box.appendChild(t);

    var actions = el("div", "odds-actions");
    var chartBtn = el("button", "odds-link", open[e.id] ? "Hide chart" : "Chart");
    chartBtn.type = "button";
    chartBtn.addEventListener("click", function () {
      open[e.id] = !open[e.id];
      render();
    });
    actions.appendChild(chartBtn);
    if (e.outcomes.length > SHOWN) {
      var more = el("button", "odds-link", whole[e.id] ? "Show fewer" : "Show all " + e.outcomes.length);
      more.type = "button";
      more.addEventListener("click", function () {
        whole[e.id] = !whole[e.id];
        render();
      });
      actions.appendChild(more);
    }
    box.appendChild(actions);
    if (open[e.id]) box.appendChild(chart(e));
    return box;
  }

  // -- charts ----------------------------------------------------------------------

  function charted(e) {
    return e.outcomes.filter(function (o) { return o.id; }).slice()
      .sort(function (a, b) { return b.chance - a.chance; }).slice(0, CHARTED);
  }

  function chart(e) {
    var box = el("div", "odds-chart");
    var series = charted(e);
    if (!series.length) {
      box.appendChild(el("div", "odds-chart-note", "No history for this event."));
      return box;
    }
    series.forEach(function (o) { fetchHistory(o.id); });   // when missing or old
    var got = series.map(function (o) { return histories[o.id + ":" + days()]; });
    if (got.some(function (h) { return !h; })) {
      box.appendChild(el("div", "odds-chart-note", "Loading the chart…"));
      return box;
    }
    var failed = got.filter(function (h) { return h.error; });
    if (failed.length === got.length) {
      box.appendChild(el("div", "odds-chart-note", "Couldn't load the chart: " + failed[0].error));
      return box;
    }
    var W = 360, H = 124, L = 30, R = 4, T = 10, B = 14;
    var t0 = Infinity, t1 = -Infinity, top = 0.1;
    got.forEach(function (h) {
      (h.points || []).forEach(function (p) {
        t0 = Math.min(t0, p.t); t1 = Math.max(t1, p.t); top = Math.max(top, p.chance);
      });
    });
    if (!(t1 > t0)) {
      box.appendChild(el("div", "odds-chart-note", "Not enough history to draw yet."));
      return box;
    }
    top = Math.min(1, Math.ceil(top * 10) / 10);
    var x = function (t) { return L + (t - t0) / (t1 - t0) * (W - L - R); };
    var y = function (c) { return T + (1 - c / top) * (H - T - B); };
    var s = svg("svg", { viewBox: "0 0 " + W + " " + H, role: "img",
      "aria-label": "How the likeliest outcomes' chances moved" });
    [0, top / 2, top].forEach(function (c) {
      s.appendChild(svg("line", { x1: L, x2: W - R, y1: y(c), y2: y(c), "class": "odds-grid" }));
      var lab = svg("text", { x: L - 4, y: y(c) + 3, "text-anchor": "end", "class": "odds-axis-label" });
      lab.textContent = Math.round(c * 100) + "%";
      s.appendChild(lab);
    });
    var legend = el("div", "odds-legend");
    series.forEach(function (o, i) {
      var pts = (got[i].points || []);
      if (pts.length) {
        var line = svg("polyline", { "class": "odds-s" + i, points: pts.map(function (p) {
          return x(p.t).toFixed(1) + "," + y(p.chance).toFixed(1);
        }).join(" ") });
        var tip = svg("title");
        tip.textContent = o.label + ": " + chance(pts[0].chance) + " → " + chance(pts[pts.length - 1].chance);
        line.appendChild(tip);
        s.appendChild(line);
      }
      var key = el("span", "odds-s" + i);
      key.appendChild(el("i"));
      key.appendChild(document.createTextNode(o.label + " " + chance(o.chance)));
      legend.appendChild(key);
    });
    var first = new Date(t0 * 1000), last = new Date(t1 * 1000);
    var fmt = days() === "1" ? { hour: "numeric", minute: "2-digit" } : { month: "short", day: "numeric" };
    [[first, L, "start"], [last, W - R, "end"]].forEach(function (a) {
      var lab = svg("text", { x: a[1], y: H - 2, "text-anchor": a[2], "class": "odds-axis-label" });
      lab.textContent = a[0].toLocaleString("en-US", fmt);
      s.appendChild(lab);
    });
    box.appendChild(s);
    box.appendChild(legend);
    return box;
  }

  function fetchHistory(id) {
    var key = id + ":" + days(), h = histories[key];
    if (asking[key] || (h && Date.now() - h.at < REFRESH_MS)) return;
    asking[key] = true;   // an old one stays on screen until the new one comes
    getJSON(API + "history?id=" + encodeURIComponent(id) + "&days=" + days())
      .then(function (body) { histories[key] = { points: body.points, at: Date.now() }; })
      .catch(function (err) { histories[key] = { error: err.message, at: Date.now() }; })
      .then(function () {
        delete asking[key];
        if (Object.keys(histories).length > 400) histories = {};
        render();
      });
  }

  // -- loading ---------------------------------------------------------------------

  function render() {
    var got = replies[category()];
    var body = got && got.body;
    listEl.innerHTML = "";
    var label = $("oddsCategory").selectedOptions[0];
    $("oddsTitle").textContent = label ? label.textContent + " odds" : "Event odds";
    $("oddsWhen").textContent = body ? "from " + body.source + " · " + ago(got.at) : "";
    if (!body) return;
    var find = $("oddsFilter").value.trim().toUpperCase();
    var items = body.items.filter(function (e) { return matches(e, find); });
    if (!items.length) {
      listEl.appendChild(el("div", "odds-empty", body.items.length
        ? "None of the " + body.items.length + " events match “" + $("oddsFilter").value.trim() + "”."
        : "No open events in this category right now."));
      return;
    }
    items.forEach(function (e) { listEl.appendChild(card(e)); });
  }

  function fillCategories(list) {
    var select = $("oddsCategory");
    var have = Array.prototype.map.call(select.options, function (o) { return o.value; }).join(",");
    if (have === list.map(function (c) { return c.id; }).join(",")) return;
    var chosen = select.value;
    select.innerHTML = "";
    list.forEach(function (c) {
      var o = el("option", null, c.label);
      o.value = c.id;
      select.appendChild(o);
    });
    if (list.some(function (c) { return c.id === chosen; })) select.value = chosen;
  }

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(function () { if (tabShown()) load(); }, ms);
  }

  function load() {
    var cat = category(), mine = ++seq;
    if (!replies[cat]) status("Loading…");
    getJSON(API + "events?category=" + encodeURIComponent(cat))
      .then(function (body) {
        if (mine !== seq) return;
        replies[body.category] = { body: body, at: Date.now() };
        fillCategories(body.categories);
        status("");
        render();
        schedule(REFRESH_MS);
      })
      .catch(function (err) {
        if (mine !== seq) return;
        status("Couldn't load: " + err.message, true);   // the last good list stays
        schedule(REFRESH_MS);
      });
  }

  // Show what's kept at once; ask again only when it's old.
  function refresh() {
    render();
    var got = replies[category()];
    if (!got || Date.now() - got.at > REFRESH_MS) load();
    else schedule(REFRESH_MS - (Date.now() - got.at));
  }

  $("oddsCategory").addEventListener("change", function () { seq++; status(""); refresh(); });
  $("oddsDays").addEventListener("change", render);
  $("oddsFilter").addEventListener("input", render);
  document.addEventListener("od:selection", function (ev) {
    // The selection bar's Refresh asks again now; a new symbol changes nothing here.
    if (ev.detail && ev.detail.refresh && tabShown()) { seq++; histories = {}; load(); }
  });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "odds") refresh();
    else clearTimeout(timer);
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && tabShown()) refresh();
  });

  if (tabShown()) refresh();   // the page opened on this tab
})();
