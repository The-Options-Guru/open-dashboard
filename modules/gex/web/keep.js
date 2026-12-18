// The GEX tab's "keep readings" switch: the selected symbol's GEX is read
// every 5 minutes in the background (server/gex_watch.py, /api/m/gex/watch),
// so its session trend has no gaps while another symbol is on screen.
//
// A free copy keeps one symbol: switching another one on replaces it, and
// the note says which. Premium keeps up to ten; the Recorder tab lists them.

(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var row = $("gexKeepRow");
  if (!row) return;
  var box = $("gexKeep");
  var API = "/api/m/gex/watch";
  var POLL_MS = 30000;

  var status = null;      // the last /watch answer
  var selection = null;   // {symbol, root, expiration}
  var busy = false;
  var said = "";          // a message from the last change, shown until the next one

  function etTime(ms) {
    return new Date(ms).toLocaleTimeString("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
    }) + " ET";
  }

  function same(c) { return selection && c.symbol === selection.symbol && c.root === selection.root; }

  function render() {
    if (!status || !selection) { row.style.display = "none"; return; }
    row.style.display = "flex";
    var mine = status.combos.find(same);
    box.checked = !!mine;
    box.disabled = busy;
    $("gexKeepLabel").textContent = "Keep " + selection.symbol + " " + selection.root +
      "'s readings every 5 minutes, even while another symbol is on screen";
    var note = said;
    if (!note && mine) {
      if (!mine.active) note = "Not read: over this copy's limit of " + status.limit + ".";
      else if (mine.error) note = "Last try: " + mine.error;
      else if (mine.lastMs) note = "Last reading " + etTime(mine.lastMs) + (mine.expiration ? " (" + mine.expiration + ")" : "");
      else note = "Read while its market is open.";
    } else if (!note && status.combos.length && !status.premium) {
      var kept = status.combos[0];
      note = "This free copy keeps " + kept.symbol + " " + kept.root + "; switching this on replaces it.";
    }
    $("gexKeepNote").textContent = note;
    $("gexKeepNote").style.color = note && note.indexOf("Not ") === 0 ? "var(--critical)" : "";
  }

  function load() {
    return fetch(API, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) { if (res && !busy) { status = res; render(); } })
      .catch(function () {});
  }

  function save(combos, message) {
    busy = true;
    render();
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
      said = message;
    }).catch(function (err) {
      said = "Not saved: " + err.message;
    }).finally(function () {
      busy = false;
      render();
      document.dispatchEvent(new CustomEvent("gex:watch-changed"));
    });
  }

  box.addEventListener("change", function () {
    if (!status || !selection) return;
    var list = status.combos.map(function (c) { return { symbol: c.symbol, root: c.root }; });
    var me = { symbol: selection.symbol, root: selection.root };
    if (!box.checked) {
      save(list.filter(function (c) { return !same(c); }), "");
      return;
    }
    var message = "Saved: read every 5 minutes while its market is open.";
    if (list.length >= status.limit && status.limit === 1) {
      message = "Saved. It replaces " + list[0].symbol + " " + list[0].root + ": a free copy keeps one symbol.";
      list = [];
    }
    list.push(me);
    save(list, message);
  });

  function follow(s) {
    selection = s;
    said = "";
    render();
  }

  document.addEventListener("od:selection", function (ev) { follow(ev.detail); });
  // The Recorder tab's list changes it too.
  document.addEventListener("gex:watch-changed", function () { if (!busy) load(); });
  if (window.OpenDashboard && window.OpenDashboard.selection) follow(window.OpenDashboard.selection());
  setInterval(function () { if (row.offsetParent) load(); }, POLL_MS);
  load();
})();
