// The News tab, from /api/m/news/. Built like the Insiders tab (modules/
// insiders/web/insiders.js): four views under one "Look at" choice.
//
//   This symbol   the shell's symbol's headlines (symbol), with its next
//                 earnings report and last quarters above them
//   Market        the news source's market feeds (market)
//   Earnings      every company's reports to come (earnings); a ticker
//                 clicked there picks it for every tab
//   Economic      the economic reports and the Fed's meetings (economic),
//                 with what the latest of each said; asked again every five
//                 minutes, since a report reaches the source a while after
//                 it's out
//
// Headlines come in all day, so while the tab is on screen it asks again
// every two minutes (the server keeps a reply that long, so several windows
// cost one call). The Find box filters what's on screen, without asking.
//
// A source that rates each story's tone for the tickers it mentions
// (Massive) colours their chips by it, with the reason on hover; in This
// symbol, a badge gives each headline's tone for the symbol itself (body.
// rated: SPY for SPX) and the heading counts them.
//
// The calendar's company names, industries and market caps are read on the
// server in the background (server/company_profiles.py); while some are
// still to read, the calendar asks every few seconds for those read since.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var getJSON = OpenDashboard.util.getJSON;

  var $ = function (id) { return document.getElementById(id); };
  var itemsEl = $("newsItems");
  if (!itemsEl) return;
  var panel = itemsEl.closest(".module-panel") || document;
  var API = "/api/m/news/";
  var REFRESH_MS = 2 * 60 * 1000;
  var CALENDAR_MS = 30 * 60 * 1000;
  var ECONOMIC_MS = 5 * 60 * 1000;
  var PROFILES_MS = 5000;
  var HOURS = { bmo: "Before the open", amc: "After the close", dmh: "During the day", "": "" };
  var HOUR_ORDER = { bmo: 0, dmh: 1, amc: 2, "": 3 };

  var symbol = "";        // the shell's
  var replies = {};       // view -> {body, at}
  var seq = 0;
  var timer = null;
  var calSort = null;     // {key, dir}; null: the server's order, by day

  function tabShown() { return panel === document || !panel.hidden; }
  function scope() { return $("newsScope").value; }

  function ago(epoch) {
    var s = Math.max(0, Date.now() / 1000 - epoch);
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
  }
  function stamp(epoch) {
    return new Date(epoch * 1000).toLocaleString("en-US", {
      weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
    });
  }
  function day(iso) {
    var p = iso.split("-");
    return new Date(+p[0], +p[1] - 1, +p[2]).toLocaleDateString("en-US",
      { weekday: "short", month: "short", day: "numeric" });
  }
  function eps(v) { return v == null ? "" : (v < 0 ? "−$" : "$") + Math.abs(v).toFixed(2); }
  function money(v) {
    if (v == null) return "";
    var a = Math.abs(v);
    if (a >= 1e12) return "$" + (v / 1e12).toFixed(2) + "T";
    if (a >= 1e9) return "$" + (v / 1e9).toFixed(2) + "B";
    if (a >= 1e6) return "$" + (v / 1e6).toFixed(1) + "M";
    if (a >= 1e3) return "$" + (v / 1e3).toFixed(0) + "K";
    return "$" + v.toFixed(0);
  }
  function quarter(r) { return r.quarter && r.year ? "Q" + r.quarter + " " + r.year : ""; }
  function pct(v) { return v == null ? "" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + "%"; }

  var TONES = ["positive", "neutral", "negative"];

  // A headline's rating of `ticker` ({tone, why}), or null.
  function rating(n, ticker) {
    var r = n.sentiment && n.sentiment[ticker];
    return r && TONES.indexOf(r.tone) >= 0 ? r : null;
  }

  function toneText(ticker, r) {
    return ticker + ": " + r.tone + (r.why ? ". " + r.why : "") + " (rated by the news source, not the app)";
  }

  function tickerLink(ticker, cls, rated) {
    var a = el("a", (cls || "news-ticker") + (rated ? " news-tone-" + rated.tone : ""), ticker);
    a.href = "#";
    a.title = (rated ? toneText(ticker, rated) + "\n" : "") + "See " + ticker + "'s news";
    a.addEventListener("click", function (ev) {
      ev.preventDefault();
      $("newsScope").value = "symbol";
      scopeChanged();
      if (window.OpenDashboard && window.OpenDashboard.selectSymbol) window.OpenDashboard.selectSymbol(ticker);
    });
    return a;
  }

  function status(text, error) {
    $("newsStatus").textContent = text || "";
    $("newsStatus").classList.toggle("error", !!error);
  }

  function words() { return $("newsFilter").value.trim().toUpperCase(); }

  // -- headlines -----------------------------------------------------------------

  function matches(n, find) {
    if (!find) return true;
    return (n.headline + " " + n.summary + " " + n.source).toUpperCase().indexOf(find) >= 0 ||
      n.symbols.indexOf(find) >= 0;
  }

  function renderItems(body) {
    itemsEl.innerHTML = "";
    if (!body) return;
    var find = words();
    var items = body.items.filter(function (n) { return matches(n, find); });
    if (!items.length) {
      itemsEl.appendChild(el("li", "news-empty", body.items.length
        ? "None of the " + body.items.length + " headlines match “" + $("newsFilter").value.trim() + "”."
        : scope() === "symbol"
          ? "No headlines for " + body.symbol + " in this period. Futures without an index have none."
          : "No headlines in this feed right now."));
      return;
    }
    items.forEach(function (n) {
      var li = el("li", "news-item");
      var meta = el("div", "news-meta");
      var when = el("span", "news-time", ago(n.published));
      when.title = stamp(n.published);
      meta.appendChild(when);
      if (n.source) meta.appendChild(el("span", "news-source", n.source));
      var own = body.rated ? rating(n, body.rated) : null;
      if (own) {
        var badge = el("span", "news-tone news-tone-" + own.tone, own.tone);
        badge.title = toneText(body.rated, own);
        meta.appendChild(badge);
      }
      n.symbols.slice(0, 8).forEach(function (t) {
        if (t !== (body.symbol || "") && t !== (body.rated || "")) meta.appendChild(tickerLink(t, null, rating(n, t)));
      });
      li.appendChild(meta);
      var a = el("a", "news-headline", n.headline);
      if (/^https?:\/\//.test(n.url)) {
        a.href = n.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
      li.appendChild(a);
      if (n.summary && n.summary !== n.headline) li.appendChild(el("p", "news-summary", n.summary));
      itemsEl.appendChild(li);
    });
  }

  function renderEarnings(body) {
    var box = $("newsEarnings");
    box.innerHTML = "";
    var e = body && body.earnings;
    box.hidden = scope() !== "symbol" || !e || (!e.error && !e.next && !e.history.length);
    if (box.hidden) return;
    if (e.error) {
      box.appendChild(el("div", "news-earn-note", "Earnings: " + e.error));
      return;
    }
    var next = el("div", "news-earn-next");
    next.appendChild(el("div", "label", "Next earnings"));
    if (e.next) {
      next.appendChild(el("div", "value", day(e.next.date)));
      var bits = [HOURS[e.next.hour] || "", quarter(e.next)];
      if (e.next.eps_estimate != null) bits.push("EPS estimate " + eps(e.next.eps_estimate));
      if (e.next.revenue_estimate != null) bits.push("revenue estimate " + money(e.next.revenue_estimate));
      next.appendChild(el("div", "detail", bits.filter(Boolean).join(" · ")));
    } else {
      next.appendChild(el("div", "value", "Not scheduled"));
      next.appendChild(el("div", "detail", "No date in the next four months yet"));
    }
    box.appendChild(next);
    if (e.history.length) {
      var past = el("div", "news-earn-past");
      past.appendChild(el("div", "label", "Last quarters, earnings per share"));
      var t = el("table", "news-earn-table");
      var head = el("tr");
      ["Quarter", "Estimate", "Reported", "Surprise"].forEach(function (h) { head.appendChild(el("th", null, h)); });
      t.appendChild(head);
      e.history.forEach(function (h) {
        var tr = el("tr");
        tr.appendChild(el("td", "news-left", quarter(h) || h.period));
        tr.appendChild(el("td", null, eps(h.eps_estimate)));
        tr.appendChild(el("td", null, eps(h.eps_actual)));
        var s = el("td", h.surprise_pct > 0 ? "news-up" : h.surprise_pct < 0 ? "news-down" : null, pct(h.surprise_pct));
        tr.appendChild(s);
        t.appendChild(tr);
      });
      past.appendChild(t);
      box.appendChild(past);
    }
  }

  // -- the earnings calendar -----------------------------------------------------

  // A market cap in another currency says which.
  function cap(p) {
    if (!p || p.market_cap == null) return "";
    var text = money(p.market_cap);
    return p.currency && p.currency !== "USD" ? text.slice(1) + " " + p.currency : text;
  }

  // Sorting, by the heading last clicked: the day, the time of day, names
  // and industries soonest or A to Z first, amounts largest first; a second
  // click the other way. Blanks stay at the bottom.
  var CAL_KEYS = {
    date: function (r) { return r.date + HOUR_ORDER[r.hour || ""]; },
    symbol: function (r) { return r.symbol; },
    hour: function (r) { return HOUR_ORDER[r.hour || ""]; },
    cap: function (r) { return r.profile ? r.profile.market_cap : null; },
    industry: function (r) { return r.profile ? r.profile.industry : null; },
    eps: function (r) { return r.eps_estimate; },
    revenue: function (r) { return r.revenue_estimate; }
  };
  var ASC_FIRST = { date: 1, symbol: 1, hour: 1, industry: 1 };

  function blank(v) { return v == null || v === ""; }

  function sortCalendar(rows) {
    if (!calSort) return rows;
    var get = CAL_KEYS[calSort.key];
    return rows.slice().sort(function (a, b) {
      var va = get(a), vb = get(b);
      if (blank(va) || blank(vb)) return blank(va) - blank(vb);
      var c = typeof va === "string" ? va.localeCompare(vb, "en-US", { sensitivity: "base" }) : va - vb;
      return c * calSort.dir;
    });
  }

  function sortableCalendar() {
    var heads = $("newsCalRows").closest("table").querySelectorAll("th[data-sort]");
    Array.prototype.forEach.call(heads, function (th) {
      th.classList.add("news-sortable");
      th.title = "Sort by " + th.textContent.toLowerCase();
      th.addEventListener("click", function () {
        var key = th.dataset.sort;
        calSort = { key: key, dir: calSort && calSort.key === key ? -calSort.dir : ASC_FIRST[key] ? 1 : -1 };
        Array.prototype.forEach.call(heads, function (h) {
          var on = h.dataset.sort === key;
          h.classList.toggle("news-asc", on && calSort.dir > 0);
          h.classList.toggle("news-desc", on && calSort.dir < 0);
        });
        render();
      });
    });
  }

  function readingProfiles(body) { return !!(body && body.profiles && body.profiles.left > 0); }

  function renderCalendar(body) {
    var rows = $("newsCalRows");
    rows.innerHTML = "";
    if (!body) return;
    var find = words();
    var estimated = $("newsEstimated").checked;
    var minCap = +$("newsMinCap").value;
    var unread = 0;
    var shown = body.rows.filter(function (r) {
      if (estimated && r.eps_estimate == null && r.revenue_estimate == null) return false;
      if (find && r.symbol.indexOf(find) !== 0) return false;
      if (minCap) {
        if (!("profile" in r)) unread++;
        return !!(r.profile && r.profile.market_cap >= minCap);
      }
      return true;
    });
    if (!shown.length) {
      var tr = el("tr");
      var td = el("td", "news-empty", !body.rows.length ? "No reports listed for these days."
        : unread ? "None of the market caps read so far match; " + unread + " still to read."
        : "None of the " + body.rows.length + " reports match.");
      td.colSpan = 10;
      tr.appendChild(td);
      rows.appendChild(tr);
      return;
    }
    // By day, the day written once, unless sorted by something else.
    var byDay = !calSort || calSort.key === "date";
    var lastDate = "";
    sortCalendar(shown).forEach(function (r) {
      var first = r.date !== lastDate;
      var tr = el("tr", byDay && first ? "news-day-start" : null);
      tr.appendChild(el("td", "news-left news-date", !byDay || first ? day(r.date) : ""));
      lastDate = r.date;
      var p = r.profile;
      var sym = el("td", "news-left news-cal-symbol");
      sym.appendChild(tickerLink(r.symbol, "news-cal-ticker"));
      if (p && p.name) {
        var name = el("div", "news-cal-name", p.name);
        name.title = p.name;
        sym.appendChild(name);
      }
      tr.appendChild(sym);
      tr.appendChild(el("td", "news-left news-hour", HOURS[r.hour] || ""));
      tr.appendChild(el("td", "news-left", quarter(r)));
      var read = "profile" in r;
      tr.appendChild(el("td", read ? null : "news-unread", read ? cap(p) : "…"));
      var industry = el("td", "news-left news-industry", p ? p.industry : "");
      if (p && p.industry) industry.title = p.industry;
      tr.appendChild(industry);
      tr.appendChild(el("td", null, eps(r.eps_estimate)));
      var actual = el("td", null, eps(r.eps_actual));
      if (r.eps_actual != null && r.eps_estimate != null)
        actual.className = r.eps_actual > r.eps_estimate ? "news-up" : r.eps_actual < r.eps_estimate ? "news-down" : "";
      tr.appendChild(actual);
      tr.appendChild(el("td", null, money(r.revenue_estimate)));
      tr.appendChild(el("td", null, money(r.revenue_actual)));
      rows.appendChild(tr);
    });
  }

  // -- the economic calendar -----------------------------------------------------

  // "08:30" as "8:30 am".
  function clock(t) {
    if (!t) return "";
    var h = +t.slice(0, 2), m = t.slice(3);
    return (h % 12 || 12) + ":" + m + (h < 12 ? " am" : " pm");
  }

  function reading(v, unit) {
    if (v == null) return "";
    if (unit === "%") return (v < 0 ? "−" : "") + Math.abs(v).toFixed(Math.abs(v) < 10 ? 2 : 1) + "%";
    if (unit === "K") {
      var a = Math.abs(v), sign = v < 0 ? "−" : "";
      return a >= 1000 ? sign + (a / 1000).toFixed(2) + "M" : sign + a.toFixed(a < 10 ? 1 : 0) + "K";
    }
    return String(v);
  }

  // "2026-10-01" as "Oct 2026", or the week for a weekly one ("week of Oct 31").
  function period(iso, weekly) {
    if (!iso) return "";
    var p = iso.split("-"), d = new Date(+p[0], +p[1] - 1, +p[2]);
    return weekly ? "week of " + d.toLocaleDateString("en-US", { month: "short", day: "numeric" })
      : d.toLocaleDateString("en-US", { month: "short", year: "numeric" });
  }

  var ECON_STATUS = {
    out: "",
    late: "Out, not in from the source yet. Last time: ",
    due: "Last time: "
  };

  function econReadings(r) {
    var td = el("td", "news-left news-econ-said");
    if (!r.readings.length) return td;
    if (ECON_STATUS[r.status]) td.appendChild(el("span", "news-econ-when", ECON_STATUS[r.status]));
    var weekly = r.id.indexOf("claims:") === 0;
    r.readings.forEach(function (x) {
      var chip = el("span", "news-econ-reading");
      chip.appendChild(el("span", "news-econ-label", x.label + " "));
      chip.appendChild(el("b", null, reading(x.value, x.unit)));
      if (x.previous != null) chip.appendChild(el("span", "news-econ-prev", " (before: " + reading(x.previous, x.unit) + ")"));
      chip.title = x.label + " for " + period(x.period, weekly);
      td.appendChild(chip);
    });
    return td;
  }

  function renderEconomic(body) {
    var rows = $("newsEconRows");
    rows.innerHTML = "";
    var notice = $("newsEconNotice");
    notice.textContent = body && body.notice ? body.notice : "";
    notice.hidden = scope() !== "economic" || !notice.textContent;
    if (!body) return;
    var find = words(), highOnly = $("newsHighOnly").checked;
    var shown = body.rows.filter(function (r) {
      return (!highOnly || r.impact === "high") && (!find || r.name.toUpperCase().indexOf(find) >= 0);
    });
    if (!shown.length) {
      var tr = el("tr");
      var td = el("td", "news-empty", !body.rows.length ? "No reports listed for these days."
        : "None of the " + body.rows.length + " reports match.");
      td.colSpan = 5;
      tr.appendChild(td);
      rows.appendChild(tr);
      return;
    }
    var today = new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
    var lastDate = "";
    shown.forEach(function (r) {
      var first = r.date !== lastDate;
      var cls = [first ? "news-day-start" : "", r.date === today ? "news-econ-today" : "",
        r.status === "due" ? "" : "news-econ-past"].filter(Boolean).join(" ");
      var tr = el("tr", cls || null);
      tr.appendChild(el("td", "news-left news-date", first ? (r.date === today ? "Today" : day(r.date)) : ""));
      lastDate = r.date;
      tr.appendChild(el("td", "news-left news-hour", clock(r.time)));
      tr.appendChild(el("td", "news-left news-econ-name", r.name));
      tr.appendChild(el("td", "news-left", null)).appendChild(el("span", "news-impact news-impact-" + r.impact, r.impact));
      tr.appendChild(econReadings(r));
      rows.appendChild(tr);
    });
  }

  // -- loading ---------------------------------------------------------------------

  function view() {
    var s = scope();
    if (s === "symbol") return { key: "symbol:" + symbol + ":" + $("newsDays").value,
      url: "symbol?symbol=" + encodeURIComponent(symbol) + "&days=" + $("newsDays").value, every: REFRESH_MS };
    if (s === "market") return { key: "market:" + $("newsCategory").value,
      url: "market?category=" + encodeURIComponent($("newsCategory").value), every: REFRESH_MS };
    if (s === "economic") return { key: "economic:" + $("newsEconDays").value,
      url: "economic?days=" + $("newsEconDays").value, every: ECONOMIC_MS };
    var key = "earnings:" + $("newsCalDays").value, got = replies[key];
    return { key: key, url: "earnings?days=" + $("newsCalDays").value,
      every: got && readingProfiles(got.body) ? PROFILES_MS : CALENDAR_MS };
  }

  function render() {
    var s = scope(), v = view(), got = replies[v.key];
    var body = got && got.body;
    if (s === "economic") {
      renderEconomic(body);
      $("newsTitle").textContent = "Economic calendar";
      $("newsWhen").textContent = body ? day(body.from) + " to " + day(body.to) + " · from " + body.source +
        " and the Fed's schedule" + (body.fomc_missing ? " (the app lists Fed meetings to " + day(body.fomc_listed_to) + ")" : "") : "";
      return;
    }
    if (s === "earnings") {
      renderCalendar(body);
      $("newsTitle").textContent = "Earnings calendar";
      var when = body ? day(body.from) + " to " + day(body.to) + " · from " + body.source : "";
      var pr = body && body.profiles;
      if (pr && pr.error) when += " · company profiles: " + pr.error;
      else if (pr && pr.left) when += " · reading company profiles from " + pr.source + ", " + pr.left + " to go";
      $("newsWhen").textContent = when;
      return;
    }
    renderItems(body);
    renderEarnings(s === "symbol" ? body : null);
    $("newsTitle").textContent = s === "symbol" ? (symbol ? symbol + " news" : "News") : "Market headlines";
    $("newsWhen").textContent = body ? "from " + body.source + (s === "symbol" ? tally(body) : "") : "";
  }

  // " · SPY sentiment: 12 positive, 40 neutral, 3 negative", or "" when no
  // headline rates the symbol.
  function tally(body) {
    if (!body.rated) return "";
    var counts = { positive: 0, neutral: 0, negative: 0 }, any = false;
    body.items.forEach(function (n) {
      var r = rating(n, body.rated);
      if (r) { counts[r.tone] += 1; any = true; }
    });
    return any ? " · " + body.rated + " sentiment: " + TONES.map(function (t) { return counts[t] + " " + t; }).join(", ") : "";
  }

  function fillCategories(list) {
    var select = $("newsCategory");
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
    if (scope() === "symbol" && !symbol) return;
    var v = view(), mine = ++seq;
    if (!replies[v.key]) status("Loading…");
    getJSON(API + v.url)
      .then(function (body) {
        if (mine !== seq) return;
        replies[v.key] = { body: body, at: Date.now() };
        if (body.categories) fillCategories(body.categories);
        status("");
        render();
        schedule(view().every);   // sooner while company profiles are still being read
      })
      .catch(function (err) {
        if (mine !== seq) return;
        status(err.capability === "economic_calendar"
          ? "Connect FRED (a free key) on the Connections tab for the economic calendar."
          : "Couldn't load: " + err.message, true);   // the last good view stays
        schedule(v.every);
      });
  }

  // Show what's kept at once; ask again only when it's old.
  function refresh() {
    render();
    var got = replies[view().key];
    if (!got || Date.now() - got.at > view().every) load();
    else schedule(view().every - (Date.now() - got.at));
  }

  function scopeChanged() {
    var s = scope();
    Array.prototype.forEach.call(panel.querySelectorAll(".news-symbol-only, .news-market-only, .news-earnings-only, .news-economic-only"),
      function (e) { e.hidden = !e.classList.contains("news-" + s + "-only"); });
    $("newsFilter").placeholder = s === "earnings" ? "Ticker" : s === "economic" ? "Report" : "Word or ticker";
    seq++;
    status("");
    refresh();
  }

  function onSelection(s) {
    if (!s || !s.symbol) return;
    // The selection bar's Refresh: ask again now, whichever scope is up.
    if (s.refresh && s.symbol === symbol) {
      seq++;
      if (tabShown()) load();
      return;
    }
    if (s.symbol === symbol) return;
    symbol = s.symbol;
    if (scope() === "symbol") {
      seq++;
      if (tabShown()) refresh();
      else render();
    }
  }

  $("newsScope").addEventListener("change", scopeChanged);
  ["newsDays", "newsCategory", "newsCalDays", "newsEconDays"].forEach(function (id) {
    $(id).addEventListener("change", function () { seq++; refresh(); });
  });
  $("newsFilter").addEventListener("input", render);
  $("newsEstimated").addEventListener("change", render);
  $("newsMinCap").addEventListener("change", render);
  $("newsHighOnly").addEventListener("change", render);
  sortableCalendar();
  document.addEventListener("od:selection", function (ev) { onSelection(ev.detail); });
  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "news") refresh();
    else clearTimeout(timer);
  });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && tabShown()) refresh();
  });

  onSelection(window.OpenDashboard && window.OpenDashboard.selection());
})();
