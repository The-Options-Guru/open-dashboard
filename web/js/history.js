// Back and Forward: the header's buttons, Alt+Left and Alt+Right, and the
// browser's own (a mouse's back button too) step through what was on
// screen: the tab, the selection (symbol, root, expiration), how far the
// page was scrolled, and whatever a tab keeps of its own view.
//
// Each step is a real history entry (pushState), so the browser's back
// button agrees with the header's. A step is recorded around something the
// user did: mark() just before it, to bring the entry being left up to date
// (where its lists were scrolled, say), and push() just after, for the new
// view. Refreshes, the morning roll to the new 0DTE and restoring a step are
// never steps of their own.
//
// A tab with a view of its own worth going back to registers it:
//
//     OpenDashboard.history.register("insiders", {
//       save: function () { return {...} },     // JSON-able, what's on screen
//       restore: function (state) { ... },      // put it back
//     });
//
// and calls mark()/push() around its own steps (a click that changes the
// view). Loaded before js/selection.js and js/shell.js, which use it.

(function () {
  "use strict";

  var OD = window.OpenDashboard = window.OpenDashboard || {};
  var providers = {};
  var shell = null;          // {active(), show(name)}, from js/shell.js
  var started = false;       // the tabs are up
  var restoring = false;
  var index = 0;             // this entry's place in the app's history
  var top = 0;               // the newest entry's
  var backButton = document.getElementById("historyBack");
  var forwardButton = document.getElementById("historyForward");

  function capture() {
    var s = { od: 1, i: index, tab: shell ? shell.active() : null,
              sel: OD.selection ? OD.selection() : null, y: window.scrollY, tabs: {} };
    Object.keys(providers).forEach(function (name) {
      try { s.tabs[name] = providers[name].save(); } catch (e) { /* that tab is left as it is */ }
    });
    return s;
  }

  // The tab, and its sub-tab when it has them (#flow/orderflow).
  function url(s) {
    if (!s.tab) return location.href;
    var sub = s.tabs && s.tabs["od-subtabs"] && s.tabs["od-subtabs"][s.tab];
    return "#" + s.tab + (sub ? "/" + sub : "");
  }

  // The same view, scroll aside: a step that changed nothing isn't one.
  function same(a, b) {
    if (!a || !b) return false;
    return JSON.stringify([a.tab, a.sel, a.tabs]) === JSON.stringify([b.tab, b.sel, b.tabs]);
  }

  function paint() {
    if (backButton) backButton.disabled = !started || index <= 0;
    if (forwardButton) forwardButton.disabled = !started || index >= top;
  }

  function mark() {
    if (!started || restoring) return;
    history.replaceState(capture(), "", location.href);
  }

  function push() {
    if (!started || restoring) return;
    var s = capture();
    if (same(history.state, s)) {
      history.replaceState(s, "", url(s));
      return;
    }
    index += 1;
    top = index;
    s.i = index;
    history.pushState(s, "", url(s));
    paint();
  }

  function start() {
    if (started || !shell) return;
    started = true;
    // A reload keeps its place, though not what was ahead of it.
    var was = history.state;
    index = top = was && was.od ? was.i : 0;
    var s = capture();
    s.i = index;
    history.replaceState(s, "", url(s));
    paint();
  }

  function scrollTo(y) {
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { window.scrollTo(0, y || 0); });
    });
  }

  window.addEventListener("popstate", function (ev) {
    var s = ev.state;
    if (!s || !s.od || !started) return;
    restoring = true;
    index = s.i;
    if (index > top) top = index;
    paint();
    if (s.tab && shell) shell.show(s.tab);
    Object.keys(s.tabs || {}).forEach(function (name) {
      if (!providers[name]) return;
      try { providers[name].restore(s.tabs[name]); } catch (e) { /* left as it is */ }
    });
    var done = function () { restoring = false; scrollTo(s.y); };
    var cur = OD.selection ? OD.selection() : null;
    if (s.sel && cur && OD.restoreSelection && JSON.stringify(s.sel) !== JSON.stringify(cur)) {
      OD.restoreSelection(s.sel).then(done, done);
    } else {
      done();
    }
  });

  function back() { if (started && index > 0) history.back(); }
  function forward() { if (started && index < top) history.forward(); }

  if (backButton) backButton.addEventListener("click", back);
  if (forwardButton) forwardButton.addEventListener("click", forward);
  // Alt+Left / Alt+Right, kept from the browser's own so a first step back
  // never leaves the dashboard.
  document.addEventListener("keydown", function (ev) {
    if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
    if (ev.key === "ArrowLeft") { ev.preventDefault(); back(); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); forward(); }
  });
  // The first selection arrives after the tabs: the entry it lands on has none yet.
  document.addEventListener("od:selection", function () {
    if (started && !restoring && history.state && history.state.od && !history.state.sel) mark();
  });
  paint();

  OD.history = {
    register: function (name, provider) { providers[name] = provider; },
    mark: mark,
    push: push,
    restoring: function () { return restoring; },
    // js/shell.js: which tab is on screen, and how to show one.
    setShell: function (s) { shell = s; start(); },
  };
})();
