// The Chain tab: the option chain for the shell's selection, from
// /api/m/chain/chain. The example module (docs/writing-a-module.md).
//
// What every module's script does, in the smallest form:
//
//  - Find its own elements, and stop quietly if they aren't there.
//  - Follow the shell's selection: OpenDashboard.selection() once at start
//    (it may already have been announced), then the `od:selection` event.
//  - Only poll while on screen: the shell's `od:tab-shown` event says when
//    a tab comes up, the panel's `hidden` whether it still is, and the
//    browser's visibilitychange when the window itself comes back.
//  - Ignore a reply that arrives after a newer request was made.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var rowsEl = $("chainRows");
  if (!rowsEl) return;
  var panel = rowsEl.closest(".module-panel");
  var API = "/api/m/chain/";
  var POLL_MS = 30000;

  var selection = null;   // {symbol, root, expiration}
  var last = null;        // the last chain received
  var seq = 0;

  function tabShown() { return !panel || !panel.hidden; }
  function onScreen() { return tabShown() && document.visibilityState === "visible"; }

  function price(v) { return v == null ? "" : v.toFixed(2); }
  function count(v) { return v == null ? "" : v.toLocaleString("en-US"); }
  function pct(v) { return v == null ? "" : (v * 100).toFixed(1) + "%"; }
  function strike(v) { return v % 1 ? v.toFixed(2) : String(v); }
  function signed(v) { return v == null ? "" : (v > 0 ? "+" : "") + count(v); }
  // Up or down: the shared bull/bear pair, which tells apart under colour blindness.
  function updown(v) { return v > 0 ? "chain-up" : v < 0 ? "chain-down" : null; }

  var COLUMNS = [["bid", price], ["ask", price], ["last", price], ["volume", count], ["oi", count],
                 ["oiChange", signed, updown], ["iv", pct]];

  function cells(tr, side, itm) {
    COLUMNS.forEach(function (col) {
      var v = side ? side[col[0]] : null;
      var cls = [itm ? "chain-itm" : null, side && col[2] ? col[2](v) : null].filter(Boolean).join(" ");
      tr.appendChild(el("td", cls || null, side ? col[1](v) : ""));
    });
  }

  function etDay(ms) {
    return new Date(ms).toLocaleString("en-US", { timeZone: "America/New_York", weekday: "short",
                                                  month: "numeric", day: "numeric" });
  }

  // What the OI change column is set against, or why it's empty.
  function oiNote(body) {
    var c = body.oiChange;
    if (!c) return "OI chg appears once the app has seen this expiration's open interest settle again " +
                   "(it updates once a day, in the morning).";
    return "OI chg: open interest seen " + etDay(c.toMs) + " less the figures seen " + etDay(c.fromMs) + ".";
  }

  // The `n` strikes nearest spot (all of them with no spot or n = 0).
  function around(rows, spot, n) {
    if (!n || spot == null || rows.length <= n) return rows;
    var i = 0;
    while (i < rows.length && rows[i].strike < spot) i++;
    var from = Math.max(0, Math.min(i - Math.floor(n / 2), rows.length - n));
    return rows.slice(from, from + n);
  }

  function render() {
    rowsEl.innerHTML = "";
    if (!last) return;
    var spot = last.spot;
    var rows = around(last.strikes, spot, Number($("chainStrikes").value));
    if (!rows.length) {
      var tr = el("tr");
      var td = el("td", "chain-empty", "Nothing listed for " + last.root + " on " + last.expiration + ".");
      td.colSpan = 15;
      tr.appendChild(td);
      rowsEl.appendChild(tr);
      return;
    }
    var marked = spot == null;
    rows.forEach(function (r) {
      var tr = el("tr");
      // A line between the strikes either side of spot.
      if (!marked && r.strike >= spot) { tr.className = "chain-spot"; marked = true; }
      cells(tr, r.call, spot != null && r.strike < spot);
      tr.appendChild(el("td", "chain-strike", strike(r.strike)));
      cells(tr, r.put, spot != null && r.strike > spot);
      rowsEl.appendChild(tr);
    });
  }

  function load() {
    if (!selection) return;
    var s = selection;
    var mine = ++seq;
    $("chainStatus").textContent = "Loading…";
    var q = "symbol=" + encodeURIComponent(s.symbol) + "&root=" + encodeURIComponent(s.root) +
            "&expiration=" + encodeURIComponent(s.expiration);
    loading = true;
    fetch(API + "chain?" + q)
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok) throw new Error(body.error || body.detail || "HTTP " + r.status);
          return body;
        });
      })
      .then(function (body) {
        if (mine !== seq) return;
        last = body;
        $("chainTitle").textContent = body.root + " " + body.expiration;
        $("chainWhen").textContent = (body.spot != null ? "spot " + body.spot.toFixed(2) + " · " : "") +
          "from " + OpenDashboard.sourceName(body.source) + " · " + new Date().toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false }) + " ET";
        $("chainStatus").textContent = "";
        $("chainOiNote").textContent = oiNote(body);
        render();
      })
      .catch(function (err) {
        if (mine !== seq) return;
        // Keep the last table: a stale chain with a note beats an empty one.
        $("chainStatus").textContent = "Couldn't load: " + err.message;
      })
      .then(function () { loading = false; }, function () { loading = false; });
  }

  function onSelection(s) {
    if (!s) return;
    selection = s;
    last = null;
    render();
    if (tabShown()) load();
  }

  document.addEventListener("od:selection", function (ev) { onSelection(ev.detail); });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "chain") load();
  });
  // Back to this browser tab or window after a while: catch up at once.
  document.addEventListener("visibilitychange", function () { if (onScreen()) load(); });
  $("chainStrikes").addEventListener("change", render);
  // A load still out: skip the tick rather than stack another behind it
  // (a rate-limited fetch can outlast the interval; see gex/web/dashboard.js).
  var loading = false;
  setInterval(function () { if (onScreen() && !loading) load(); }, POLL_MS);

  onSelection(window.OpenDashboard && window.OpenDashboard.selection());
})();
