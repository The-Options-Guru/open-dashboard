// The Recorder tab's "GEX readings": the symbols whose GEX is read every
// 5 minutes in the background (server/gex_watch.py, via the GEX module's
// /api/m/gex/watch). The GEX tab's switch edits the same list; each side
// tells the other (gex:watch-changed). Changes save at once.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var rows = $("gwRows");
  if (!rows) return;
  var API = "/api/m/gex/watch";
  var POLL_MS = 30000;

  var status = null;
  var busy = false;

  function etTime(ms) {
    return new Date(ms).toLocaleTimeString("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
    }) + " ET";
  }

  function message(text, isError) {
    $("gwMessage").textContent = text || "";
    $("gwMessage").classList.toggle("error", !!isError);
  }

  function list() {
    return status.combos.map(function (c) { return { symbol: c.symbol, root: c.root }; });
  }

  function render() {
    if (!status) return;
    $("gwHint").textContent = status.combos.length +
      (status.limit === null ? "" : " of " + status.limit) + " · every 5 minutes";
    rows.innerHTML = "";
    if (!status.combos.length) {
      var none = el("tr");
      var td = el("td", "rec-empty", "None. Add a symbol below, or use the switch on the Exposure tab.");
      td.colSpan = 4;
      none.appendChild(td);
      rows.appendChild(none);
    }
    status.combos.forEach(function (c, i) {
      var tr = el("tr");
      tr.appendChild(el("td", null, c.symbol));
      tr.appendChild(el("td", null, c.root));
      tr.appendChild(el("td", c.error || !c.active ? "gw-error" : null,
        !c.active ? "not read: over the limit"
          : c.error ? c.error
          : c.lastMs ? etTime(c.lastMs) + (c.expiration ? " · " + c.expiration : "")
          : "when its market opens"));
      var rm = el("td");
      var btn = el("button", "rec-button rec-remove", "×");
      btn.type = "button";
      btn.title = "Stop reading " + c.symbol + " " + c.root;
      btn.setAttribute("aria-label", btn.title);
      btn.disabled = busy;
      btn.addEventListener("click", function () {
        var next = list();
        next.splice(i, 1);
        save(next, "Removed " + c.symbol + " " + c.root + ".");
      });
      rm.appendChild(btn);
      tr.appendChild(rm);
      rows.appendChild(tr);
    });
  }

  function load() {
    fetch(API, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) { if (res && !busy) { status = res; render(); } })
      .catch(function () {});
  }

  function save(combos, done) {
    busy = true;
    render();
    message("Saving…");
    fetch(API, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ combos: combos }),
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    }).then(function (res) {
      status = res;
      message(done);
      document.dispatchEvent(new CustomEvent("gex:watch-changed"));
    }).catch(function (err) {
      message("Not saved: " + err.message, true);
    }).finally(function () {
      busy = false;
      render();
    });
  }

  // Adding: roots from the option chains, preferring a "W" root, as above.
  var addSymbol = $("gwAddSymbol");
  var addRoot = $("gwAddRoot");
  var seq = 0;
  function loadRoots() {
    var symbol = addSymbol.value.trim().toUpperCase().replace(/[^A-Z0-9./]/g, "");
    addSymbol.value = symbol;
    addRoot.innerHTML = "";
    addRoot.disabled = true;
    $("gwAdd").disabled = true;
    if (!symbol) return;
    var mine = ++seq;
    fetch("/api/roots?symbol=" + encodeURIComponent(symbol))
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (mine !== seq) return;
        var roots = res.roots && res.roots.length ? res.roots : [symbol.replace(/^\//, "")];
        roots.forEach(function (r) {
          var o = el("option", null, r);
          o.value = r;
          addRoot.appendChild(o);
        });
        addRoot.value = roots.find(function (r) { return /W$/.test(r); }) || roots[0];
        addRoot.disabled = false;
        $("gwAdd").disabled = false;
      });
  }
  addSymbol.addEventListener("change", loadRoots);
  addSymbol.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { ev.preventDefault(); loadRoots(); }
  });
  $("gwAdd").addEventListener("click", function () {
    if (!status) return;
    var c = { symbol: addSymbol.value, root: addRoot.value };
    if (status.combos.some(function (d) { return d.symbol === c.symbol && d.root === c.root; })) {
      message(c.symbol + " " + c.root + " is already on the list.", true);
      return;
    }
    addSymbol.value = "";
    addRoot.innerHTML = "";
    addRoot.disabled = true;
    $("gwAdd").disabled = true;
    save(list().concat([c]), "Added " + c.symbol + " " + c.root + ".");
  });

  document.addEventListener("gex:watch-changed", function () { if (!busy) load(); });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "recorder") load();
  });
  setInterval(function () { if (rows.offsetParent) load(); }, POLL_MS);
  load();
})();
