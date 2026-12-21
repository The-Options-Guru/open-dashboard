// Large orders: single option orders out of the tape above a premium
// threshold, newest first. Data from /api/m/flow/flags (flagged server-side
// as the tape is recorded). On a wide
// screen this card is lifted into the empty left margin as a fixed rail;
// below that it sits inline above the aggressor-flow chart. Same element
// either way — CSS decides (flow.css).
//
// Its own IIFE, sharing no globals. DOM events are its only seams:
//
//  - `gex:flow-combo` (flow.js) — the session the aggressor-flow chart is
//    drawing, which can be a past one from its session picker or its
//    weekend fallback. Once this has arrived it wins, so the card and the
//    chart never show different days. `pending` means flow.js is still
//    deciding: wait rather than fetch. It also carries the source to read
//    (the same as the chart's) and whether the symbol is recorded at all.
//    Loaded before flow.js (module.toml), so it hears the first one.
//  - `gex:snapshot-loaded` (the GEX tab's dashboard.js) — per-strike open
//    interest, for the ">OI" tag; without the GEX tab there is no tag. Only a single-expiration snapshot counts: an "All
//    expirations" one sums OI across ten dates, which says nothing about
//    whether a 0DTE order exceeded its own contract's book.
//  - `gex:spot-points` (flow.js) — the spot series flow.js already fetched,
//    so this card costs no /api/m/gex/gex-history request of its own. Only a
//    fallback now: an order uploaded since 2026-09-26 carries its own `spot`,
//    the underlying at its own millisecond as the tape recorded it.
//
// And it sends one: `gex:flow-focus`, when a row is clicked, which flow.js
// answers by outlining that strike and time on the heatmap.
//
// Rules that are easy to undo:
//
//  - **Colour is direction, not side.** Same as the heatmap: calls bought and
//    puts sold are bullish (--bull), calls sold and puts bought bearish.
//  - **An order mostly at mid is labelled MID and has no direction.** Never
//    split, never guessed — the same rule the heatmap follows.
//  - **">OI" says "likely opening", not "opening".** Contracts in one order
//    beyond the contract's settled open interest can't all be closing
//    yesterday's positions — but they can be closing ones opened earlier
//    today. It's the only open/close hint the tape allows.
//  - **A multi-leg package is one row.** The tape flags each leg with its
//    package's leg count and total (`pkgLegs`/`pkgPremium`); legs share
//    tsMs and contracts, which is how they're put back together here. The
//    threshold and the count judge the package on its total. Its direction
//    comes from its legs' own sides (pkgLean): claimed only when every leg
//    reads bought or sold and they add up to one way, else PACKAGE with no
//    colour. Measured 2026-09-28 on production's 513 same-ms groups: 378
//    had every leg classified, and 282 of those were one leg bought and one
//    sold -- a spread's signature, which noise at 2 legs would hit half the
//    time, not 3 in 4. So a leg printing against the package price still
//    lands on the right side of its own quote often enough to read.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var etDate = OpenDashboard.util.etDate;
  var sessionLabel = OpenDashboard.util.sessionLabel;

  var card = document.getElementById("flagsCard");
  // Fresh JS against cached HTML: no card, nothing to do.
  if (!card) return;
  var list = document.getElementById("flagsList");
  var status = document.getElementById("flagsStatus");
  var countEl = document.getElementById("flagsCount");
  var minSelect = document.getElementById("flagsMin");

  var MINUTE = 60000;
  var POLL_MS = 60000;
  // The tape feed re-sends its last 3 minutes, which can grow, add or drop a
  // flag; re-read a little more than that and replace what's held.
  var REFETCH_MS = 5 * MINUTE;
  // Same lookback flow.js uses: gex_series is written only on refreshes.
  var SPOT_LOOKBACK_MS = 10 * MINUTE;
  // "BOUGHT"/"SOLD" needs this share of the classified contracts.
  var LEAN_SHARE = 0.8;
  var MAX_RENDERED = 300;
  var MIN_KEY = "flagsMinPremium";
  var combo = null;          // {symbol, root, expiration, day, source, recorded}, from flow.js
  var flags = [];            // newest first
  var oi = null;             // Map strike -> [callOi, putOi] for `combo`
  var spotPoints = [];       // [{tsMs, spot}] ascending, for `combo`
  var seenKeys = null;       // keys already rendered, to mark new arrivals
  var openPkgs = new Set();  // package keys the viewer has expanded
  var pollTimer = null;
  var fetchSeq = 0;

  // ---- pure helpers (kept free of the DOM so they can be tested) -------

  function flagKey(f) {
    return f.tsMs + "|" + f.right + "|" + f.strike + (f.expiration ? "|" + f.expiration : "");
  }

  /** " 11/20" after a contract, in the "All expirations" view (each flag
   *  names its expiration there); "" otherwise. */
  function expBit(f) {
    if (!f.expiration) return "";
    var p = f.expiration.split("-");
    return " " + Number(p[1]) + "/" + Number(p[2]);
  }

  /** What the threshold is held against: a leg's package total, else its own. */
  function weightOf(f) {
    return typeof f.pkgPremium === "number" ? f.pkgPremium : f.premium;
  }

  /**
   * Flags (newest first) -> rows to draw: a single order stays itself, a
   * package's legs collapse into { pkg: true, key, tsMs, contracts,
   * premium, declared, legs } at the position of its first leg. Legs are
   * keyed by (tsMs, contracts), the tape's own grouping rule, and sorted
   * calls first, then by strike, so a structure reads left to right.
   */
  function groupPackages(list) {
    var out = [];
    var byKey = new Map();
    list.forEach(function (f) {
      if (typeof f.pkgLegs !== "number") { out.push(f); return; }
      // Per expiration: the tape groups a package within one expiration's
      // prints, so two at the same moment and size in two expirations are two.
      var key = "pkg|" + f.tsMs + "|" + f.contracts + (f.expiration ? "|" + f.expiration : "");
      var item = byKey.get(key);
      if (!item) {
        item = { pkg: true, key: key, tsMs: f.tsMs, contracts: f.contracts, premium: f.pkgPremium,
                 declared: f.pkgLegs, legs: [] };
        byKey.set(key, item);
        out.push(item);
      }
      item.legs.push(f);
    });
    byKey.forEach(function (item) {
      item.legs.sort(function (a, b) { return a.right === b.right ? a.strike - b.strike : a.right === "C" ? -1 : 1; });
    });
    return out;
  }

  /** "calls", "puts" or "calls + puts": all a leg list can honestly say. */
  function pkgShape(legs) {
    var c = legs.some(function (l) { return l.right === "C"; });
    var p = legs.some(function (l) { return l.right === "P"; });
    return c && p ? "calls + puts" : c ? "calls" : "puts";
  }

  /**
   * Which way an order leans. MID when unclassified contracts outnumber the
   * classified ones; BOUGHT/SOLD when one side holds LEAN_SHARE of the
   * classified; MIXED otherwise. `dir` is the market direction that implies,
   * or null.
   */
  function leanOf(f) {
    var classified = f.bought + f.sold;
    if (f.unclassified > classified || classified === 0) return { label: "MID", dir: null };
    var side = f.bought >= LEAN_SHARE * classified ? "bought" : f.sold >= LEAN_SHARE * classified ? "sold" : null;
    if (!side) return { label: "MIXED", dir: null };
    var bullish = (side === "bought") === (f.right === "C");
    return { label: side === "bought" ? "BOUGHT" : "SOLD", dir: bullish ? "bull" : "bear" };
  }

  /**
   * Which way a package leans, from its legs' own sides. Every leg must read
   * BOUGHT or SOLD, or nothing is claimed (PACKAGE). If every leg points the
   * same way, that is the package's direction. A two-leg, one-type spread
   * with one leg bought and one sold is a vertical: it leans with the leg
   * nearer the money (the lower-strike call, the higher-strike put), because
   * that leg has the larger delta at any volatility, one expiration being
   * shared. Two types pulling opposite ways is a straddle/strangle: LONG VOL
   * or SHORT VOL, no colour. Anything else (butterflies, condors) is left as
   * PACKAGE -- its net direction depends on deltas the tape doesn't carry.
   */
  function pkgLean(legs) {
    var leans = legs.map(leanOf);
    if (!leans.every(function (l) { return l.dir; })) return { label: "PACKAGE", dir: null };
    var dirs = leans.map(function (l) { return l.dir; });
    if (dirs.every(function (d) { return d === dirs[0]; })) {
      return { label: dirs[0] === "bull" ? "BULLISH" : "BEARISH", dir: dirs[0] };
    }
    if (legs.length !== 2) return { label: "PACKAGE", dir: null };
    var a = legs[0], b = legs[1];
    if (a.right === b.right) {
      var nearer = (a.right === "C") === (a.strike < b.strike) ? 0 : 1;
      var d = dirs[nearer];
      return { label: d === "bull" ? "BULLISH" : "BEARISH", dir: d };
    }
    // Different types, opposite directions: both bought or both sold.
    return { label: leans[0].label === "BOUGHT" ? "LONG VOL" : "SHORT VOL", dir: null };
  }

  /**
   * "bought 7700C", "sold 7720C", "7700C at mid", "7700C mixed": a leg's side
   * in words, on the collapsed row, so it reads without expanding or
   * hovering. (A +/- prefix was tried first and read as nothing.)
   */
  function legName(f) {
    var side = leanOf(f).label;
    var name = fmtStrike(f.strike) + f.right + expBit(f);
    return side === "BOUGHT" ? "bought " + name : side === "SOLD" ? "sold " + name
      : side === "MID" ? name + " at mid" : name + " mixed";
  }

  /** Latest spot reading at or before tsMs, within the lookback; else null. */
  function spotAt(points, tsMs) {
    var best = null;
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (p.tsMs > tsMs) break;
      if (p.tsMs > tsMs - SPOT_LOOKBACK_MS) best = p.spot;
    }
    return best;
  }

  /** Points out of the money (positive) or in it (negative). */
  function otmBy(f, spot) {
    return f.right === "C" ? f.strike - spot : spot - f.strike;
  }

  /** true / false, or null when the strike's OI isn't known. */
  function exceedsOi(f, oiMap) {
    if (!oiMap) return null;
    var pair = oiMap.get(f.strike);
    if (!pair) return null;
    var n = f.right === "C" ? pair[0] : pair[1];
    return typeof n === "number" ? f.contracts > n : null;
  }

  /**
   * Fold a re-read into the held list. Everything after `sinceMs` is
   * replaced by what the server now says, because a re-sent minute can drop
   * a flag as well as add one. Newest first.
   */
  function mergeFlags(held, incoming, sinceMs) {
    return held.filter(function (f) { return f.tsMs <= sinceMs; })
      .concat(incoming)
      .sort(byNewest);
  }

  function byNewest(a, b) {
    return b.tsMs - a.tsMs || weightOf(b) - weightOf(a) || b.premium - a.premium;
  }

  function fmtPremium(n) {
    if (n >= 1e6) return "$" + (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M";
    return "$" + Math.round(n / 1e3) + "k";
  }
  function fmtInt(n) {
    return Math.round(n).toLocaleString("en-US");
  }
  function fmtStrike(k) {
    return Number.isInteger(k) ? String(k) : k.toFixed(1);
  }
  function etTime(ms) {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).format(new Date(ms));
  }
  function etMinutes(ms) {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date(ms));
    var h = 0, m = 0;
    parts.forEach(function (p) {
      if (p.type === "hour") h = parseInt(p.value, 10) % 24;
      if (p.type === "minute") m = parseInt(p.value, 10);
    });
    return h * 60 + m;
  }
  /** A future ("/ES"), whose day is its session from 18:00 ET (flow.js). */
  function isFutureSym(c) { return !!c && (c.symbol || "").charAt(0) === "/"; }

  // ---- state -----------------------------------------------------------

  function supported(c) {
    return !!c && c.recorded === true && (/^\d{4}-\d{2}-\d{2}$/.test(c.expiration) || c.expiration === "ALL");
  }
  // Today's tape day, as flow.js todayFor.
  function isToday(c) {
    var now = Date.now();
    if (c && !isFutureSym(c)) return c.day === new Date(now).toISOString().slice(0, 10);
    return c && c.day === etDate(etMinutes(now) >= 18 * 60 ? now + 12 * 3600 * 1000 : now);
  }
  /** The same contracts: open interest belongs to these, whatever the day. */
  function sameExpiration(a, b) {
    return !!a && !!b && a.symbol === b.symbol && a.root === b.root && a.expiration === b.expiration;
  }
  /** The same session: those contracts' tape on one trading day. */
  function sameCombo(a, b) {
    return sameExpiration(a, b) && a.day === b.day;
  }
  /** The session's day, and its expiration when that isn't the day's own. */
  function dayLabel(c) {
    return sessionLabel(c.day) + (c.expiration === "ALL" ? " \u00b7 all expirations"
      : c.expiration !== c.day ? " \u00b7 exp " + sessionLabel(c.expiration) : "");
  }
  function marketish() {
    var parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    }).formatToParts(new Date());
    var get = function (t) { return (parts.find(function (p) { return p.type === t; }) || {}).value; };
    var wd = get("weekday");
    if (isFutureSym(combo)) {
      var mins = etMinutes(Date.now());
      if (wd === "Sat" || (wd === "Sun" && mins < 18 * 60) || (wd === "Fri" && mins >= 17 * 60)) return false;
      return mins < 17 * 60 || mins >= 18 * 60;
    }
    // Weekdays, and Sunday evening from 20:00 ET: Monday's overnight hours.
    return (wd !== "Sat" && wd !== "Sun") || (wd === "Sun" && etMinutes(Date.now()) >= 20 * 60);
  }

  function minPremium() {
    var n = minSelect ? Number(minSelect.value) : 250000;
    return Number.isFinite(n) && n > 0 ? n : 250000;
  }

  // Per-viewer preference; storage can throw in a private window.
  try {
    var saved = localStorage.getItem(MIN_KEY);
    if (saved && minSelect && minSelect.querySelector('option[value="' + saved + '"]')) minSelect.value = saved;
  } catch (e) { /* default stays */ }

  // ---- fetching --------------------------------------------------------

  function query(c) {
    return "symbol=" + encodeURIComponent(c.symbol) + "&root=" + encodeURIComponent(c.root) +
      "&expiration=" + encodeURIComponent(c.expiration) + "&day=" + encodeURIComponent(c.day) +
      (c.source ? "&source=" + encodeURIComponent(c.source) : "");
  }

  // Everything stored is fetched and the threshold applied here, so changing
  // it redraws without a request. A busy session at the tape's $100k
  // floor has run past 2,000 rows (one per leg); the server's cap is 5,000.
  function load(full) {
    if (!supported(combo)) { render(); return; }
    var seq = ++fetchSeq;
    var since = !full && flags.length ? flags[0].tsMs - REFETCH_MS : 0;
    fetch("/api/m/flow/flags?" + query(combo) + (since ? "&since=" + since : ""), { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (body) {
        if (seq !== fetchSeq) return; // a newer combo owns the card now
        var incoming = (body && Array.isArray(body.flags)) ? body.flags : [];
        flags = full ? incoming.slice().sort(byNewest) : mergeFlags(flags, incoming, since);
        render();
      })
      .catch(function () {
        if (seq === fetchSeq && status) status.textContent = "Couldn't load flags — retrying.";
      });
  }

  function schedule() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    if (!supported(combo) || !isToday(combo)) return;
    pollTimer = setInterval(function () {
      if (document.visibilityState === "visible" && marketish()) load(false);
    }, POLL_MS);
  }

  function setCombo(d, pending) {
    if (!pending && sameCombo(combo, d) && combo.source === (d.source || "") &&
        combo.recorded === (d.recorded === true)) return;
    // Open interest comes from the GEX tab's snapshot, whatever source the
    // tape is read from: a change of source alone keeps it.
    var keepOi = !pending && sameExpiration(combo, d);
    combo = pending ? null : { symbol: d.symbol, root: d.root, expiration: d.expiration, day: d.day,
                               source: d.source || "", recorded: d.recorded === true };
    flags = [];
    if (!keepOi) oi = null;
    spotPoints = [];
    seenKeys = null;
    openPkgs = new Set();
    fetchSeq++; // whatever was in flight belongs to the old combo
    if (pending) {
      if (pollTimer) clearInterval(pollTimer);
      pollTimer = null;
      list.innerHTML = "";
      if (countEl) countEl.textContent = "";
      showStatus("Loading\u2026");
      return;
    }
    load(true);
    schedule();
  }

  document.addEventListener("od:hours", function () { render(); });
  document.addEventListener("gex:flow-combo", function (ev) {
    var d = ev && ev.detail;
    if (!d) return;
    setCombo(d, !!d.pending);
  });

  document.addEventListener("gex:snapshot-loaded", function (ev) {
    var d = ev && ev.detail;
    // An "All expirations" snapshot sums OI over ten dates, which says
    // nothing about one contract: no >OI tag from it.
    if (!d || !sameExpiration(combo, d) || combo.expiration === "ALL" || !Array.isArray(d.strikes)) return;
    var m = new Map();
    d.strikes.forEach(function (s) { m.set(s[0], [s[1], s[2]]); });
    oi = m;
    render();
  });

  document.addEventListener("gex:spot-points", function (ev) {
    var d = ev && ev.detail;
    if (!d || !sameCombo(combo, d) || !Array.isArray(d.points)) return;
    spotPoints = d.points;
    render();
  });

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && supported(combo) && isToday(combo)) load(false);
  });

  if (minSelect) {
    minSelect.addEventListener("change", function () {
      try { localStorage.setItem(MIN_KEY, minSelect.value); } catch (e) { /* not kept */ }
      render();
    });
  }

  // ---- rendering -------------------------------------------------------

  function showStatus(msg) {
    if (status) { status.textContent = msg; status.style.display = msg ? "" : "none"; }
  }

  function render() {
    if (!combo) return;
    if (!supported(combo)) {
      list.innerHTML = "";
      if (countEl) countEl.textContent = "";
      showStatus(combo.recorded
        ? "Large orders come from the tape of a single expiration."
        : combo.symbol + " isn't recorded. Large orders come from the recorder: add " + combo.symbol +
          " on the Recorder tab to record it.");
      return;
    }
    var min = minPremium();
    // Regular hours only unless the app's Extended hours switch is on (js/hours.js).
    var inHours = flags.filter(function (f) { return OpenDashboard.hours.shows(f.tsMs); });
    var shown = groupPackages(inHours.filter(function (f) { return weightOf(f) >= min; }));
    if (countEl) countEl.textContent = shown.length ? fmtInt(shown.length) + (isToday(combo) ? " today" : " · " + sessionLabel(combo.day)) : "";
    if (!shown.length) {
      list.innerHTML = "";
      showStatus(flags.length && !inHours.length
        ? "No large orders in regular hours (9:30 am to 4 pm ET)" + (isToday(combo) ? " yet" : "") +
          ". Turn on Extended hours at the top to see the ones outside them."
        : flags.length
        ? "Nothing at " + fmtPremium(min) + " or more yet — lower the threshold to see smaller orders."
        : isToday(combo)
          ? "No large orders yet today. Recording starts at 09:20 ET; orders appear about a minute after they print."
          : "No large orders were recorded for " + dayLabel(combo) + ".");
      seenKeys = new Set();
      return;
    }
    showStatus("");

    var first = seenKeys === null;
    var nextSeen = new Set();
    var frag = document.createDocumentFragment();
    shown.slice(0, MAX_RENDERED).forEach(function (item) {
      var key = item.pkg ? item.key : flagKey(item);
      nextSeen.add(key);
      var isNew = !first && !seenKeys.has(key);
      frag.appendChild(item.pkg ? packageRow(item, isNew) : orderRow(item, isNew));
    });
    list.innerHTML = "";
    list.appendChild(frag);
    seenKeys = nextSeen;
  }

  /** "spot 7712 · 12 OTM", or null without a spot. */
  function spotBit(f) {
    var spot = typeof f.spot === "number" ? f.spot : spotAt(spotPoints, f.tsMs);
    if (spot == null) return null;
    var d = otmBy(f, spot);
    // SPY's strikes are a dollar apart, so whole points would read "0 OTM".
    var dp = spot < 1000 ? 2 : 0;
    return "spot " + spot.toFixed(dp) + " · " + Math.abs(d).toFixed(dp) + (d >= 0 ? " OTM" : " ITM");
  }

  function oiTag() {
    var o = el("span", "flag-tag", ">OI");
    o.title = "Larger than this contract's open interest at the open — likely at least partly opening.";
    return o;
  }

  function sidesTitle(f) {
    return fmtInt(f.bought) + " bought · " + fmtInt(f.sold) + " sold · " + fmtInt(f.unclassified) +
      " at mid · " + fmtInt(f.fills) + " fill" + (f.fills === 1 ? "" : "s");
  }

  function orderRow(f, isNew) {
    var lean = leanOf(f);
    var row = el("button", "flag-row" + (lean.dir ? " flag-" + lean.dir : "") + (isNew ? " flag-new" : ""));
    row.type = "button";

    var top = el("span", "flag-top");
    top.appendChild(el("span", "flag-time", etTime(f.tsMs)));
    top.appendChild(el("span", "flag-contract", fmtStrike(f.strike) + f.right + expBit(f)));
    top.appendChild(el("span", "flag-size", fmtInt(f.contracts) + "×"));
    top.appendChild(el("span", "flag-prem", fmtPremium(f.premium)));
    top.appendChild(el("span", "flag-lean", lean.label));
    row.appendChild(top);

    var bits = ["@ " + f.vwap.toFixed(2)];
    var sb = spotBit(f);
    if (sb) bits.push(sb);
    var sub = el("span", "flag-sub", bits.join(" · "));
    if (f.exchanges > 1) {
      var sw = el("span", "flag-tag", "SWEEP");
      sw.title = "Filled on " + f.exchanges + " exchanges (older sessions may undercount).";
      sub.appendChild(sw);
    }
    if (exceedsOi(f, oi) === true) sub.appendChild(oiTag());
    row.appendChild(sub);

    row.title = sidesTitle(f) + ". Click to find it on the aggressor-flow chart.";
    row.addEventListener("click", function () { focusOnChart(f); });
    return row;
  }

  /**
   * A package: one uncoloured header that expands to its legs. The header
   * toggles; each leg finds itself on the aggressor-flow chart, like an
   * ordinary row.
   */
  function packageRow(p, isNew) {
    var wrap = el("div", "flag-pkg" + (isNew ? " flag-new" : ""));
    var open = openPkgs.has(p.key);
    var lean = pkgLean(p.legs);
    var head = el("button", "flag-row flag-pkg-head" + (lean.dir ? " flag-" + lean.dir : ""));
    head.type = "button";
    head.setAttribute("aria-expanded", open ? "true" : "false");

    var top = el("span", "flag-top");
    top.appendChild(el("span", "flag-time", etTime(p.tsMs)));
    top.appendChild(el("span", "flag-contract", p.legs.length + "-leg"));
    top.appendChild(el("span", "flag-size", fmtInt(p.contracts) + "× each"));
    top.appendChild(el("span", "flag-prem", fmtPremium(p.premium)));
    top.appendChild(el("span", "flag-lean", lean.label));
    head.appendChild(top);

    // Each leg in its own span, coloured by its own direction like a single
    // order, so the header's lean can be checked against its legs at a glance.
    var sub = el("span", "flag-sub", (open ? "▾ " : "▸ ") + pkgShape(p.legs) + " ·");
    p.legs.forEach(function (l, i) {
      var dir = leanOf(l).dir;
      sub.appendChild(el("span", "flag-legname" + (dir ? " flag-legname-" + dir : ""), legName(l) + (i < p.legs.length - 1 ? "," : "")));
    });
    if (p.legs.some(function (l) { return exceedsOi(l, oi) === true; })) sub.appendChild(oiTag());
    head.appendChild(sub);
    var gone = p.declared - p.legs.length;
    head.title = "One spread: " + p.legs.length + " contracts traded in the same millisecond at the same size" +
      (gone > 0 ? " (" + gone + " more leg" + (gone === 1 ? "" : "s") + " not loaded)" : "") +
      ". Bought = at or near the ask, sold = at or near the bid. " +
      (lean.dir ? "Direction is the spread's net lean from its legs' sides."
        : lean.label === "PACKAGE" ? "No direction: a leg printed at mid, or the legs don't add up to one way."
        : "Calls and puts both " + (lean.label === "LONG VOL" ? "bought" : "sold") + ": a bet on the size of the move, not its direction.") +
      " Click to " + (open ? "hide" : "show") + " the legs.";
    head.addEventListener("click", function () {
      if (openPkgs.has(p.key)) openPkgs.delete(p.key); else openPkgs.add(p.key);
      render();
    });
    wrap.appendChild(head);

    if (open) {
      p.legs.forEach(function (l) {
        var legLean = leanOf(l);
        var leg = el("button", "flag-row flag-leg" + (legLean.dir ? " flag-" + legLean.dir : ""));
        leg.type = "button";
        var lt = el("span", "flag-top");
        lt.appendChild(el("span", "flag-contract", fmtStrike(l.strike) + l.right + expBit(l)));
        lt.appendChild(el("span", "flag-size", "@ " + l.vwap.toFixed(2)));
        lt.appendChild(el("span", "flag-prem", fmtPremium(l.premium)));
        lt.appendChild(el("span", "flag-lean", legLean.label));
        leg.appendChild(lt);
        var sb = spotBit(l);
        var ls = el("span", "flag-sub", sb || "");
        if (exceedsOi(l, oi) === true) ls.appendChild(oiTag());
        if (ls.childNodes.length) leg.appendChild(ls);
        leg.title = sidesTitle(l) + " (against the package's price). Click to find it on the aggressor-flow chart.";
        leg.addEventListener("click", function () { focusOnChart(l); });
        wrap.appendChild(leg);
      });
    }
    return wrap;
  }

  function focusOnChart(f) {
    document.dispatchEvent(new CustomEvent("gex:flow-focus", {
      // `pkg`: a spread leg, which the chart's default "outright only"
      // view leaves out -- it switches to show it.
      detail: { tsMs: f.tsMs, strike: f.strike, right: f.right, pkg: !!f.pkgLegs },
    }));
    var target = document.getElementById("aggFlowCard");
    if (target && target.scrollIntoView) target.scrollIntoView({ behavior: "smooth", block: "center" });
  }

})();
