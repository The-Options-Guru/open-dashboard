// The Connections tab: add, test and remove data connections, and choose
// which one serves each kind of data. Part of the shell, not a module
// (js/shell.js draws its tab last); the routes are server/connections_api.py.
//
// Changes are made here first and sent together with Save, as on the
// Recorder tab. Keys only ever travel one way: a key field starts empty,
// whatever the user types is sent with Save or Test, and an empty one means
// "keep the key already saved". The server answers only whether a key is set.
//
// A vendor that wants a browser login (Schwab) gets a Log in button instead:
// its login page opens in a new tab, and the address the browser lands on
// afterwards is pasted back here. The server trades it for the login and
// keeps that itself; the page only hears when it runs out.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  // What each choice is called, in the order shown, and what it feeds: named
  // for where members see it, not for the kind of data (user, 2026-12-10).
  var CAP_LABELS = {
    quotes: "Current price", bars: "Chart candles", option_chains: "Option chains",
    trade_stream: "Recorder (options)", stock_stream: "Recorder (stock trades)",
    futures_stream: "Recorder (futures)",
    quote_board: "Market map prices", insider_trades: "Insider trades", news: "News",
    earnings_calendar: "Earnings calendar", company_profiles: "Company profiles",
    economic_calendar: "Economic calendar", event_odds: "Event odds", llm: "AI model",
  };
  var USED_BY = {
    quotes: "The stock's price on GEX, Exposure, Chain and Insiders.",
    bars: "Candles on the Chart tab and the GEX tab's price chart.",
    option_chains: "GEX, Exposure, Chain, and the Flow tab's Volume card.",
    trade_stream: "Records every option trade of your recorded stocks: the Flow tab's options flow " +
      "and large orders. Reads its own option chains to know which contracts to record.",
    stock_stream: "Records the stocks' own trades: the Flow tab's footprint, delta, range bars and " +
      "large prints. Unless you pick one, the same as Recorder (options), which then records both.",
    futures_stream: "Records the futures (/ES) and their options for the Flow tab. Unless you " +
      "pick one, the same as Recorder (options) when it can.",
    quote_board: "Prices for hundreds of stocks at once, for the Map tab.",
    insider_trades: "The Insiders tab.",
    news: "The News tab, and the news the AI reads.",
    earnings_calendar: "Earnings dates on the News tab.",
    company_profiles: "Market caps on the News tab.",
    economic_calendar: "The News tab's economic calendar, and the AI.",
    event_odds: "The Odds tab, and the odds the AI reads.",
    llm: "The AI tab, the Ask AI boxes and the Chart's indicator writer.",
  };

  var panel = null;
  var data = null;      // the last /api/connections/setup answer
  var list = [];        // the connections as edited here
  var caps = {};        // capability -> connection id, as chosen here
  var message = { text: "", error: false };
  var busy = false;
  // A switch to another tab held back by unsaved changes (shell.js
  // guardLeaving): {title, proceed}, until Save or Undo lets it through.
  var leaving = null;

  function button(text, cls, onclick) {
    var b = el("button", "od-button" + (cls ? " " + cls : ""), text);
    b.type = "button";
    b.addEventListener("click", onclick);
    return b;
  }

  function capLabel(cap) { return CAP_LABELS[cap] || cap.replace(/_/g, " "); }
  function vendor(name) { return data.connectors.filter(function (c) { return c.name === name; })[0]; }
  // A connection as members read it: its title ("Yahoo Finance (delayed)",
  // not "free_delayed"), with the name after it when they gave it their own.
  function named(c) {
    var title = vendor(c.connector).title;
    return c.id === c.connector ? title : title + " (" + c.id + ")";
  }

  // What one connection offers with its settings: a switch field set to 0
  // turns its capability off (connectors/base.py, Connector.switches).
  function offers(c) {
    var v = vendor(c.connector);
    if (!v.here) return [];   // runs on another system only: not used here
    return v.capabilities.filter(function (cap) {
      var key = (v.switches || {})[cap];
      if (!key) return true;
      var f = v.fields.filter(function (f) { return f.key === key; })[0];
      var value = String(c.values[key] || (f && f.default) || "").trim();
      return value !== "" && value !== "0";
    });
  }

  function api(method, url, body) {
    return fetch(url, {
      method: method, cache: "no-store",
      headers: body ? { "content-type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    });
  }

  // -- state ---------------------------------------------------------------

  function fromServer(setup) {
    data = setup;
    list = setup.connections.map(function (c) {
      return { id: c.id, connector: c.connector, values: Object.assign({}, c.values),
               keys: c.keys, newKeys: {}, live: c.live, isNew: false, editing: false, test: null,
               login: c.login, loggingIn: null };
    });
    caps = Object.assign({}, setup.capabilities);
  }

  function payload(c) {
    var values = Object.assign({}, c.values);
    Object.keys(c.newKeys).forEach(function (k) { if (c.newKeys[k]) values[k] = c.newKeys[k]; });
    return { id: c.id, connector: c.connector, values: values };
  }

  function snapshot() {
    return JSON.stringify({ c: list.map(payload), caps: caps });
  }
  var saved = "";

  function dirty() { return snapshot() !== saved; }

  function offering(cap) {
    // A second choice comes after the rest, as the server routes it (connectors/__init__.py).
    var second = function (c) { return (vendor(c.connector).second_choice || []).indexOf(cap) >= 0; };
    var able = list.filter(function (c) { return offers(c).indexOf(cap) >= 0; });
    return able.filter(function (c) { return !second(c); }).concat(able.filter(second));
  }

  function unusedId(name) {
    var ids = list.map(function (c) { return c.id; });
    if (ids.indexOf(name) < 0) return name;
    for (var i = 2; ; i++) if (ids.indexOf(name + "-" + i) < 0) return name + "-" + i;
  }

  // -- drawing -------------------------------------------------------------

  function keyHint(c, f) {
    var state = c.keys[f.key];
    if (state === "environment") return "set by an environment variable, which wins";
    if (state === "saved") return "saved; leave empty to keep it";
    return "";
  }

  function fieldRow(c, f) {
    var row = el("div", "conn-field");
    var id = "conn-" + c.id + "-" + f.key;
    var label = el("label", null, f.label);
    label.htmlFor = id;
    var input = el("input");
    input.id = id;
    input.autocomplete = "off";
    input.spellcheck = false;
    if (f.secret) {
      // Masked text, not type="password": a password field makes the
      // browser offer to save it as a login (with whatever box is nearby
      // as the username), and an API key has no business in there.
      input.type = "text";
      input.className = "conn-secret";
      input.setAttribute("data-lpignore", "true");     // password-manager extensions
      input.setAttribute("data-1p-ignore", "true");
      input.value = c.newKeys[f.key] || "";
      input.placeholder = keyHint(c, f) || "required";
      input.addEventListener("input", function () { c.newKeys[f.key] = input.value; c.test = null; refreshBar(); });
    } else {
      input.type = "text";
      input.value = c.values[f.key] != null ? c.values[f.key] : "";
      input.placeholder = f.default || "";
      input.addEventListener("input", function () {
        if (input.value) c.values[f.key] = input.value; else delete c.values[f.key];
        c.test = null;
        refreshBar();
      });
    }
    row.appendChild(label);
    row.appendChild(input);
    return row;
  }

  var DAY = 24 * 3600 * 1000;

  function loginText(c, v) {
    var at = c.login && c.login.expires ? new Date(c.login.expires * 1000) : null;
    if (!at) return { text: "Not logged in to " + v.title + " yet.", cls: "error" };
    var left = at.getTime() - Date.now();
    var when = at.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric",
                                               hour: "numeric", minute: "2-digit" });
    if (left <= 0) return { text: "Login ran out " + when + ": log in again.", cls: "error" };
    var days = Math.floor(left / DAY), hours = Math.floor((left % DAY) / 3600000);
    var inText = days ? days + (days === 1 ? " day " : " days ") + hours + " h" : hours + " h";
    return { text: "Logged in. Runs out " + when + " (in " + inText + ").",
             cls: left < DAY ? "error" : "ok" };
  }

  function loginRow(c, v) {
    var box = el("div", "conn-login");
    if (c.isNew) {
      box.appendChild(el("p", "conn-test", "Save, then log in to " + v.title + "."));
      return box;
    }
    var status = loginText(c, v);
    var line = el("div", "conn-login-line");
    line.appendChild(el("span", "conn-test " + status.cls, status.text));
    line.appendChild(button(c.login && c.login.expires ? "Log in again" : "Log in to " + v.title,
                            "", function () { loginStart(c); }));
    box.appendChild(line);

    var step = c.loggingIn;
    if (step) {
      var help = el("p", "chart-note conn-login-help");
      help.textContent = "Approve on " + v.title + "'s page that just opened. Your browser then " +
        "lands on a page that won't load (" + (c.values.callback_url || "https://127.0.0.1") +
        "/?code=…). That's expected: copy the whole address from the address bar and paste it " +
        "here straight away. The code in it only works for about 30 seconds.";
      box.appendChild(help);
      var row = el("div", "conn-field");
      var id = "conn-" + c.id + "-address";
      var label = el("label", null, "Address it landed on");
      label.htmlFor = id;
      var input = el("input");
      input.id = id;
      input.type = "text";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.placeholder = "https://127.0.0.1/?code=…";
      input.value = step.address || "";
      input.addEventListener("input", function () { step.address = input.value; });
      // A paste is the whole address: send it at once, the code doesn't keep.
      input.addEventListener("paste", function () {
        setTimeout(function () { step.address = input.value; if (/code=/.test(input.value)) loginFinish(c); }, 0);
      });
      row.appendChild(label);
      row.appendChild(input);
      box.appendChild(row);
      var actions = el("div", "conn-login-line");
      actions.appendChild(button("Finish login", "od-primary", function () { loginFinish(c); }));
      actions.appendChild(button("Cancel", "", function () { c.loggingIn = null; draw(); }));
      if (step.text) actions.appendChild(el("span", "conn-test " + (step.error ? "error" : ""), step.text));
      box.appendChild(actions);
    }
    return box;
  }

  function card(c) {
    var v = vendor(c.connector);
    var box = el("div", "chart-card conn-card");

    var head = el("div", "conn-head");
    var title = el("div", "conn-title");
    title.appendChild(el("span", "conn-dot" + (c.live ? " on" : ""), ""));
    title.appendChild(el("strong", null, v.title));
    if (c.id !== c.connector || c.isNew) title.appendChild(el("span", "conn-id", c.id));
    head.appendChild(title);
    var actions = el("div", "conn-actions");
    actions.appendChild(button("Test", "", function () { test(c); }));
    actions.appendChild(button(c.editing ? "Done" : "Edit", "", function () { c.editing = !c.editing; draw(); }));
    actions.appendChild(button("Remove", "conn-remove", function () {
      list.splice(list.indexOf(c), 1);
      Object.keys(caps).forEach(function (k) { if (caps[k] === c.id) delete caps[k]; });
      draw();
    }));
    head.appendChild(actions);
    box.appendChild(head);

    if (!v.here) {
      box.appendChild(el("p", "conn-test", v.platforms + ": kept for when these settings are used there, " +
                                          "but not used on this computer."));
    }
    var chips = el("div", "conn-chips");
    offers(c).forEach(function (cap) { chips.appendChild(el("span", "conn-chip", capLabel(cap))); });
    box.appendChild(chips);
    if (v.login) box.appendChild(loginRow(c, v));

    if (c.editing) {
      var form = el("div", "conn-form");
      if (c.isNew) {
        var nameRow = el("div", "conn-field");
        var nameLabel = el("label", null, "Name");
        var nameInput = el("input");
        nameInput.id = "conn-name-" + list.indexOf(c);
        nameLabel.htmlFor = nameInput.id;
        nameInput.value = c.id;
        nameInput.spellcheck = false;
        nameInput.addEventListener("change", function () {
          var old = c.id;
          c.id = nameInput.value.trim().toLowerCase();
          Object.keys(caps).forEach(function (k) { if (caps[k] === old) caps[k] = c.id; });
          draw();
        });
        nameRow.appendChild(nameLabel);
        nameRow.appendChild(nameInput);
        form.appendChild(nameRow);
      }
      v.fields.forEach(function (f) { form.appendChild(fieldRow(c, f)); });
      box.appendChild(form);
    }

    if (c.test) {
      box.appendChild(el("p", "conn-test " + (c.test.ok ? "ok" : c.test.ok === false ? "error" : ""),
                         c.test.text));
    } else if (c.isNew && !c.editing) {
      box.appendChild(el("p", "conn-test", "Not saved yet."));
    }

    (v.notes || []).forEach(function (n) { box.appendChild(el("p", "chart-note", n)); });
    return box;
  }

  function routing() {
    var box = el("div", "chart-card");
    var all = {};
    list.forEach(function (c) { offers(c).forEach(function (cap) { all[cap] = true; }); });
    var names = Object.keys(CAP_LABELS).filter(function (k) { return all[k]; })
      .concat(Object.keys(all).filter(function (k) { return !CAP_LABELS[k]; }));
    if (!names.length) {
      box.appendChild(el("p", "conn-empty", "Nothing yet: add a connection above."));
      return box;
    }
    var table = el("table", "conn-table");
    names.forEach(function (cap) {
      var tr = el("tr");
      var name = el("td", null, capLabel(cap));
      if (USED_BY[cap]) {
        name.appendChild(el("br"));
        name.appendChild(el("span", "conn-used", USED_BY[cap]));
      }
      tr.appendChild(name);
      var td = el("td");
      var who = offering(cap);
      if (who.length < 2) {
        td.textContent = named(who[0]);
      } else {
        var sel = el("select");
        sel.setAttribute("aria-label", capLabel(cap) + " from");
        var auto = el("option", null, cap === "futures_stream" ? "Same as Recorder (options) when it can"
          : cap === "stock_stream" ? "Same as Recorder (options)"
          : "First that offers it (" + named(who[0]) + ")");
        auto.value = "";
        sel.appendChild(auto);
        who.forEach(function (c) {
          var o = el("option", null, named(c));
          o.value = c.id;
          sel.appendChild(o);
        });
        sel.value = caps[cap] || "";
        sel.addEventListener("change", function () {
          if (sel.value) caps[cap] = sel.value; else delete caps[cap];
          refreshBar();
        });
        td.appendChild(sel);
      }
      tr.appendChild(td);
      table.appendChild(tr);
    });
    box.appendChild(table);
    return box;
  }

  // Save and Undo appear twice (under Add, and under Who provides what), with
  // the message under each.
  var barButtons = [], msgEls = [];

  function refreshBar() {
    barButtons.forEach(function (b) { b.disabled = busy || !dirty(); });
    msgEls.forEach(function (m) {
      m.textContent = message.text;
      m.className = "conn-message" + (message.error ? " error" : "");
    });
  }

  // Save, then Undo changes, at the end of `row`, and the message under it.
  function saveButtons(row) {
    var saveBtn = button("Save", "od-primary", save);
    var undoBtn = button("Undo changes", "", undo);
    row.appendChild(saveBtn);
    row.appendChild(undoBtn);
    barButtons.push(saveBtn, undoBtn);
    panel.appendChild(row);
    var msg = el("p", "conn-message");
    msgEls.push(msg);
    panel.appendChild(msg);
  }

  function draw() {
    panel.textContent = "";
    barButtons = [];
    msgEls = [];
    var title = el("h2", "section-title");
    title.appendChild(el("span", null, "Connections"));
    title.appendChild(el("span", "hint", "Your own accounts with data providers"));
    panel.appendChild(title);

    if (leaving) {
      // A member who pressed Test but not Save went on to find every tab
      // empty: changes are saved or undone before the tab is left.
      var hold = el("div", "module-notice conn-leaving");
      hold.appendChild(el("p", "module-notice-title", "Your changes aren't saved"));
      hold.appendChild(el("p", null, "Save them, or undo them, before going to " + leaving.title +
        ". Testing a connection doesn't save it."));
      var holdRow = el("div", "conn-actions");
      holdRow.appendChild(button("Save and continue", "od-primary", save));
      holdRow.appendChild(button("Undo changes and continue", "", undo));
      holdRow.appendChild(button("Stay here", "", function () { leaving = null; draw(); }));
      hold.appendChild(holdRow);
      panel.appendChild(hold);
    }

    if (data.problem) {
      var p = el("div", "module-notice conn-problem");
      p.appendChild(el("p", "module-notice-title", "A connection couldn't start"));
      p.appendChild(el("p", null, data.problem));
      panel.appendChild(p);
    }
    if (!data.saved && data.connections.length) {
      var from = el("div", "module-notice conn-from");
      from.appendChild(el("p", null, "These come from " + data.settingsFile + ". Saving here copies " +
        "them into the app, keys included, and from then on this list is the one used; the " +
        "connections in that file are no longer read, and you can delete the keys from it."));
      panel.appendChild(from);
    }

    if (!list.length) {
      var none = el("div", "module-notice");
      none.appendChild(el("p", "module-notice-title", "No connections yet"));
      none.appendChild(el("p", null, "Add an account you have with a data provider below. " +
        "The tabs need one before they can show anything."));
      panel.appendChild(none);
    }
    list.forEach(function (c) { panel.appendChild(card(c)); });

    var add = el("div", "filter-row conn-add");
    var field = el("div", "field");
    var lab = el("label", null, "Add");
    var sel = el("select");
    sel.id = "connAddVendor";
    lab.htmlFor = sel.id;
    data.connectors.forEach(function (v) {
      if (!v.here) return;
      var o = el("option", null, v.title);
      o.value = v.name;
      sel.appendChild(o);
    });
    field.appendChild(lab);
    field.appendChild(sel);
    add.appendChild(field);
    add.appendChild(button("Add connection", "", function () {
      var v = vendor(sel.value);
      list.push({ id: unusedId(v.name), connector: v.name, values: {}, keys: {}, newKeys: {},
                  live: false, isNew: true, editing: true, test: null });
      draw();
    }));
    // Save beside Add, where it's seen: a member added Yahoo and never found
    // a Save at the foot of the page, so nothing was kept.
    saveButtons(add);

    var routeTitle = el("h2", "section-title");
    routeTitle.style.marginTop = "24px";
    routeTitle.appendChild(el("span", null, "Who provides what"));
    routeTitle.appendChild(el("span", "hint", "When two connections offer the same data, pick one"));
    panel.appendChild(routeTitle);
    panel.appendChild(routing());
    var bar = el("div", "filter-row conn-bar");
    bar.appendChild(el("div", "spacer"));
    saveButtons(bar);

    panel.appendChild(el("p", "chart-note",
      "Providers limit how much a key may ask for, and can cut off one that keeps going past " +
      "it. Open Dashboard asks only for what's on screen and what you chose to record, keeps " +
      "answers for a while so looking again doesn't ask again, and stops asking for a while " +
      "when a provider says it's had too many requests. Other apps or scripts using the same " +
      "key count against the same limits."));
    panel.appendChild(el("p", "chart-note",
      "Keys are kept in the system's key store (Credential Manager on Windows, Keychain on a Mac), " +
      "named OpenDashboard/<name>/<field>, never in a file, and this page never shows them " +
      "again. The rest is in connections.json in your Open Dashboard folder. Nothing here " +
      "leaves this computer except the calls to the providers themselves."));
    refreshBar();
  }

  // -- actions -------------------------------------------------------------

  function test(c) {
    c.test = { ok: null, text: "Testing…" };
    draw();
    api("POST", "/api/connections/test", payload(c))
      .then(function (r) {
        c.test = r.ok ? { ok: true, text: "Works: " + r.detail } : { ok: false, text: "Didn't work: " + r.error };
      })
      .catch(function (e) { c.test = { ok: false, text: "Couldn't test: " + e.message }; })
      .then(draw);
  }

  function loginStart(c) {
    c.loggingIn = { address: "", text: "", error: false };
    // Opened now, in the click, so the browser doesn't block it as a pop-up;
    // pointed at the login page once the server says where that is. Not in
    // the app's window (server/window.py), which hands each new window to the
    // user's browser: there it would be a blank tab, and nothing is blocked.
    var tab = window.pywebview ? null : window.open("about:blank", "_blank");
    draw();
    api("POST", "/api/connections/" + encodeURIComponent(c.id) + "/login")
      .then(function (r) {
        if (tab) { tab.opener = null; tab.location = r.url; }
        else if (window.pywebview && window.pywebview.api) window.pywebview.api.open_url(r.url);
        else window.open(r.url, "_blank", "noopener");
      })
      .catch(function (e) {
        if (tab) tab.close();
        c.loggingIn = { address: "", text: "Couldn't start: " + e.message, error: true };
        draw();
      });
  }

  function loginFinish(c) {
    var step = c.loggingIn;
    if (!step || step.busy) return;
    step.busy = true;
    step.text = "Logging in…";
    step.error = false;
    draw();
    api("POST", "/api/connections/" + encodeURIComponent(c.id) + "/login/finish", { address: step.address })
      .then(function (setup) {
        // Only this connection's login changed; edits elsewhere on the page stay.
        var mine = setup.connections.filter(function (x) { return x.id === c.id; })[0];
        if (mine) { c.login = mine.login; c.live = mine.live; }
        data.problem = setup.problem;
        c.loggingIn = null;
        c.test = { ok: true, text: "Logged in." };
        draw();
      })
      .catch(function (e) {
        step.busy = false;
        step.text = "Didn't work: " + e.message;
        step.error = true;
        draw();
      });
  }

  // Back to what's saved; a held switch to another tab goes ahead.
  function undo() {
    fromServer(data);
    message = { text: "" };
    var go = leaving;
    leaving = null;
    draw();
    if (go) go.proceed();
  }

  function save() {
    var before = JSON.stringify(data.serving);
    busy = true;
    message = { text: "Saving…" };
    refreshBar();
    api("PUT", "/api/connections", { connections: list.map(payload), capabilities: caps })
      .then(function (setup) {
        busy = false;
        fromServer(setup);
        saved = snapshot();
        message = { text: "Saved, and in use now." };
        var go = leaving;
        leaving = null;
        // A tab that was waiting for a kind of data only notices on a reload.
        if (JSON.stringify(setup.serving) !== before) {
          message = { text: "Saved. Reloading the tabs…" };
          setTimeout(function () { location.reload(); }, 600);
        }
        draw();
        // The held tab, before any reload, so the reload opens on it.
        if (go) go.proceed();
      })
      .catch(function (e) {
        busy = false;
        message = { text: "Not saved: " + e.message, error: true };
        refreshBar();
      });
  }

  function load() {
    return api("GET", "/api/connections/setup").then(function (setup) {
      fromServer(setup);
      saved = snapshot();
      draw();
    }).catch(function (e) {
      panel.textContent = "";
      var n = el("div", "module-notice");
      n.appendChild(el("p", "module-notice-title", "Couldn't load the connections"));
      n.appendChild(el("p", null, e.message));
      panel.appendChild(n);
    });
  }

  // Leaving with unsaved changes asks first.
  window.addEventListener("beforeunload", function (ev) {
    if (data && dirty() && !busy) { ev.preventDefault(); ev.returnValue = ""; }
  });

  // Another tab waits until the changes are saved or undone.
  function mayLeave(title, proceed) {
    if (!data || !dirty()) return true;
    leaving = { title: title, proceed: proceed };
    draw();
    window.scrollTo(0, 0);
    return false;
  }

  window.ODConnections = {
    // Mounted by js/shell.js, which loads after this file.
    mount: function (el) {
      panel = el;
      if (window.OpenDashboard.guardLeaving) window.OpenDashboard.guardLeaving("connections", mayLeave);
      return load();
    },
  };
})();
