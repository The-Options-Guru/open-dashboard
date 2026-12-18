// The Insiders tab: one company's Form 4 transactions, from
// /api/m/insiders/trades. Built like the Chain tab (modules/chain/web/
// chain.js): it follows the shell's symbol, so the AI tab's insider filings
// are always the ones on screen here. Filings change only when someone
// files, so it loads on a change of symbol or period and when the tab comes
// up, without polling.
//
// Or the whole market (/api/m/insiders/market): every company's largest
// open-market buys and sells. The server reads those in the background
// while asked, so this asks every few seconds while it reads, and every
// minute after, for new filings, as long as the tab is on screen.
//
// A ticker clicked in the whole market's list opens its own filings, and
// Back (js/history.js) or the "Whole market" link returns to the list as it
// was: period, sort and how far each side was scrolled.
//
// Below both, the filings kept on this PC (/api/m/insiders/saved) and a
// button to clear them, which asks twice, in place, like the Recorder tab's
// stored tape.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var getJSON = OpenDashboard.util.getJSON;

  var $ = function (id) { return document.getElementById(id); };
  var rowsEl = $("insRows");
  if (!rowsEl) return;
  var panel = rowsEl.closest(".module-panel") || document;
  var API = "/api/m/insiders/";
  var STALE_MS = 5 * 60 * 1000;
  var READING_MS = 4000;
  var WATCHING_MS = 60 * 1000;

  var symbol = "";        // the shell's
  var last = null;        // the last reply
  var loadedAt = 0;
  var seq = 0;
  var market = null;      // the last whole-market reply
  var marketSeq = 0;
  var marketTimer = null;
  var savedState = null;  // the last /saved reply
  var clearing = "";      // "" | "confirm" | "busy"
  var savedNote = "";     // the outcome of the last clear

  // The SEC's transaction codes, as a reader would say them.
  var CODES = {
    P: "Buy", S: "Sale", A: "Grant or award", M: "Option exercise", X: "Option exercise",
    O: "Option exercise", C: "Conversion", F: "Withheld for tax", G: "Gift", D: "Back to the company",
    J: "Other", I: "Discretionary", W: "Inheritance", Z: "Trust", L: "Small purchase",
    K: "Swap", E: "Expired", H: "Expired", U: "Tender", V: "Voluntarily reported"
  };

  function tabShown() { return panel === document || !panel.hidden; }
  function wholeMarket() { return $("insScope").value === "market"; }

  function count(v) { return v == null ? "" : Math.round(v).toLocaleString("en-US"); }
  function price(v) { return v ? "$" + v.toFixed(2) : ""; }
  function money(v) {
    if (!v) return "$0";
    var a = Math.abs(v);
    if (a >= 1e9) return "$" + (v / 1e9).toFixed(2) + "B";
    if (a >= 1e6) return "$" + (v / 1e6).toFixed(2) + "M";
    if (a >= 1e3) return "$" + (v / 1e3).toFixed(0) + "K";
    return "$" + v.toFixed(0);
  }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }

  function notesOf(t) {
    var notes = [];
    if (t.planned) notes.push("10b5-1");
    if (t.amendment) notes.push("4/A");
    if (!t.direct) notes.push("indirect");
    if (t.misfiled || t.now) notes.push("price looks misfiled");
    return notes.join(" · ");
  }

  // A price the server found far off the stock's own (core/insiders.py
  // misfiled): shown as filed, marked, with the stock's price on hover.
  function misfiledTitle(t, now) {
    return "Filed at " + price(t.price) + " a share" + (now ? "; the stock is at " + price(now) + " now" : "") +
      ". That's most likely a mistake in the filing (a filer sometimes types the order's total as the " +
      "price), so it's left out of the totals. Open the filing to see what it says.";
  }
  function priceCell(t, now) {
    var td = el("td", null, price(t.price));
    if (t.misfiled || t.now) {
      td.className = "ins-misfiled";
      td.title = misfiledTitle(t, now || t.now);
    }
    return td;
  }

  function filingLink(url) {
    var td = el("td", "ins-left");
    if (/^https:\/\/www\.sec\.gov\//.test(url)) {
      var a = el("a", null, "Filing");
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      td.appendChild(a);
    }
    return td;
  }

  function emptyRow(body, cols, text) {
    var tr = el("tr");
    var td = el("td", "ins-empty", text);
    td.colSpan = cols;
    tr.appendChild(td);
    body.appendChild(tr);
  }

  // -- sorting -------------------------------------------------------------------

  // A table sorts by the heading last clicked: dates and numbers newest or
  // largest first, names A to Z, and a second click the other way. Blanks
  // stay at the bottom. Until a heading is clicked, the server's order:
  // newest filed first for one symbol, largest first for the whole market.
  // The whole market's two tables sort together.
  var sorts = {};   // {"symbol" | "market": {key, dir}}
  var paintSorts = {};   // {"symbol" | "market": draws the headers' arrows}
  var scope = "symbol";  // what's on screen; the select changes before its event
  var marketScroll = null;   // [buys, sells] scrollTop when the list was left

  function labelOf(t) {
    var label = CODES[t.code] || "Code " + t.code;
    if (t.derivative) label += " (" + (t.security || "derivative") + ")";
    return label;
  }

  var SYMBOL_KEYS = {
    filed: function (t) { return t.filed; },
    date: function (t) { return t.date; },
    insider: function (t) { return t.insider; },
    role: function (t) { return t.role; },
    kind: labelOf,
    shares: function (t) { return t.shares; },
    price: function (t) { return t.price; },
    value: function (t) { return t.price && !t.misfiled ? t.shares * t.price : null; },
    owned: function (t) { return t.owned_after; }
  };
  var MARKET_KEYS = {
    filed: function (t) { return t.filed; },
    symbol: function (t) { return (t.symbol || "").trim(); },
    insider: function (t) { return t.insider; },
    value: function (t) { return t.value; },
    shares: function (t) { return t.shares; },
    price: function (t) { return t.price; }
  };
  var TEXT_KEYS = { insider: 1, role: 1, kind: 1, symbol: 1 };

  function blank(v) { return v == null || v === "" || (typeof v === "number" && isNaN(v)); }

  function sorted(rows, name, keys) {
    var s = sorts[name];
    if (!s) return rows;
    var get = keys[s.key];
    return rows.slice().sort(function (a, b) {
      var va = get(a), vb = get(b);
      if (blank(va) || blank(vb)) return blank(va) - blank(vb);
      var c = typeof va === "string" ? va.localeCompare(vb, "en-US", { sensitivity: "base" }) : va - vb;
      return c * s.dir;
    });
  }

  function sortable(name, bodyIds, rerender) {
    var heads = [];
    bodyIds.forEach(function (id) {
      Array.prototype.push.apply(heads, $(id).closest("table").querySelectorAll("th[data-sort]"));
    });
    heads.forEach(function (th) {
      th.classList.add("ins-sortable");
      th.title = "Sort by " + th.textContent.toLowerCase();
      th.addEventListener("click", function () {
        var key = th.dataset.sort, cur = sorts[name];
        sorts[name] = { key: key, dir: cur && cur.key === key ? -cur.dir : TEXT_KEYS[key] ? 1 : -1 };
        paint();
        rerender();
      });
    });
    function paint() {
      var s = sorts[name];
      heads.forEach(function (h) {
        var on = !!s && h.dataset.sort === s.key;
        h.classList.toggle("ins-asc", on && s.dir > 0);
        h.classList.toggle("ins-desc", on && s.dir < 0);
      });
    }
    paintSorts[name] = paint;
  }

  // The two sides of the whole market's list, which scroll on their own.
  function marketWraps() { return panel.querySelectorAll(".ins-market .ins-wrap"); }
  function marketScrolls() {
    return Array.prototype.map.call(marketWraps(), function (w) { return w.scrollTop; });
  }
  function scrollMarket(tops) {
    if (!tops) return;
    requestAnimationFrame(function () {
      Array.prototype.forEach.call(marketWraps(), function (w, i) { w.scrollTop = tops[i] || 0; });
    });
  }

  // -- filings kept on this PC ----------------------------------------------------

  function size(bytes) {
    if (bytes >= 1e6) return (bytes / 1e6).toFixed(1) + " MB";
    return Math.max(bytes ? 1 : 0, Math.round(bytes / 1e3)) + " KB";
  }

  function savedButton(text, cls, onClick) {
    var b = el("button", cls || null, text);
    b.type = "button";
    b.disabled = clearing === "busy";
    b.addEventListener("click", onClick);
    return b;
  }

  function renderSaved() {
    var text = $("insSavedText"), actions = $("insSavedActions");
    actions.innerHTML = "";
    if (!savedState) { text.textContent = savedNote; return; }
    var m = savedState.market, c = savedState.company;
    var total = m.filings + c.filings;
    text.textContent = (savedNote ? savedNote + " " : "") + "Saved on this computer: " +
      count(total) + (total === 1 ? " filing" : " filings") +
      ", about " + size(m.bytes + c.bytes) + " (whole market " + count(m.filings) + ", kept " + m.days +
      " days; single companies " + count(c.filings) + ", kept " + c.days + " days).";
    if (!total) return;
    if (clearing === "confirm") {
      actions.appendChild(el("span", null, "Delete all " + count(total) + "? They're read from the SEC again when needed."));
      actions.appendChild(savedButton("Delete", "ins-danger", clearSaved));
      actions.appendChild(savedButton("Cancel", null, function () { clearing = ""; renderSaved(); }));
    } else if (clearing === "busy") {
      actions.appendChild(el("span", null, "Deleting…"));
    } else {
      actions.appendChild(savedButton("Clear saved filings…", null, function () {
        clearing = "confirm";
        savedNote = "";
        renderSaved();
      }));
    }
  }

  function loadSaved() {
    if (clearing) return;
    fetch(API + "saved")
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) { if (body && !clearing) { savedState = body; renderSaved(); } })
      .catch(function () {});
  }

  function clearSaved() {
    clearing = "busy";
    renderSaved();
    fetch(API + "saved/clear", { method: "POST" })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok) throw new Error(body.error || body.detail || "HTTP " + r.status);
          return body;
        });
      })
      .then(function (body) {
        savedState = body;
        savedNote = "Cleared " + plural(body.deleted, "filing") + ".";
      })
      .catch(function (err) { savedNote = "Not cleared: " + err.message + "."; })
      .then(function () { clearing = ""; renderSaved(); });
  }

  // -- one symbol --------------------------------------------------------------

  function shown(t) {
    if ($("insShow").value === "market" && !((t.code === "P" || t.code === "S") && !t.derivative)) return false;
    if ($("insNoPlans").checked && t.planned) return false;
    return true;
  }

  function totals() {
    var box = $("insTotals");
    box.innerHTML = "";
    if (!last || !last.company) return;
    [["buy", "Bought on the open market"], ["sell", "Sold on the open market"]].forEach(function (s) {
      var t = last.totals[s[0]];
      var tile = el("div", "ins-total " + s[0]);
      tile.appendChild(el("div", "label", s[1]));
      tile.appendChild(el("div", "value", money(t.value)));
      var detail = t.insiders ? plural(t.insiders, "insider") + " · " + count(t.shares) + " shares" : "none";
      if (t.value && t.planned) detail += " · " + Math.round(100 * t.planned / t.value) + "% under 10b5-1 plans";
      tile.appendChild(el("div", "detail", detail));
      if (t.misfiled) {
        tile.appendChild(el("div", "detail ins-misfiled",
          plural(t.misfiled, "trade") + " not valued: the price filed looks misfiled"));
      }
      box.appendChild(tile);
    });
  }

  function render() {
    rowsEl.innerHTML = "";
    totals();
    if (!last) return;
    if (!last.company) {
      emptyRow(rowsEl, 11, "No company files with the SEC under " + last.symbol + ". Indices, futures and " +
               "most funds have no insiders: try a stock's ticker.");
      return;
    }
    var rows = last.trades.filter(shown);
    if (!rows.length) {
      emptyRow(rowsEl, 11, last.trades.length
        ? "None of the " + plural(last.trades.length, "transaction") + " filed in this period match. " +
          "Show every transaction to see them all."
        : "No insider filings in this period.");
      return;
    }
    sorted(rows, "symbol", SYMBOL_KEYS).forEach(function (t) {
      var tr = el("tr");
      var kind = t.code === "P" ? "ins-buy" : t.code === "S" ? "ins-sell" : "ins-other";
      var label = labelOf(t);
      tr.appendChild(el("td", null, t.filed));
      tr.appendChild(el("td", "ins-left", t.date));
      var who = el("td", "ins-left ins-insider", t.insider);
      who.title = t.insider;
      tr.appendChild(who);
      var role = el("td", "ins-left ins-role", t.role);
      role.title = t.role;
      tr.appendChild(role);
      tr.appendChild(el("td", "ins-left " + kind, label));
      tr.appendChild(el("td", null, (t.acquired ? "+" : "−") + count(t.shares)));
      tr.appendChild(priceCell(t, last.price_now));
      tr.appendChild(el("td", null, t.price && !t.misfiled ? money(t.shares * t.price) : ""));
      tr.appendChild(el("td", null, count(t.owned_after)));
      tr.appendChild(el("td", "ins-left ins-notes", notesOf(t)));
      tr.appendChild(filingLink(t.url));
      rowsEl.appendChild(tr);
    });
  }

  function load() {
    if (!symbol || wholeMarket()) return;
    var mine = ++seq;
    $("insStatus").textContent = "Reading filings…";
    $("insStatus").classList.remove("error");
    getJSON(API + "trades?symbol=" + encodeURIComponent(symbol) + "&days=" + $("insDays").value)
      .then(function (body) {
        if (mine !== seq) return;
        last = body;
        loadedAt = Date.now();
        $("insTitle").textContent = body.company ? body.company + " (" + body.symbol + ")" : body.symbol;
        $("insWhen").textContent = "from " + body.source +
          (body.more ? " · the latest filings only, " + body.more + " older not read" : "") +
          (body.company && !body.prices_checked ? " · prices not checked (no quotes connection)" : "");
        $("insStatus").textContent = "";
        render();
        loadSaved();
      })
      .catch(function (err) {
        if (mine !== seq) return;
        $("insStatus").textContent = "Couldn't load: " + err.message;
        $("insStatus").classList.add("error");
      });
  }

  function onSelection(s) {
    if (!s || !s.symbol) return;
    // The selection bar's Refresh: read again whichever list is up.
    if (s.refresh && s.symbol === symbol) {
      if (tabShown()) { if (wholeMarket()) loadMarket(); else load(); }
      return;
    }
    if (s.symbol === symbol) return;
    symbol = s.symbol;
    last = null;
    render();
    if (tabShown()) load();
  }

  // -- the whole market ----------------------------------------------------------

  // A ticker the shell can take: Form 4s of companies with no listed stock
  // say NONE, N/A or nothing.
  function tradable(ticker) { return /^[A-Z][A-Z0-9.\-]{0,9}$/.test(ticker) && ticker !== "NONE"; }

  function marketRows(body, rows, side) {
    body.innerHTML = "";
    if (!rows.length) {
      emptyRow(body, 8, market.scanning ? "None read yet." : "None in this period.");
      return;
    }
    sorted(rows, "market", MARKET_KEYS).forEach(function (t) {
      var tr = el("tr");
      tr.appendChild(el("td", null, t.filed));
      var sym = el("td", "ins-left ins-symbol");
      var ticker = (t.symbol || "").trim();
      if (tradable(ticker)) {
        var a = el("a", null, ticker);
        a.href = "#";
        a.title = "See " + ticker + "'s own filings";
        a.addEventListener("click", function (ev) {
          ev.preventDefault();
          var od = window.OpenDashboard || {};
          var sel = od.selection && od.selection();
          var same = !!sel && sel.symbol === ticker;
          // A new symbol is a step of the selection bar's, marked before
          // this list goes; the same one is this tab's own.
          if (same && od.history) od.history.mark();
          if (od.selectSymbol) od.selectSymbol(ticker);
          $("insScope").value = "symbol";
          scopeChanged();
          if (same && od.history) od.history.push();
        });
        sym.appendChild(a);
      } else {
        sym.appendChild(el("span", "ins-role", ticker || "—"));
      }
      var company = el("div", "ins-sub", t.company);
      company.title = t.company;
      sym.appendChild(company);
      tr.appendChild(sym);
      var who = el("td", "ins-left ins-insider", t.insider);
      who.title = t.insider + (t.role ? " (" + t.role + ")" : "");
      who.appendChild(el("div", "ins-sub", t.role));
      tr.appendChild(who);
      tr.appendChild(el("td", "ins-" + side, t.value ? money(t.value) : ""));
      tr.appendChild(el("td", null, (side === "buy" ? "+" : "−") + count(t.shares)));
      tr.appendChild(priceCell(t));
      tr.appendChild(el("td", "ins-left ins-notes", notesOf(t)));
      tr.appendChild(filingLink(t.url));
      body.appendChild(tr);
    });
  }

  // Rows set aside: the price filed is far off the stock's price now.
  function misfiledRows() {
    var box = $("insMisfiled");
    box.innerHTML = "";
    var rows = (market && market.misfiled) || [];
    if (!rows.length) return;
    box.appendChild(el("div", "ins-misfiled-head",
      "Left out of the lists, the price filed looking like a mistake against the stock's price now:"));
    rows.forEach(function (t) {
      var line = el("div", "ins-misfiled-row");
      line.appendChild(el("span", "ins-symbol", (t.symbol || "").trim() || "—"));
      line.appendChild(document.createTextNode(" " + t.company + " · " + t.insider + " " +
        (t.code === "P" ? "bought " : "sold ") + count(t.shares) + " shares at "));
      var p = el("span", "ins-misfiled", price(t.price));
      p.title = misfiledTitle(t, t.now);
      line.appendChild(p);
      line.appendChild(document.createTextNode(" as filed (" + money(t.value) + "); the stock is at " +
        price(t.now) + " · "));
      var link = filingLink(t.url).firstChild;
      if (link) line.appendChild(link);
      box.appendChild(line);
    });
  }

  function renderMarket() {
    var tops = marketScrolls();   // a redraw (new filings each minute) stays where it was
    $("insBuys").innerHTML = "";
    $("insSells").innerHTML = "";
    $("insMisfiled").innerHTML = "";
    if (!market) return;
    marketRows($("insBuys"), market.buys, "buy");
    marketRows($("insSells"), market.sells, "sell");
    misfiledRows();
    Array.prototype.forEach.call(marketWraps(), function (w, i) { w.scrollTop = tops[i] || 0; });
  }

  function schedule(ms) {
    clearTimeout(marketTimer);
    marketTimer = setTimeout(function () { if (tabShown() && wholeMarket()) loadMarket(); }, ms);
  }

  function loadMarket() {
    if (!wholeMarket()) return;
    var mine = ++marketSeq;
    var days = $("insMarketDays").value;
    if (!market || String(market.days) !== days) {
      $("insStatus").textContent = "Listing every company's filings…";
      $("insStatus").classList.remove("error");
    }
    getJSON(API + "market?days=" + days + "&plans=" + ($("insNoPlans").checked ? "0" : "1"))
      .then(function (body) {
        if (mine !== marketSeq) return;
        market = body;
        $("insTitle").textContent = "Insider trades, whole market";
        $("insWhen").textContent = "filed since " + body.since + " · from " + body.source;
        var status = $("insStatus");
        status.classList.toggle("error", !!body.error);
        status.textContent = body.error ? body.error
          : !body.scanning ? count(body.read) + " filings read"
          : body.listed ? "Reading filings: " + count(body.read) + " of " + count(body.listed) + ", newest first…"
          : "Listing every company's filings…";
        if (!body.error && body.checking) status.textContent += " · checking prices, " + count(body.checking) + " left";
        renderMarket();
        loadSaved();
        schedule(body.scanning || body.error || body.checking ? READING_MS : WATCHING_MS);
      })
      .catch(function (err) {
        if (mine !== marketSeq) return;
        $("insStatus").textContent = "Couldn't load: " + err.message;
        $("insStatus").classList.add("error");
        schedule(WATCHING_MS);
      });
  }

  function scopeChanged() {
    var m = wholeMarket();
    if (scope === "market" && !m) marketScroll = marketScrolls();
    scope = m ? "market" : "symbol";
    $("insToMarket").hidden = m || !market;
    Array.prototype.forEach.call(panel.querySelectorAll(".ins-symbol-only"), function (e) { e.hidden = m; });
    Array.prototype.forEach.call(panel.querySelectorAll(".ins-market-only"), function (e) { e.hidden = !m; });
    clearTimeout(marketTimer);
    marketSeq++;
    seq++;
    $("insStatus").textContent = "";
    $("insStatus").classList.remove("error");
    $("insWhen").textContent = "";
    if (m) {
      renderMarket();
      scrollMarket(marketScroll);
      loadMarket();
    } else {
      $("insTitle").textContent = last && last.company ? last.company + " (" + last.symbol + ")" : "Insider trades";
      load();
    }
    askChanged();
  }

  // The ask box (modules/ai/web/ask.js) sends what is on screen: this
  // company's filings, or the whole market's. It asks which with
  // ai:ask-parts, and is told when the answer changes.
  document.addEventListener("ai:ask-parts", function (ev) {
    if (!ev.detail || ev.detail.tab !== "insiders") return;
    ev.detail.parts = [wholeMarket() ? "market_insiders" : "insiders"];
  });
  function askChanged() { document.dispatchEvent(new CustomEvent("ai:ask-refresh")); }

  sortable("symbol", ["insRows"], render);
  sortable("market", ["insBuys", "insSells"], renderMarket);
  function hist() { return window.OpenDashboard && window.OpenDashboard.history; }
  function step(fn) {
    if (hist()) hist().mark();
    fn();
    if (hist()) hist().push();
  }
  $("insScope").addEventListener("change", function () { step(scopeChanged); });
  $("insToMarket").addEventListener("click", function () {
    step(function () {
      $("insScope").value = "market";
      scopeChanged();
    });
  });

  // What Back and Forward keep of this tab (js/history.js).
  if (hist()) hist().register("insiders", {
    save: function () {
      return {
        scope: scope, days: $("insDays").value, marketDays: $("insMarketDays").value,
        show: $("insShow").value, noPlans: $("insNoPlans").checked, sorts: sorts,
        marketScroll: scope === "market" ? marketScrolls() : marketScroll,
      };
    },
    restore: function (s) {
      if (!s) return;
      $("insDays").value = s.days;
      $("insMarketDays").value = s.marketDays;
      $("insShow").value = s.show;
      $("insNoPlans").checked = !!s.noPlans;
      sorts = s.sorts || {};
      Object.keys(paintSorts).forEach(function (n) { paintSorts[n](); });
      marketScroll = s.marketScroll || null;
      scope = "symbol";   // so scopeChanged doesn't take the restored scroll over
      $("insScope").value = s.scope === "market" ? "market" : "symbol";
      scopeChanged();
      if (s.scope !== "market") render();
    },
  });
  $("insDays").addEventListener("change", load);
  $("insMarketDays").addEventListener("change", loadMarket);
  $("insShow").addEventListener("change", render);
  $("insNoPlans").addEventListener("change", function () {
    askChanged();   // plan trades go to the AI, or don't, as here
    if (wholeMarket()) loadMarket();
    else render();
  });
  document.addEventListener("od:selection", function (ev) { onSelection(ev.detail); });
  document.addEventListener("od:tab-shown", function (ev) {
    if (!ev.detail || ev.detail.name !== "insiders") return;
    loadSaved();
    if (wholeMarket()) loadMarket();
    else if (!last || Date.now() - loadedAt > STALE_MS) load();
  });

  onSelection(window.OpenDashboard && window.OpenDashboard.selection());
})();
