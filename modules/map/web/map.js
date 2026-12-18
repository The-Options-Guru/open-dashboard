// The Map tab, from /api/m/map/board: every company on the app's list (the
// S&P 500's members) as a bubble inside its sector. A bubble's area is the
// company's market value (the list's rough size, not a live figure), its
// colour how far the price has moved since the last close.
//
// The sizes never change while the page is open, so the bubbles are placed
// once (and again when the window's shape changes much); a new reading only
// recolours them. While the tab is on screen it asks again as often as the
// source says is worth it (refresh_s: a minute).

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var svgEl = OpenDashboard.util.svgEl;
  var getJSON = OpenDashboard.util.getJSON;
  var etClock = OpenDashboard.util.etClock;

  var $ = function (id) { return document.getElementById(id); };
  var box = $("mapBox");
  if (!box) return;
  var panel = box.closest(".module-panel") || document;
  var tip = $("mapTip");
  var API = "/api/m/map/board";
  var WIDTH = 1200;       // the drawing's width, in its own units
  var GAP = 1.2;          // between bubbles, in the same units
  var HEAD = 18;          // room around a sector, for its name above it
  var FLAT = 0.005;       // a change below this (in %) counts as none

  var reply = null;       // {body, at}
  var layout = null;      // {aspect, w, h, sectors: [{name, x, y, r, items: [{c, x, y, r}]}]}
  var seq = 0;
  var timer = null;

  function tabShown() { return panel === document || !panel.hidden; }
  function range() { return +$("mapRange").value || 3; }

  function status(text, error) {
    $("mapStatus").textContent = text || "";
    $("mapStatus").classList.toggle("error", !!error);
  }

  // -- placing the bubbles ---------------------------------------------------------

  // Places circles ({r}) touching one another, largest first, each at the
  // free spot nearest the middle of those already placed (by area, so the
  // group stays round rather than growing around the first); `aspect`
  // above 1 makes the group wider than tall. Returns them with x and y set.
  function pack(circles, aspect) {
    var placed = [], midX = 0, midY = 0, area = 0;
    function add(c) {
      placed.push(c);
      var a = c.r * c.r;
      midX = (midX * area + c.x * a) / (area + a);
      midY = (midY * area + c.y * a) / (area + a);
      area += a;
    }
    var order = circles.slice().sort(function (a, b) { return b.r - a.r; });
    function free(x, y, r) {
      for (var k = 0; k < placed.length; k++) {
        var p = placed[k], dx = p.x - x, dy = p.y - y, d = p.r + r - 1e-6;
        if (dx * dx + dy * dy < d * d) return false;
      }
      return true;
    }
    order.forEach(function (c, n) {
      if (n === 0) { c.x = 0; c.y = 0; add(c); return; }
      if (n === 1) { c.x = placed[0].r + c.r; c.y = 0; add(c); return; }
      var best = null, bestScore = Infinity;
      for (var i = 0; i < placed.length; i++) {
        for (var j = i + 1; j < placed.length; j++) {
          var a = placed[i], b = placed[j];
          var dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy);
          var ra = a.r + c.r, rb = b.r + c.r;
          if (d > ra + rb || d === 0) continue;         // too far apart to touch both
          var along = (d * d + ra * ra - rb * rb) / (2 * d);
          var off = Math.sqrt(Math.max(0, ra * ra - along * along));
          var mx = a.x + dx / d * along, my = a.y + dy / d * along;
          for (var side = -1; side <= 1; side += 2) {
            var x = mx - side * dy / d * off, y = my + side * dx / d * off;
            var sx = (x - midX) / aspect, sy = y - midY;
            var score = sx * sx + sy * sy;
            if (score < bestScore && free(x, y, c.r)) { best = { x: x, y: y }; bestScore = score; }
          }
        }
      }
      if (!best) best = { x: placed[n - 1].x + placed[n - 1].r + c.r, y: placed[n - 1].y };   // never, in practice
      c.x = best.x; c.y = best.y;
      add(c);
    });
    return order;
  }

  // The middle and radius of a circle around a packed group.
  function around(circles) {
    var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    circles.forEach(function (c) {
      x0 = Math.min(x0, c.x - c.r); x1 = Math.max(x1, c.x + c.r);
      y0 = Math.min(y0, c.y - c.r); y1 = Math.max(y1, c.y + c.r);
    });
    var cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, r = 0;
    circles.forEach(function (c) {
      r = Math.max(r, Math.sqrt((c.x - cx) * (c.x - cx) + (c.y - cy) * (c.y - cy)) + c.r);
    });
    return { x: cx, y: cy, r: r };
  }

  function wanted() {
    var w = box.clientWidth || 1200;
    var h = Math.max(420, window.innerHeight - 250);
    return Math.max(1.1, Math.min(2.6, w / h));
  }

  function place(companies, aspect) {
    var bySector = {}, names = [];
    companies.forEach(function (c) {
      if (!bySector[c.sector]) { bySector[c.sector] = []; names.push(c.sector); }
      bySector[c.sector].push(c);
    });
    // Drawn once at a guessed scale, then stretched to WIDTH and drawn
    // again, so the gaps and the room for names come out the right size.
    var scale = 1.3, out = null;
    for (var pass = 0; pass < 3; pass++) {
      var sectors = names.map(function (name) {
        var items = pack(bySector[name].map(function (c) {
          return { c: c, r: Math.sqrt(c.size) * scale + GAP / 2 };
        }), 1);
        var ring = around(items);
        items.forEach(function (i) { i.x -= ring.x; i.y -= ring.y; i.r -= GAP / 2; });
        return { name: name, items: items, ring: ring.r, r: ring.r + HEAD };
      });
      pack(sectors, aspect);
      var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      sectors.forEach(function (s) {
        x0 = Math.min(x0, s.x - s.r); x1 = Math.max(x1, s.x + s.r);
        y0 = Math.min(y0, s.y - s.r); y1 = Math.max(y1, s.y + s.r);
      });
      sectors.forEach(function (s) { s.x -= x0; s.y -= y0; });
      out = { aspect: aspect, w: x1 - x0, h: y1 - y0, sectors: sectors };
      if (Math.abs(out.w - WIDTH) < 12) break;
      scale *= WIDTH / out.w;
    }
    return out;
  }

  // -- drawing ---------------------------------------------------------------------

  function colour(change) {
    if (change == null) return "var(--grid)";
    var share = Math.min(1, Math.abs(change) / range());
    if (share * range() < FLAT) return "var(--diverge-mid)";
    return "color-mix(in oklab, " + (change > 0 ? "var(--bull)" : "var(--bear)") + " " +
      Math.round(15 + share * 85) + "%, var(--diverge-mid))";
  }
  function pct(change) {
    if (change == null) return "no price";
    return (change > 0 ? "+" : change < 0 ? "−" : "") + Math.abs(change).toFixed(2) + "%";
  }
  function direction(change) {
    return change == null || Math.abs(change) < FLAT ? "map-flat" : change > 0 ? "map-up" : "map-down";
  }
  function value(billions) {
    return billions >= 1000 ? "$" + (billions / 1000).toFixed(1) + " trillion" : "$" + billions + " billion";
  }
  // A sector's move: its companies' changes, weighted by size.
  function sectorChange(items) {
    var sum = 0, weight = 0;
    items.forEach(function (i) {
      if (i.c.change != null) { sum += i.c.change * i.c.size; weight += i.c.size; }
    });
    return weight ? sum / weight : null;
  }

  function legend() {
    var holder = $("mapLegend");
    holder.innerHTML = "";
    var r = range();
    holder.appendChild(el("span", null, "−" + r + "%"));
    var swatches = el("span", "map-swatches");
    [-1, -0.66, -0.33, 0, 0.33, 0.66, 1].forEach(function (s) {
      var i = el("i");
      i.style.background = colour(s * r);
      swatches.appendChild(i);
    });
    holder.appendChild(swatches);
    holder.appendChild(el("span", null, "+" + r + "%"));
  }

  function matches(c, find) {
    return !find || c.symbol.indexOf(find) === 0 || c.name.toUpperCase().indexOf(find) >= 0;
  }

  function draw() {
    var old = box.querySelector("svg, .map-empty");
    if (old) old.remove();
    hideTip();
    legend();
    if (!reply) return;
    var body = reply.body;
    // The new reading's numbers on the bubbles already placed.
    var bySymbol = {};
    body.companies.forEach(function (c) { bySymbol[c.symbol] = c; });
    if (!layout || Math.abs(layout.aspect - wanted()) / layout.aspect > 0.15 ||
        layout.count !== body.companies.length) {
      layout = place(body.companies, wanted());
      layout.count = body.companies.length;
    }
    var find = $("mapFind").value.trim().toUpperCase();
    var svg = svgEl("svg", { viewBox: "0 0 " + layout.w.toFixed(1) + " " + layout.h.toFixed(1), role: "img",
      "aria-label": "Each company as a bubble inside its sector, coloured by the day's change" });
    var hits = 0;
    layout.sectors.forEach(function (s) {
      var cy = s.y + HEAD / 2;     // the bubbles sit below the sector's name
      svg.appendChild(svgEl("circle", { cx: s.x.toFixed(1), cy: cy.toFixed(1), r: (s.ring + 2).toFixed(1),
        "class": "map-sector-ring" }));
      s.items.forEach(function (i) {
        i.c = bySymbol[i.c.symbol] || i.c;
        var hit = matches(i.c, find);
        hits += hit ? 1 : 0;
        var x = s.x + i.x, y = cy + i.y;
        var dot = svgEl("circle", { cx: x.toFixed(1), cy: y.toFixed(1), r: i.r.toFixed(1),
          "class": "map-bubble" + (find ? (hit ? " map-hit" : " map-dim") : "") });
        dot.style.fill = colour(i.c.change);
        dot._company = i.c;
        svg.appendChild(dot);
        var size = Math.min(22, i.r * 0.52);
        if (size < 6.5) return;
        var label = svgEl("text", { x: x.toFixed(1), y: (y + (size >= 9 ? -size * 0.08 : size * 0.35)).toFixed(1),
          "class": "map-label" + (find && !hit ? " map-dim" : "") });
        label.style.fontSize = size.toFixed(1) + "px";
        label.style.strokeWidth = (size / 5).toFixed(1) + "px";
        label.textContent = i.c.symbol;
        if (size >= 9) {       // room for the change under the ticker
          var line = svgEl("tspan", { x: x.toFixed(1), dy: (size * 0.95).toFixed(1), "class": "map-pct" });
          line.style.fontSize = (size * 0.72).toFixed(1) + "px";
          line.textContent = pct(i.c.change);
          label.appendChild(line);
        }
        svg.appendChild(label);
      });
    });
    // The names last, over any bubble's edge.
    layout.sectors.forEach(function (s) {
      var name = svgEl("text", { x: s.x.toFixed(1), y: (s.y + HEAD / 2 - s.ring - 7).toFixed(1),
        "class": "map-sector-name" });
      name.textContent = s.name + " ";
      var change = sectorChange(s.items);
      var move = svgEl("tspan", { "class": direction(change) });
      move.textContent = change == null ? "" : pct(change);
      name.appendChild(move);
      svg.appendChild(name);
    });
    box.appendChild(svg);

    var up = 0, down = 0;
    body.companies.forEach(function (c) {
      if (c.change > FLAT) up++; else if (c.change < -FLAT) down++;
    });
    $("mapWhen").textContent = "from " + OpenDashboard.sourceName(body.source) + " · " + etClock(body.at) + " ET" +
      (body.delayed ? " · about 15 minutes delayed" : "") + " · " + up + " up, " + down + " down" +
      (body.unpriced ? ", " + body.unpriced + " without a price" : "");
    if (find && !hits) status("Nothing matches “" + $("mapFind").value.trim() + "”.");
    else if ($("mapStatus").textContent.indexOf("Nothing matches") === 0) status("");
  }

  // -- hovering and clicking -------------------------------------------------------

  function hideTip() { tip.hidden = true; }

  function showTip(c, ev) {
    tip.innerHTML = "";
    tip.appendChild(el("b", null, c.symbol));
    tip.appendChild(document.createTextNode(" " + c.name));
    tip.appendChild(el("br"));
    tip.appendChild(document.createTextNode(c.sector));
    tip.appendChild(el("br"));
    if (c.last != null) {
      tip.appendChild(document.createTextNode("$" + c.last.toFixed(2) + " "));
      tip.appendChild(el("span", direction(c.change), pct(c.change)));
    } else {
      tip.appendChild(document.createTextNode("No price from this source"));
    }
    tip.appendChild(el("br"));
    tip.appendChild(document.createTextNode("Worth about " + value(c.size)));
    tip.hidden = false;
    var area = box.getBoundingClientRect();
    var x = ev.clientX - area.left + 14, y = ev.clientY - area.top + 14;
    if (x + tip.offsetWidth > area.width) x = Math.max(0, ev.clientX - area.left - tip.offsetWidth - 10);
    if (ev.clientY + 14 + tip.offsetHeight > window.innerHeight) y = ev.clientY - area.top - tip.offsetHeight - 10;
    tip.style.left = x + "px";
    tip.style.top = y + "px";
  }

  box.addEventListener("mousemove", function (ev) {
    var c = ev.target && ev.target._company;
    if (c) showTip(c, ev); else hideTip();
  });
  box.addEventListener("mouseleave", hideTip);
  box.addEventListener("click", function (ev) {
    var c = ev.target && ev.target._company;
    if (c && OpenDashboard.selectSymbol) {
      OpenDashboard.selectSymbol(c.symbol);
      status(c.symbol + " is now the symbol on every tab.");
    }
  });

  // -- loading ---------------------------------------------------------------------

  function every() { return ((reply && reply.body.refresh_s) || 60) * 1000; }

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(function () { if (tabShown() && !document.hidden) load(); }, Math.max(5000, ms));
  }

  function load() {
    var mine = ++seq;
    if (!reply) status("Loading prices…");
    getJSON(API)
      .then(function (body) {
        if (mine !== seq) return;
        reply = { body: body, at: Date.now() };
        status("");
        draw();
        schedule(every());
      })
      .catch(function (err) {
        if (mine !== seq) return;
        status("Couldn't load: " + err.message, true);   // the last good map stays
        if (!reply && !box.querySelector(".map-empty")) {
          box.appendChild(el("div", "map-empty", "No prices yet. It will try again shortly."));
        }
        schedule(every());
      });
  }

  // Show what's kept at once; ask again only when it's old.
  function refresh() {
    draw();
    if (!reply || Date.now() - reply.at > every()) load();
    else schedule(every() - (Date.now() - reply.at));
  }

  var resizing = null;
  window.addEventListener("resize", function () {
    clearTimeout(resizing);
    resizing = setTimeout(function () {
      if (tabShown() && layout && Math.abs(layout.aspect - wanted()) / layout.aspect > 0.15) draw();
    }, 250);
  });
  $("mapRange").addEventListener("change", draw);
  $("mapFind").addEventListener("input", draw);
  document.addEventListener("od:selection", function (ev) {
    // The selection bar's Refresh asks again now; a new symbol changes nothing here.
    if (ev.detail && ev.detail.refresh && tabShown()) load();
  });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "map") refresh();
    else { clearTimeout(timer); hideTip(); }
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && tabShown()) refresh();
  });

  if (tabShown()) refresh();   // the page opened on this tab
})();
