// Helpers every script shares, as OpenDashboard.util. Loaded before anything
// else (index.html), so the shell's own scripts and the modules' can alias
// what they use:  var el = OpenDashboard.util.el;
//
// Only what more than one script had its own copy of goes here, and only
// when the copies agreed. A module may still keep a helper of its own when it
// wants something different (the Flow tab's shorter fmtCompact, say).
(function () {
  "use strict";

  var OD = window.OpenDashboard = window.OpenDashboard || {};

  // An element with a class and text content (never HTML: text is text).
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function svgEl(tag, attrs) {
    var e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }

  // GET a route's JSON; a failure's message is the route's error text.
  // `capability` on the error names the capability a 503 wants connected.
  function getJSON(url) {
    return fetch(url).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) {
          var err = new Error(body.error || body.detail || "HTTP " + r.status);
          err.capability = body.capability;
          throw err;
        }
        return body;
      });
    });
  }

  // 1234567 -> "1.23M". opts: forceSign, prefix ("$"), decimals (below 1K).
  function fmtCompact(n, opts) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    opts = opts || {};
    var abs = Math.abs(n);
    var sign = n < 0 ? "-" : (opts.forceSign ? "+" : "");
    var formatted;
    if (abs >= 1e9) formatted = (abs / 1e9).toFixed(2) + "B";
    else if (abs >= 1e6) formatted = (abs / 1e6).toFixed(2) + "M";
    else if (abs >= 1e3) formatted = (abs / 1e3).toFixed(1) + "K";
    else formatted = abs.toFixed(opts.decimals !== undefined ? opts.decimals : 0);
    return sign + (opts.prefix || "") + formatted;
  }

  // A moment in Eastern time: "09:31", and its date, "2026-11-10". Every
  // clock time the dashboard prints is ET, the zone market hours, expirations
  // and the stored session date are all in, so a label lines up against the
  // bell without arithmetic. Intl with an explicit timeZone handles EST/EDT;
  // slicing an ISO string or toLocaleTimeString() in the browser's own zone
  // is the bug that once had every row reading four hours ahead.
  function etClock(ms) {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
    }).format(new Date(ms));
  }
  function etDate(ms) {
    return new Date(ms).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
  }

  // A session or expiration date, "2026-11-10", as "Tue 11/10".
  function sessionLabel(d) {
    var dt = new Date(d + "T12:00:00Z");
    return dt.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short" }) + " " +
      dt.toLocaleDateString("en-US", { timeZone: "UTC", month: "numeric", day: "numeric" });
  }

  // Which of a symbol's listed expirations (sorted dates) the selection
  // shows: `keep` when it is listed and not over, else today's, else the
  // nearest still to come; the last one when every one is past. Never the
  // first listed as such: a vendor goes on listing yesterday's for hours,
  // and a stock with none today (NVDA on a Thursday) was put on the expired
  // one, where every refresh then failed (2026-11-12).
  function pickExpiration(expirations, keep, today) {
    if (keep && keep >= today && expirations.indexOf(keep) >= 0) return keep;
    for (var i = 0; i < expirations.length; i++) {
      if (expirations[i] >= today) return expirations[i];
    }
    return expirations.length ? expirations[expirations.length - 1] : "";
  }

  OD.util = {
    el: el, svgEl: svgEl, getJSON: getJSON, fmtCompact: fmtCompact,
    etClock: etClock, etDate: etDate, sessionLabel: sessionLabel,
    pickExpiration: pickExpiration,
  };
})();
