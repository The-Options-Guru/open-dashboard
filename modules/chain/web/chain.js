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

  function fixed(n) { return function (v) { return v == null ? "" : v.toFixed(n); }; }
  // Gamma runs small on a wide-strike index: enough places to tell strikes apart.
  function gammaText(v) { return v == null ? "" : v.toFixed(Math.abs(v) >= 0.01 ? 3 : 4); }

  // [field, heading, format, class for the value]. Delta always; the rest of
  // the greeks behind the "Gamma, theta, vega" switch (GREEKS_KEY).
  var BASE = [["bid", "Bid", price], ["ask", "Ask", price], ["last", "Last", price],
              ["volume", "Volume", count], ["oi", "OI", count], ["oiChange", "OI chg", signed, updown],
              ["iv", "IV", pct], ["delta", "Delta", fixed(2)]];
  var MORE = [["gamma", "Gamma", gammaText], ["theta", "Theta", fixed(2)], ["vega", "Vega", fixed(2)]];
  var GREEKS_KEY = "od:chain-greeks";
  var greeksBox = $("chainGreeks");
  try { greeksBox.checked = localStorage.getItem(GREEKS_KEY) === "1"; } catch (e) { /* off */ }

  function columns() { return greeksBox.checked ? BASE.concat(MORE) : BASE; }

  function head() {
    var cols = columns();
    var thead = $("chainHead");
    thead.innerHTML = "";
    var sides = el("tr", "chain-sides");
    [["Calls", cols.length], ["", 1], ["Puts", cols.length]].forEach(function (h) {
      var th = el("th", null, h[0]);
      th.colSpan = h[1];
      sides.appendChild(th);
    });
    var names = el("tr");
    cols.forEach(function (c) { names.appendChild(el("th", null, c[1])); });
    names.appendChild(el("th", "chain-strike", "Strike"));
    cols.forEach(function (c) { names.appendChild(el("th", null, c[1])); });
    thead.appendChild(sides);
    thead.appendChild(names);
  }

  // shade: "chain-itm" in the money, "chain-out" at or beyond the 16-delta
  // strike (one standard deviation and out), or null.
  function cells(tr, side, shade) {
    columns().forEach(function (col) {
      var v = side ? side[col[0]] : null;
      var cls = [shade, side && col[3] ? col[3](v) : null].filter(Boolean).join(" ");
      tr.appendChild(el("td", cls || null, side ? col[2](v) : ""));
    });
  }

  // The expected move to this expiration: the 16-delta strikes (each side at
  // its own IV, so skew shows), the ATM IV's one standard deviation, and
  // the ATM straddle (core/moves.py, as on the Exposure tab).
  function moveLine(body) {
    var box = $("chainMove");
    var sd = body.sd16 || {}, sd2 = body.sd2 || {}, m = body.move;
    var parts = [];
    if (sd.put != null && sd.call != null) parts.push("1 SD (16\u0394): " + strike(sd.put) + " \u2013 " + strike(sd.call));
    if (sd2.put != null && sd2.call != null) parts.push("2 SD (2.5\u0394): " + strike(sd2.put) + " \u2013 " + strike(sd2.call));
    if (m && m.ivMove != null) {
      parts.push("ATM IV " + pct(m.iv) + ": \u00b1" + m.ivMove.toFixed(2) + " (" +
                 (m.spot - m.ivMove).toFixed(2) + " \u2013 " + (m.spot + m.ivMove).toFixed(2) + ")");
    }
    if (m && m.straddle != null) parts.push(strike(m.strike) + " straddle \u00b1" + m.straddle.toFixed(2));
    box.hidden = !parts.length;
    box.textContent = parts.length ? "Expected move to expiration \u00b7 " + parts.join(" \u00b7 ") : "";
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
    head();
    rowsEl.innerHTML = "";
    if (!last) return;
    var spot = last.spot;
    var rows = around(last.strikes, spot, Number($("chainStrikes").value));
    if (!rows.length) {
      var tr = el("tr");
      var td = el("td", "chain-empty", "Nothing listed for " + last.root + " on " + last.expiration + ".");
      td.colSpan = 2 * columns().length + 1;
      tr.appendChild(td);
      rowsEl.appendChild(tr);
      return;
    }
    var marked = spot == null;
    var sd = last.sd16 || {}, sd2 = last.sd2 || {};
    rows.forEach(function (r) {
      var tr = el("tr");
      // A line between the strikes either side of spot.
      if (!marked && r.strike >= spot) { tr.className = "chain-spot"; marked = true; }
      cells(tr, r.call, spot != null && r.strike < spot ? "chain-itm"
                        : sd.call != null && r.strike >= sd.call ? "chain-out" : null);
      // The strike outlined at 16 delta (solid) and 2.5 delta (dashed), either side.
      var mark = r.strike === sd.call || r.strike === sd.put ? " chain-sd"
               : r.strike === sd2.call || r.strike === sd2.put ? " chain-sd2" : "";
      tr.appendChild(el("td", "chain-strike" + mark, strike(r.strike)));
      cells(tr, r.put, spot != null && r.strike > spot ? "chain-itm"
                       : sd.put != null && r.strike <= sd.put ? "chain-out" : null);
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
        moveLine(body);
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
    $("chainMove").hidden = true;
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
  greeksBox.addEventListener("change", function () {
    try { localStorage.setItem(GREEKS_KEY, greeksBox.checked ? "1" : "0"); } catch (e) { /* this visit only */ }
    render();
  });
  // A load still out: skip the tick rather than stack another behind it
  // (a rate-limited fetch can outlast the interval; see gex/web/dashboard.js).
  var loading = false;
  setInterval(function () { if (onScreen() && !loading) load(); }, POLL_MS);

  onSelection(window.OpenDashboard && window.OpenDashboard.selection());
})();
