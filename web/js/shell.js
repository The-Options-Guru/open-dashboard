// The app shell: one tab per module, from /api/modules (server/modules.py),
// then the shell's own Connections, Help and About tabs (js/connections.js,
// js/help.js, js/about.js) at the end. With no connections at all, it opens on
// Connections. On first run the terms come before any of it, until the
// user agrees to them.
//
// The shell knows nothing about any particular module. For each one it makes
// a tab and a panel, puts the module's web/panel.html into the panel, adds its
// styles and runs its scripts in the order module.toml lists them, each after
// the one before has finished, so a module's scripts find their elements and
// each other exactly as they would on a page of their own. Every module loads
// at startup, not when its tab is first opened, so a tab that polls keeps
// its data current while another is on screen.
//
// Modules and the shell talk through DOM events on `document`; the shell's
// are prefixed `od:`:
//
//  - `od:tab-shown` {name, sub}: a tab came on screen, or another of its
//    sub-tabs did (`sub`: the sub-tab's key, absent on a tab without any).
//
// Sub-tabs: a panel splits itself by marking its parts with
// data-subtab="key" (several keys, space-separated, for a part on more than
// one) and naming each key once with data-subtab-title. The shell puts a
// bar of them at the top of the panel (or into a [data-subtab-bar] the
// panel provides), hides the parts of the others (the `hidden` attribute,
// so a script's own check, el.closest("[hidden]"), also sees a part that's
// off screen), sets data-subtab-active="key" on the panel for its CSS, and
// keeps the choice per tab. The address carries it: #flow/orderflow. A
// click on one is a Back and Forward step, as a tab's is.
//
// A tab can refuse to be left: OpenDashboard.guardLeaving(name, fn) has
// fn(title, proceed) asked before any switch away from it (a click, the
// arrow keys, a Help "?", Back or Forward). It returns true to let the
// switch happen, or false to keep the tab on screen and call proceed()
// later to make it (Connections, with changes not saved: js/connections.js).
//
// OpenDashboard.sourceName(id) is how a connection is named on screen: its
// title ("Yahoo Finance (delayed)", not the id "free_delayed"), with the id
// after it when the member gave it their own name; an id no longer connected
// is shown as it is.
//
// A hidden panel has no width, so charts drawn while it was hidden come out
// at the wrong size. Showing a tab therefore also fires a window `resize`:
// a module that redraws on resize needs nothing more.
//
// On a paired phone (server/phone.py, /api/viewer) the page only watches:
// no Connections or About tab, which belong to the computer, and a "View
// only" label. OpenDashboard.phone is true there.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var tabsEl = document.getElementById("tabs");
  var panelsEl = document.getElementById("panels");
  var statusEl = document.getElementById("shellStatus");
  var ACTIVE_KEY = "od:tab";
  var CONNECTIONS = "connections";   // the shell's own tabs, after the modules'
  var HELP = "help";
  var ABOUT = "about";
  var tabs = {};    // name -> {button, panel}
  var subs = {};    // name -> {keys, buttons, parts, active}: a tab's sub-tabs
  var SUB_KEY = "od:sub:";
  var freeTitles = [];   // the free tabs (tier in each module.toml), for the premium notice
  var active = "";
  var guards = {};  // name -> fn(title, proceed): may that tab be left now?
  var phone = false;   // a paired phone watching (server/phone.py)

  // Whether the tab on screen may be left for `name`; when not, its guard
  // keeps `proceed` to switch later.
  function leaving(name, proceed) {
    var guard = guards[active];
    return !guard || guard(tabs[name].button.textContent, proceed);
  }

  function stored() {
    try { return localStorage.getItem(ACTIVE_KEY) || ""; } catch (e) { return ""; }
  }

  function show(name) {
    if (!tabs[name] || name === active) return;
    if (!leaving(name, function () { show(name); })) return;
    active = name;
    Object.keys(tabs).forEach(function (n) {
      var on = n === name;
      tabs[n].button.setAttribute("aria-selected", on ? "true" : "false");
      tabs[n].button.tabIndex = on ? 0 : -1;
      tabs[n].panel.hidden = !on;
    });
    try { localStorage.setItem(ACTIVE_KEY, name); } catch (e) { /* private window */ }
    // Keeping the entry's state: Back and Forward's step (js/history.js).
    if (location.hash !== hashOf(name)) history.replaceState(history.state, "", hashOf(name));
    tabShown(name);
  }

  /** "#flow/orderflow" -> { name: "flow", sub: "orderflow" }. */
  function parseHash() {
    var h = location.hash.slice(1).split("/");
    return { name: h[0] || "", sub: h[1] || "" };
  }
  function hashOf(name) {
    return "#" + name + (subs[name] ? "/" + subs[name].active : "");
  }
  function tabShown(name) {
    var detail = { name: name };
    if (subs[name]) detail.sub = subs[name].active;
    document.dispatchEvent(new CustomEvent("od:tab-shown", { detail: detail }));
    window.dispatchEvent(new Event("resize"));
  }

  // -- Sub-tabs ----------------------------------------------------------------

  function partKeys(part) { return (part.getAttribute("data-subtab") || "").split(/\s+/).filter(Boolean); }

  /** Shows `key` of tab `name`'s sub-tabs; on screen, as a tab coming up. */
  function showSub(name, key) {
    var st = subs[name];
    if (!st || st.keys.indexOf(key) < 0) return;
    var changed = st.active !== key;
    st.active = key;
    st.parts.forEach(function (part) { part.hidden = partKeys(part).indexOf(key) < 0; });
    st.buttons.forEach(function (b) {
      var on = b.getAttribute("data-key") === key;
      b.setAttribute("aria-selected", on ? "true" : "false");
      b.tabIndex = on ? 0 : -1;
    });
    tabs[name].panel.setAttribute("data-subtab-active", key);
    try { localStorage.setItem(SUB_KEY + name, key); } catch (e) { /* private window */ }
    if (name !== active) return;
    if (location.hash !== hashOf(name)) history.replaceState(history.state, "", hashOf(name));
    if (changed) tabShown(name);
  }

  // A sub-tab the user picked: a step for Back and Forward, as a tab is.
  function stepSub(name, key) {
    var st = subs[name];
    if (!st || st.active === key) return;
    window.OpenDashboard.history.mark();
    showSub(name, key);
    window.OpenDashboard.history.push();
  }

  /** The sub-tab bar for a panel that marks its parts, before its scripts run. */
  function setupSubtabs(name, panel) {
    var parts = Array.prototype.slice.call(panel.querySelectorAll("[data-subtab]"));
    if (!parts.length) return;
    var keys = [], titles = {};
    parts.forEach(function (part) {
      var ks = partKeys(part);
      ks.forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
      var t = part.getAttribute("data-subtab-title");
      if (t && ks.length && !titles[ks[0]]) titles[ks[0]] = t;
    });
    var bar = el("div", "subtabs");
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", tabs[name].button.textContent + " sections");
    var buttons = keys.map(function (k) {
      var b = el("button", "subtab", titles[k] || k);
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("data-key", k);
      b.id = "subtab-" + name + "-" + k;
      b.addEventListener("click", function () { stepSub(name, k); });
      bar.appendChild(b);
      return b;
    });
    bar.addEventListener("keydown", function (ev) {
      var i = keys.indexOf(subs[name].active);
      if (ev.key === "ArrowRight") i = (i + 1) % keys.length;
      else if (ev.key === "ArrowLeft") i = (i - 1 + keys.length) % keys.length;
      else return;
      ev.preventDefault();
      ev.stopPropagation();
      stepSub(name, keys[i]);
      buttons[i].focus();
    });
    var slot = panel.querySelector("[data-subtab-bar]");
    if (slot) slot.appendChild(bar);
    else panel.insertBefore(bar, panel.firstChild);
    subs[name] = { keys: keys, buttons: buttons, parts: parts, active: "" };
    var asked = parseHash();
    var kept = "";
    try { kept = localStorage.getItem(SUB_KEY + name) || ""; } catch (e) { /* private window */ }
    showSub(name, asked.name === name && keys.indexOf(asked.sub) >= 0 ? asked.sub
      : keys.indexOf(kept) >= 0 ? kept : keys[0]);
  }

  // A tab the user picked: a step for Back and Forward (js/history.js).
  function step(name) {
    if (!tabs[name] || name === active) return;
    if (!leaving(name, function () { step(name); })) return;
    window.OpenDashboard.history.mark();
    show(name);
    window.OpenDashboard.history.push();
  }

  // What a capability is called when a tab says it's missing; its name
  // with spaces unless that wouldn't tell a member what to connect.
  var CAPABILITY_LABELS = {
    quote_board: "prices for hundreds of stocks at once (tastytrade, Schwab, Tradier or Yahoo Finance)",
  };
  function capabilityLabel(cap) { return CAPABILITY_LABELS[cap] || cap.replace(/_/g, " "); }

  // A panel that can't run says why, instead of the tab silently being empty.
  function notice(panel, title, text) {
    var box = el("div", "module-notice");
    box.appendChild(el("p", "module-notice-title", title));
    box.appendChild(el("p", null, text));
    panel.appendChild(box);
    return box;
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = src;
      s.onload = resolve;
      s.onerror = function () { reject(new Error("couldn't load " + src)); };
      document.body.appendChild(s);
    });
  }

  // -- Premium (server/license.py) -------------------------------------------
  // A member signs in with Discord, once per PC, in their own browser; the
  // browser comes back to /api/license/callback, and this page, polling
  // /api/license meanwhile, reloads with every tab unlocked.

  var license = {};
  var waiting = null;   // the poll while a sign-in is under way

  function postJSON(url) {
    return fetch(url, { method: "POST", cache: "no-store" }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    });
  }

  function waitForUnlock(msg) {
    if (waiting) clearInterval(waiting);
    var began = Date.now();
    waiting = setInterval(function () {
      if (Date.now() - began > 15 * 60 * 1000) {
        clearInterval(waiting);
        waiting = null;
        msg.textContent = "The sign-in took too long. Try again.";
        return;
      }
      getJSON("/api/license").then(function (s) {
        if (s.tier === "premium") location.reload();
      }).catch(function () { /* try again next time */ });
    }, 2000);
  }

  function signIn(button, msg) {
    button.disabled = true;
    msg.textContent = "Opening Discord in your browser…";
    // Opened now, in the click, so the browser doesn't block it as a pop-up
    // (see loginStart in js/connections.js); the app's own window hands new
    // windows to the user's browser.
    var tab = window.pywebview ? null : window.open("about:blank", "_blank");
    postJSON("/api/license/signin")
      .then(function (r) {
        if (tab) { tab.opener = null; tab.location = r.url; }
        else if (window.pywebview && window.pywebview.api) window.pywebview.api.open_url(r.url);
        else window.open(r.url, "_blank", "noopener");
        msg.textContent = "Finish signing in in your browser. This page unlocks by itself.";
        button.disabled = false;
        waitForUnlock(msg);
      })
      .catch(function (e) {
        if (tab) tab.close();
        msg.textContent = "Couldn't start signing in: " + e.message;
        button.disabled = false;
      });
  }

  function freeText() {
    var n = freeTitles.length;
    if (!n) return "";
    var names = n === 1 ? freeTitles[0]
      : freeTitles.slice(0, -1).join(", ") + " and " + freeTitles[n - 1];
    return "The " + names + (n === 1 ? " tab is" : " tabs are") + " free. ";
  }

  function premiumNotice(m, panel) {
    var text = {
      newer_version: "This computer was unlocked before this version came out. " +
        "Members sign in again to unlock it.",
      other_pc: "The unlock saved here was made for another computer. Members sign in on each computer they use.",
      expired: "The app rechecks your membership with Discord every week or so, and hasn't been able to lately. " +
        "Connect to the internet and it unlocks again by itself, or sign in again.",
      not_member: "Your Discord account no longer has a member role, so Premium has ended on this computer. " +
        "If you've rejoined, sign in again.",
      not_in_server: "Your Discord account isn't in the server any more, so Premium has ended on this computer.",
    }[license.source] || freeText() + m.title + " and the other tabs come with Premium" +
      (license.signIn ? ", for members of the Discord: sign in once on this computer to unlock them." : ".");
    var box = notice(panel, m.title + " is part of Premium", text);
    var q = el("button", "help-q", "?");   // the Help tab's "Premium and Discord" (js/help.js)
    q.type = "button";
    q.title = "How unlocking works (Help)";
    q.setAttribute("aria-label", "Help");
    q.setAttribute("data-help", "help-premium-and-discord");
    box.firstChild.appendChild(q);
    if (!license.signIn) return;
    var go = el("button", "od-button", "Sign in with Discord");
    go.type = "button";
    var msg = el("p", "hint");
    go.addEventListener("click", function () { signIn(go, msg); });
    box.appendChild(go);
    box.appendChild(msg);
  }

  function loadModule(m, panel) {
    if (m.error) {
      notice(panel, m.title + " couldn't load", m.error);
      return Promise.resolve();
    }
    // Premium, on a free copy: its routes would answer 402 (server/license.py).
    if (m.locked) {
      premiumNotice(m, panel);
      return Promise.resolve();
    }
    if (m.missing.length) {
      var box = notice(panel, "Connect a data provider",
        m.title + " needs a connection that provides " +
        m.missing.map(capabilityLabel).join(" and ") + ".");
      var go = el("button", "od-button", "Open Connections");
      go.type = "button";
      go.addEventListener("click", function () { step(CONNECTIONS); });
      box.appendChild(go);
      return Promise.resolve();
    }
    var base = "/m/" + m.name + "/";
    (m.styles || []).forEach(function (f) {
      var link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = base + f;
      document.head.appendChild(link);
    });
    var html = m.panel
      ? fetch(base + "panel.html", { cache: "no-store" }).then(function (r) {
          if (!r.ok) throw new Error("couldn't load panel.html (HTTP " + r.status + ")");
          return r.text();
        })
      : Promise.resolve("");
    return html
      .then(function (text) {
        panel.innerHTML = text;
        setupSubtabs(m.name, panel);
        return (m.scripts || []).reduce(function (chain, f) {
          return chain.then(function () { return loadScript(base + f); });
        }, Promise.resolve());
      })
      .catch(function (err) {
        notice(panel, m.title + " couldn't load", err.message);
      });
  }

  function build(modules, connected) {
    statusEl.remove();
    freeTitles = modules.filter(function (m) { return m.tier === "free"; })
      .map(function (m) { return m.title; });
    if (!modules.length) {
      notice(panelsEl, "No modules installed", "Each tab is a folder in modules/.");
    }
    var all = modules.concat(phone ? [{ name: HELP, title: "Help", shell: true }]
                             : [{ name: CONNECTIONS, title: "Connections", shell: true },
                                { name: HELP, title: "Help", shell: true },
                                { name: ABOUT, title: "About", shell: true }]);
    all.forEach(function (m) {
      var button = el("button", "tab" + (m.shell ? " tab-shell" : ""), m.title);
      button.type = "button";
      button.id = "tab-" + m.name;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", "panel-" + m.name);
      button.addEventListener("click", function () { step(m.name); });
      tabsEl.appendChild(button);

      var panel = el("section", "module-panel");
      panel.id = "panel-" + m.name;
      panel.hidden = true;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", button.id);
      panelsEl.appendChild(panel);
      tabs[m.name] = { button: button, panel: panel };
    });

    // Arrow keys move between tabs, as in any tab bar.
    tabsEl.addEventListener("keydown", function (ev) {
      var names = all.map(function (m) { return m.name; });
      var i = names.indexOf(active);
      if (ev.key === "ArrowRight") i = (i + 1) % names.length;
      else if (ev.key === "ArrowLeft") i = (i - 1 + names.length) % names.length;
      else return;
      ev.preventDefault();
      step(names[i]);
      tabs[active].button.focus();   // still the same tab when it may not be left
    });

    var wanted = parseHash().name;
    show(tabs[wanted] ? wanted : !connected ? CONNECTIONS : tabs[stored()] ? stored() : all[0].name);
    window.OpenDashboard.history.setShell({ active: function () { return active; }, show: show });
    // Each tab's sub-tab, kept with the rest of a Back and Forward step.
    window.OpenDashboard.history.register("od-subtabs", {
      save: function () {
        var out = {};
        Object.keys(subs).forEach(function (n) { out[n] = subs[n].active; });
        return out;
      },
      restore: function (state) {
        Object.keys(state || {}).forEach(function (n) { showSub(n, state[n]); });
      },
    });
    // A step to another tab, as a click on it would be (a Help "?": js/help.js).
    window.OpenDashboard.showTab = step;
    window.OpenDashboard.guardLeaving = function (name, fn) { guards[name] = fn; };
    if (!phone) window.ODConnections.mount(tabs[CONNECTIONS].panel);
    window.ODHelp.mount(tabs[HELP].panel);
    if (!phone) window.ODAbout.mount(tabs[ABOUT].panel);

    // One module at a time, in tab order: a module's scripts may expect the
    // ones before them to have run, and this keeps that true across modules.
    modules.reduce(function (chain, m) {
      return chain.then(function () { return loadModule(m, tabs[m.name].panel); });
    }, Promise.resolve());
  }

  window.addEventListener("hashchange", function () {
    var h = parseHash();
    show(h.name);
    if (h.sub) showSub(h.name, h.sub);
  });

  function getJSON(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  Promise.all([getJSON("/api/modules"), getJSON("/api/connections"), getJSON("/api/about"),
               getJSON("/api/license"), getJSON("/api/viewer").catch(function () { return {}; })])
    .then(function (got) {
      license = got[3];
      phone = got[4].phone === true;
      window.OpenDashboard.phone = phone;
      if (phone) {
        document.body.classList.add("phone-viewer");
        var chip = el("span", "view-only", "View only");
        chip.title = "Watching from a phone: changes are made on the computer";
        document.querySelector(".shell-header h1").appendChild(chip);
      }
      var named = {};
      got[1].connections.forEach(function (c) {
        named[c.id] = c.id === c.connector ? c.title : c.title + " (" + c.id + ")";
      });
      window.OpenDashboard.sourceName = function (id) { return named[id] || id; };
      function start() { build(got[0], phone || got[1].connections.length > 0); }
      if (got[2].acknowledged) return start();
      if (phone) {
        statusEl.textContent = "Agree to the terms in Open Dashboard on your computer first, then reload.";
        return;
      }
      // Only the terms until they're agreed to: no tabs, no selection bar.
      statusEl.remove();
      document.body.classList.add("first-run");
      return window.ODAbout.gate(panelsEl, got[2]).then(function () {
        document.body.classList.remove("first-run");
        start();
      });
    })
    .catch(function (err) {
      statusEl.textContent = "Couldn't reach the Open Dashboard server (" + err.message + ").";
    });
})();
