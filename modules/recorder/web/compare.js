// The Recorder tab's testing section: record from every source, and compare
// what each one sent (server/source_test.py, routes in ../api.py).
//
// The switches save at once. The compare view reads one captured round at a
// time: every source's chain side by side by strike, one figure at a time,
// with cells that disagree with the others highlighted. "Latest" follows new
// rounds as they're captured.
//
// Only a copy run from source has it: in the installed app /testing answers
// 404, and the section stays hidden and isn't asked again.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  if (!$("cmpTable")) return;
  var API = "/api/m/recorder/";
  var POLL_MS = 10000;

  var METRICS = [
    ["mid", "Mid"], ["bid", "Bid"], ["ask", "Ask"], ["last", "Last"],
    ["volume", "Volume"], ["oi", "Open interest"], ["iv", "IV"], ["gamma", "Gamma"],
    ["tapeMinute", "Tape: last minute"], ["tapeDay", "Tape: day so far"],
  ];
  var STATES = {
    recording: "Recording", waiting: "Waiting", done: "Done for today", restarting: "Restarting",
    blocked: "Not recording", off: "Off", capturing: "Capturing",
  };

  var status = null;       // the last /testing answer
  var combos = [];         // [{symbol, root}] recorded
  var data = null;         // the round on screen
  var busy = false;
  var unavailable = false; // the installed app: no testing here

  function get(path) {
    return fetch(API + path, { cache: "no-store" }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) {
          var e = new Error(j.error || "HTTP " + r.status);
          e.status = r.status;
          throw e;
        }
        return j;
      });
    });
  }

  function etTime(ms, seconds) {
    return new Date(ms).toLocaleTimeString("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit",
      second: seconds ? "2-digit" : undefined, hour12: false,
    });
  }

  function visible() { return !!$("cmpTable").offsetParent; }

  // -- the switches ----------------------------------------------------------

  function renderStatus(s) {
    status = s;
    $("cmpTapeAll").checked = !!s.tapeAll;
    $("cmpCapture").checked = !!s.capture;
    var sel = $("cmpInterval");
    if (!sel.options.length) {
      s.intervals.forEach(function (n) {
        var o = el("option", null, n < 60 ? n + " seconds" : n === 60 ? "minute" : n / 60 + " minutes");
        o.value = n;
        sel.appendChild(o);
      });
    }
    sel.value = s.intervalS;

    $("cmpTapeHint").textContent = s.tapeSources.length
      ? "Adds: " + s.tapeSources.join(", ") + "."
      : "No other connection has time & sales: Tradier and tastytrade do.";
    var tape = $("cmpTapeJobs");
    tape.textContent = "";
    (s.recorders || []).forEach(function (r) {
      var line = el("div", "cmp-job");
      line.appendChild(el("strong", null, OpenDashboard.sourceName(r.source)));
      line.appendChild(el("span", "cmp-state " + r.state, STATES[r.state] || r.state));
      if (r.detail) line.appendChild(el("span", "cmp-detail", r.detail));
      tape.appendChild(line);
    });

    var cap = s.captureJob || {};
    $("cmpCaptureHint").textContent = s.chainSources.length
      ? "From: " + s.chainSources.join(", ") + "." : "No connection has option chains.";
    var jobs = $("cmpCaptureJobs");
    jobs.textContent = "";
    if (s.capture && (cap.state !== "off" || cap.lastMs)) {
      var head = el("div", "cmp-job");
      head.appendChild(el("span", "cmp-state " + cap.state, STATES[cap.state] || cap.state));
      head.appendChild(el("span", "cmp-detail", cap.detail ||
        (cap.lastMs ? "last round " + etTime(cap.lastMs, true) + " ET" : "")));
      jobs.appendChild(head);
      Object.keys(cap.sources || {}).sort().forEach(function (id) {
        var c = cap.sources[id];
        var line = el("div", "cmp-job");
        line.appendChild(el("strong", null, id));
        line.appendChild(el("span", "cmp-detail", c.ok + " ok, " + c.failed + " failed" +
          (c.skipped ? ", " + c.skipped + " skipped" : "") +
          (c.tookMs != null ? " · last took " + (c.tookMs / 1000).toFixed(1) + " s" : "")));
        if (c.lastError) line.appendChild(el("span", "cmp-error", c.lastError));
        jobs.appendChild(line);
      });
    }
  }

  function save(changes) {
    $("cmpMessage").textContent = "Saving…";
    $("cmpMessage").classList.remove("error");
    fetch(API + "testing", {
      method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(changes),
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
      .then(function (s) { renderStatus(s); $("cmpMessage").textContent = "Saved."; })
      .catch(function (e) {
        $("cmpMessage").textContent = "Not saved: " + e.message;
        $("cmpMessage").classList.add("error");
        if (status) renderStatus(status);
      });
  }

  $("cmpTapeAll").addEventListener("change", function () { save({ tapeAll: this.checked }); });
  $("cmpCapture").addEventListener("change", function () { save({ capture: this.checked }); });
  $("cmpInterval").addEventListener("change", function () { save({ intervalS: Number(this.value) }); });

  // -- choosing a round ----------------------------------------------------------

  METRICS.forEach(function (m) {
    var o = el("option", null, m[1]);
    o.value = m[0];
    $("cmpMetric").appendChild(o);
  });
  try { $("cmpMetric").value = localStorage.getItem("od.cmp.metric") || "mid"; } catch (e) { /* none */ }
  if (!$("cmpMetric").value) $("cmpMetric").value = "mid";

  function combo() {
    var v = $("cmpSymbol").value.split(":");
    return { symbol: v[0], root: v[1] || v[0] };
  }

  function loadCombos() {
    return get("status").then(function (res) {
      var list = (res.combos || []).map(function (c) { return c.symbol + ":" + c.root; });
      var sel = $("cmpSymbol");
      var keep = sel.value;
      if (list.join() === combos.join()) return;
      combos = list;
      sel.textContent = "";
      list.forEach(function (k) {
        var p = k.split(":");
        var o = el("option", null, p[0] === p[1] ? p[0] : p[0] + " " + p[1]);
        o.value = k;
        sel.appendChild(o);
      });
      if (list.indexOf(keep) >= 0) sel.value = keep;
    });
  }

  function loadRounds(keepTime) {
    var c = combo();
    if (!c.symbol) return Promise.resolve();
    var day = $("cmpDate").value;
    return get("compare/rounds?symbol=" + encodeURIComponent(c.symbol) + "&root=" +
               encodeURIComponent(c.root) + (day ? "&date=" + day : ""))
      .then(function (res) {
        var dsel = $("cmpDate");
        dsel.textContent = "";
        res.days.forEach(function (d) { var o = el("option", null, d); o.value = d; dsel.appendChild(o); });
        dsel.value = res.date;
        var tsel = $("cmpTime");
        var was = tsel.value;
        tsel.textContent = "";
        res.rounds.forEach(function (r) {
          var o = el("option", null, etTime(r.tsMs, true) + " (" + r.sources.length + ")");
          o.value = r.tsMs;
          tsel.appendChild(o);
        });
        if (!res.rounds.length) {
          data = null;
          drawEmpty(res.days.length ? "Nothing captured that day." :
            "Nothing captured yet for this symbol. Turn on the capture above; it runs during the cash session.");
          return;
        }
        var latest = String(res.rounds[res.rounds.length - 1].tsMs);
        tsel.value = $("cmpFollow").checked || !keepTime || !was ? latest : was;
        if (!tsel.value) tsel.value = latest;
        if (!data || String(data.tsMs) !== tsel.value || !keepTime) return loadRound();
      })
      .catch(function (e) { drawEmpty("Couldn't load: " + e.message); });
  }

  function loadRound() {
    var c = combo();
    var ts = $("cmpTime").value;
    if (!ts) return Promise.resolve();
    return get("compare?symbol=" + encodeURIComponent(c.symbol) + "&root=" + encodeURIComponent(c.root) +
               "&ts=" + ts)
      .then(function (res) { data = res; draw(); })
      .catch(function (e) { drawEmpty("Couldn't load: " + e.message); });
  }

  $("cmpSymbol").addEventListener("change", function () { $("cmpDate").value = ""; loadRounds(false); });
  $("cmpDate").addEventListener("change", function () { loadRounds(false); });
  $("cmpTime").addEventListener("change", function () { $("cmpFollow").checked = false; loadRound(); });
  $("cmpFollow").addEventListener("change", function () { if (this.checked) loadRounds(false); });
  $("cmpMetric").addEventListener("change", function () {
    try { localStorage.setItem("od.cmp.metric", this.value); } catch (e) { /* none */ }
    draw();
  });

  // -- drawing -----------------------------------------------------------------

  function drawEmpty(text) {
    $("cmpSources").textContent = "";
    $("cmpTable").textContent = "";
    $("cmpSummary").textContent = text;
    $("cmpWhen").textContent = "";
  }

  function value(cell, metric) {
    if (!cell) return null;
    if (metric === "mid") {
      return cell.bid > 0 && cell.ask > 0 ? (cell.bid + cell.ask) / 2 : null;
    }
    return cell[metric] == null ? null : cell[metric];
  }

  function median(xs) {
    var s = xs.slice().sort(function (a, b) { return a - b; });
    var n = s.length;
    return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
  }

  function differs(metric, v, m) {
    var d = Math.abs(v - m);
    if (metric === "oi") return d > 0;
    if (metric === "iv") return d > 0.01;
    if (metric === "gamma") return d > Math.max(1e-5, Math.abs(m) * 0.1);
    if (metric === "volume") return d > Math.max(10, m * 0.02);
    if (metric === "tapeMinute" || metric === "tapeDay") return d > Math.max(2, m * 0.05);
    return d > Math.max(0.10, Math.abs(m) * 0.01);
  }

  function fmt(metric, v) {
    if (v == null) return "—";
    if (metric === "iv") return (v * 100).toFixed(1) + "%";
    if (metric === "gamma") return v.toPrecision(3);
    if (metric === "volume" || metric === "oi" || metric === "tapeMinute" || metric === "tapeDay") {
      return Math.round(v).toLocaleString("en-US");
    }
    return v.toFixed(2);
  }

  function draw() {
    if (!data) return;
    var metric = $("cmpMetric").value;
    var tape = metric === "tapeMinute" || metric === "tapeDay";
    $("cmpWhen").textContent = data.symbol + " " + data.root + " · " + (data.expiration || "") +
      " · round at " + etTime(data.tsMs, true) + " ET" +
      (tape ? Object.keys(data.tapeMinutes || {}).sort().map(function (s) {
        var age = Math.round((data.tsMs - data.tapeMinutes[s]) / 60000) - 1;
        return " · " + s + " tape to " + etTime(data.tapeMinutes[s] + 60000) +
          (age > 2 ? " (" + age + " min behind)" : "");
      }).join("") : "");

    // Each source's quote and how its round went.
    var src = $("cmpSources");
    src.textContent = "";
    var t = el("table", "cmp-table cmp-quotes");
    var hr = el("tr");
    ["Source", "Price", "Prev close", "Contracts", "Took", ""].forEach(function (h) { hr.appendChild(el("th", null, h)); });
    t.appendChild(hr);
    data.sources.forEach(function (s) {
      var tr = el("tr");
      tr.appendChild(el("td", null, OpenDashboard.sourceName(s.source)));
      tr.appendChild(el("td", null, s.last != null ? s.last.toFixed(2) : "—"));
      tr.appendChild(el("td", null, s.prevclose != null ? s.prevclose.toFixed(2) : "—"));
      tr.appendChild(el("td", null, String(s.contracts)));
      tr.appendChild(el("td", null, (s.tookMs / 1000).toFixed(1) + " s"));
      tr.appendChild(el("td", "cmp-error", (s.expiration !== data.expiration ? "expiration " + s.expiration + ". " : "") +
                                           (s.error || "")));
      t.appendChild(tr);
    });
    src.appendChild(t);

    var cols = tape ? data.tapeSources : data.sources.map(function (s) { return s.source; });
    var table = $("cmpTable");
    table.textContent = "";
    if (!cols.length) {
      $("cmpSummary").textContent = tape
        ? "No tape for this expiration yet: the recorders store it as they go (Tradier, tastytrade)."
        : "No source answered this round.";
      return;
    }
    var h1 = el("tr");
    h1.appendChild(el("th", null, ""));
    var hc = el("th", "cmp-group", "Calls"); hc.colSpan = cols.length; h1.appendChild(hc);
    var hp = el("th", "cmp-group", "Puts"); hp.colSpan = cols.length; h1.appendChild(hp);
    table.appendChild(h1);
    var h2 = el("tr");
    h2.appendChild(el("th", null, "Strike"));
    ["C", "P"].forEach(function () { cols.forEach(function (c) { h2.appendChild(el("th", null, c)); }); });
    table.appendChild(h2);

    var off = {}, missing = {};
    cols.forEach(function (c) { off[c] = 0; missing[c] = 0; });
    var spot = data.spot;
    var nearest = null;
    if (spot != null) {
      data.strikes.forEach(function (r) {
        if (nearest == null || Math.abs(r.strike - spot) < Math.abs(nearest - spot)) nearest = r.strike;
      });
    }
    data.strikes.forEach(function (r) {
      var tr = el("tr", r.strike === nearest ? "cmp-atm" : null);
      tr.appendChild(el("td", "cmp-strike", String(r.strike)));
      ["C", "P"].forEach(function (side) {
        var cells = r[side] || {};
        var vals = cols.map(function (c) {
          if (tape) {
            var tp = (cells._tape || {})[c];
            return tp ? (metric === "tapeMinute" ? tp.minute : tp.day) : null;
          }
          return value(cells[c], metric);
        });
        var have = vals.filter(function (v) { return v != null; });
        var m = have.length > 1 ? median(have) : null;
        vals.forEach(function (v, i) {
          var td = el("td", null, fmt(metric, v));
          if (v == null) { td.className = "cmp-missing"; missing[cols[i]]++; }
          else if (m != null && differs(metric, v, m)) { td.className = "cmp-diff"; off[cols[i]]++; }
          if (metric === "iv" && v != null && !tape && cells[cols[i]] && cells[cols[i]].ivSolved) {
            td.textContent = "~" + td.textContent;
          }
          tr.appendChild(td);
        });
      });
      table.appendChild(tr);
    });
    $("cmpSummary").textContent = "Off from the others: " + cols.map(function (c) {
      return c + " " + off[c] + (missing[c] ? " (" + missing[c] + " missing)" : "");
    }).join(" · ");
  }

  // -- keeping up ------------------------------------------------------------------

  function poll() {
    if (unavailable || busy || (status && !visible())) return;
    busy = true;
    get("testing")
      .then(function (s) { $("cmpSection").hidden = false; return s; })
      .then(renderStatus)
      .then(loadCombos)
      .then(function () { return loadRounds(true); })
      .catch(function (e) {
        if (e.status === 404 && !status) { unavailable = true; return; }
        $("cmpMessage").textContent = "Can't reach the dashboard: " + e.message;
      })
      .then(function () { busy = false; });
  }

  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "recorder") poll();
  });
  document.addEventListener("recorder:symbols-changed", function () { combos = []; poll(); });
  setInterval(poll, POLL_MS);
  poll();
})();
