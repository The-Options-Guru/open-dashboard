// The support line: one quiet strip at the foot of the page saying the app
// is free and how to support it, when the project has a place for that
// (server/about.py SUPPORT_URL). It shows at most once every HIDE_DAYS on
// this computer: the wait starts when it appears, and "Not now" or the
// support link puts it away until then. Supporters (signed in with Discord
// and holding a Patreon role: the license token's `supporter`,
// server/license.py) and phones watching never see it. The About tab has the same link for good.
(function () {
  "use strict";
  var KEY = "od:support-hidden-until";
  var HIDE_DAYS = 7;

  function hiddenUntil() {
    try { return Number(localStorage.getItem(KEY)) || 0; } catch (e) { return 0; }
  }

  function snooze() {
    try { localStorage.setItem(KEY, String(Date.now() + HIDE_DAYS * 86400000)); } catch (e) { /* shown next time */ }
  }

  function json(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); });
  }

  function show(url) {
    var strip = document.createElement("div");
    strip.className = "support-strip";
    strip.setAttribute("role", "note");
    var text = document.createElement("span");
    text.textContent = "Open Dashboard is free and open source, built by one person. If it helps you, " +
      "consider supporting it.";
    var link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener";
    link.className = "od-button od-primary";
    link.textContent = "Support the project";
    link.addEventListener("click", function () { strip.remove(); });
    var later = document.createElement("button");
    later.type = "button";
    later.className = "od-button";
    later.textContent = "Not now";
    later.addEventListener("click", function () { strip.remove(); });
    strip.appendChild(text);
    strip.appendChild(link);
    strip.appendChild(later);
    document.body.appendChild(strip);
    snooze();   // seen: not again for HIDE_DAYS, whatever is clicked
  }

  if (Date.now() < hiddenUntil()) return;
  Promise.all([json("/api/about"), json("/api/license"), json("/api/viewer")]).then(function (got) {
    var about = got[0], lic = got[1], viewer = got[2];
    if (!about.support || viewer.phone || lic.supporter) return;
    show(about.support);
  }).catch(function () { /* a phone, or the app closing: no strip */ });
})();
