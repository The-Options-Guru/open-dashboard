// The Recorder tab: the background recorder's state (server/recorder_job.py),
// the symbols it records, and its recent log, from /api/m/recorder/.
//
// The list is edited here as a draft and saved whole. Saving restarts a
// running recorder; the server checks each new symbol's root against the
// option chains first, and the Flow tab is told (recorder:symbols-changed).
// The hours (Regular, Extended, Overnight, or any start and stop) save on
// their own. The status and log poll while the tab is on screen. Futures on the list
// ("/ES") have a job of their own, shown under the main one, its log after
// the main log in the same box.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var stateEl = $("recState");
  if (!stateEl) return;
  var API = "/api/m/recorder/";
  var POLL_MS = 5000;

  var saved = [];      // [{symbol, root, all}] as the server has it
  var draft = [];      // the same, as edited here
  var limit = null;    // symbols this copy records (a free copy: the first), null for all
  var busy = false;
  var loaded = false;  // the first status has arrived

  var STATES = {
    recording: ["Recording", "on"],
    waiting: ["Waiting", "wait"],
    done: ["Done for today", ""],
    restarting: ["Restarting", "warn"],
    blocked: ["Not recording", "warn"],
    off: ["Off", ""],
  };

  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
  function dirty() { return !same(saved, draft); }

  function message(text, isError) {
    $("recMessage").textContent = text || "";
    $("recMessage").classList.toggle("error", !!isError);
  }

  function etTime(ms) {
    return new Date(ms).toLocaleString("en-US", {
      timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    }) + " ET";
  }

  function jobLine(job, stateNode, detailNode) {
    var s = STATES[job.state] || [job.state, ""];
    stateNode.textContent = s[0];
    stateNode.className = "rec-state " + s[1];
    detailNode.textContent = job.detail || (job.state === "recording" && job.sinceMs
      ? "since " + etTime(job.sinceMs) + (job.source ? " · from " + job.source : "") : "");
  }

  function hoursText(h) {
    return h.overnight ? h.start + " ET the evening before to " + h.until + " ET, weekdays"
      : "weekdays " + h.start + "–" + h.until + " ET";
  }

  function renderStatus(job, futures, stocks) {
    jobLine(job, stateEl, $("recDetail"));
    // Split (Recorder (stock trades) on another connection): the main run
    // records the options, a second one the stocks' own trades.
    $("recMainLabel").hidden = !stocks;
    $("recStockStatus").hidden = !stocks;
    if (stocks) {
      jobLine(stocks, $("recStockState"), $("recStockDetail"));
      if (stocks.source && stocks.state !== "recording" && !stocks.detail) {
        $("recStockDetail").textContent = "connection " + stocks.source;
      }
    }
    $("recWhen").textContent = job.start
      ? hoursText(job) + (job.source ? " · connection " + job.source : "")
      : "";
    $("recFutStatus").hidden = !futures;
    if (futures) {
      jobLine(futures, $("recFutState"), $("recFutDetail"));
      if (futures.source && futures.state !== "recording" && !futures.detail) {
        $("recFutDetail").textContent = "connection " + futures.source;
      }
    }
    var log = $("recLog");
    var text = (job.log || []).join("\n") || "Nothing yet.";
    if (stocks) text += "\n\n-- stock trades --\n" + ((stocks.log || []).join("\n") || "Nothing yet.");
    if (futures) text += "\n\n-- futures --\n" + ((futures.log || []).join("\n") || "Nothing yet.");
    // Redrawing would wipe a selection someone is copying: leave the log be
    // while it has one, and don't redraw what hasn't changed.
    var sel = window.getSelection();
    var selecting = sel && !sel.isCollapsed && log.contains(sel.anchorNode);
    if (text === log.textContent || selecting) return;
    var atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent = text;
    if (atBottom) log.scrollTop = log.scrollHeight;
  }

  function renderRows() {
    var body = $("recRows");
    body.innerHTML = "";
    if (!draft.length) {
      var none = el("tr");
      var td0 = el("td", "rec-empty", "Nothing is recorded. Add a symbol below, then Save.");
      td0.colSpan = 4;
      none.appendChild(td0);
      body.appendChild(none);
    }
    draft.forEach(function (c, i) {
      var tr = el("tr");
      var waiting = limit !== null && i >= limit;
      tr.appendChild(el("td", waiting ? "rec-waiting" : null, c.symbol + (waiting ? " · not recorded" : "")));
      tr.appendChild(el("td", null, c.root));
      var td = el("td");
      var box = el("input");
      box.type = "checkbox";
      box.checked = !!c.all;
      box.setAttribute("aria-label", "Record every listed " + c.root + " expiration");
      box.addEventListener("change", function () { c.all = box.checked; changed(); });
      td.appendChild(box);
      tr.appendChild(td);
      var rm = el("td");
      var btn = el("button", "rec-button rec-remove", "×");
      btn.type = "button";
      btn.title = "Stop recording " + c.symbol + " " + c.root;
      btn.setAttribute("aria-label", btn.title);
      btn.addEventListener("click", function () { draft.splice(i, 1); changed(); });
      rm.appendChild(btn);
      tr.appendChild(rm);
      body.appendChild(tr);
    });
  }

  function changed() {
    renderRows();
    var note = $("recLimit");
    note.hidden = limit === null;
    note.textContent = limit === null ? "" : "A free copy records the first symbol on the list. " +
      "Premium records every symbol here, as many as your data provider's stream allows.";
    $("recSave").disabled = busy || !dirty();
    $("recRevert").disabled = busy || !dirty();
    // A poll redraws through here too, so a "Saved." stays until the next edit.
    if (dirty()) message("Not saved yet.");
    else if ($("recMessage").textContent === "Not saved yet.") message("");
  }

  function apply(res) {
    saved = (res.combos || []).map(function (c) { return { symbol: c.symbol, root: c.root, all: !!c.all }; });
    limit = res.limit === undefined ? null : res.limit;
    draft = saved.map(function (c) { return Object.assign({}, c); });
    // settings.toml's list is the developer's; a member has none to go back to.
    $("recSource").textContent = !res.inSettings ? "" : res.fromApp ? "saved in the app" : "from settings.toml";
    $("recForget").hidden = !(res.fromApp && res.inSettings);
    renderStatus(res.job || {}, res.futures, res.stocks);
    changed();
    applyHours(res);
  }

  // -- the hours ---------------------------------------------------------
  var hours = null;      // {start, until, overnight} as the server has it
  var presets = {};
  var startIn = $("recStart"), untilIn = $("recUntil"), hoursSave = $("recHoursSave");
  var hoursBusy = false;

  function hoursDirty() {
    return !!hours && (startIn.value !== hours.start || untilIn.value !== hours.until);
  }
  function hoursChanged() {
    hoursSave.disabled = hoursBusy || !hoursDirty() || !startIn.value || !untilIn.value;
    var s = startIn.value, u = untilIn.value;
    Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (b) {
      var p = presets[b.getAttribute("data-preset")];
      var on = !!p && p.start === s && p.until === u;
      b.classList.toggle("rec-primary", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.disabled = hoursBusy;
    });
  }
  function hoursMessage(text, isError) {
    $("recHoursMessage").textContent = text || "";
    $("recHoursMessage").classList.toggle("error", !!isError);
  }
  function applyHours(res) {
    if (!res.hours) return;
    presets = res.presets || presets;
    var editing = hoursDirty() || hoursBusy;
    hours = res.hours;
    if (!editing) {
      startIn.value = hours.start;
      untilIn.value = hours.until;
    }
    hoursChanged();
  }
  function saveHours(start, until) {
    hoursBusy = true;
    hoursChanged();
    hoursMessage("");
    fetch(API + "hours", {
      method: "PUT", headers: { "content-type": "application/json" },
      body: JSON.stringify({ start: start, until: until }),
    })
      .then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
          return j;
        });
      })
      .then(function (res) {
        hoursBusy = false;
        startIn.value = res.hours.start;
        untilIn.value = res.hours.until;
        hours = res.hours;
        renderStatus(res.job || {}, res.futures, res.stocks);   // an unsaved symbol list stays
        applyHours(res);
        hoursMessage("Saved. The recorder now runs " + hoursText(res.hours) + ".");
      })
      .catch(function (err) {
        hoursBusy = false;
        hoursChanged();
        hoursMessage("Not saved: " + err.message, true);
      });
  }
  startIn.addEventListener("input", hoursChanged);
  untilIn.addEventListener("input", hoursChanged);
  hoursSave.addEventListener("click", function () { saveHours(startIn.value, untilIn.value); });
  Array.prototype.forEach.call(document.querySelectorAll("[data-preset]"), function (b) {
    b.addEventListener("click", function () {
      var p = presets[b.getAttribute("data-preset")];
      if (p) saveHours(p.start, p.until);
    });
  });

  function request(method, body) {
    busy = true;
    changed();
    return fetch(API + "symbols", {
      method: method,
      headers: body ? { "content-type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    })
      .then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
          return j;
        });
      })
      .then(function (res) {
        busy = false;
        apply(res);
        // The Flow tab re-reads which symbols have tape.
        document.dispatchEvent(new CustomEvent("recorder:symbols-changed"));
        message(res.job && res.job.state === "recording"
          ? "Saved. The recorder is restarting with the new list." : "Saved.");
      })
      .catch(function (err) {
        busy = false;
        changed();
        message("Not saved: " + err.message, true);
      });
  }

  function poll() {
    // After the first load, only while the tab is on screen (a hidden panel
    // has no offsetParent).
    if (loaded && !stateEl.offsetParent) return;
    fetch(API + "status", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        // An unsaved edit is never overwritten by a poll.
        if (!loaded || (!dirty() && !busy)) apply(res);
        else renderStatus(res.job || {}, res.futures, res.stocks);
        loaded = true;
      })
      .catch(function () { stateEl.textContent = "Can't reach the dashboard"; stateEl.className = "rec-state bad"; });
  }

  // -- adding a symbol: its roots come from the option chains, as in the
  // selection bar, preferring a weekly/daily "W" root.
  var addSymbol = $("recAddSymbol");
  var addRoot = $("recAddRoot");
  var rootsSeq = 0;
  function loadRoots() {
    // A future keeps its leading slash ("/ES"), and only that one.
    var raw = addSymbol.value.trim().toUpperCase();
    var symbol = (raw.charAt(0) === "/" ? "/" : "") + raw.replace(/[^A-Z0-9.]/g, "");
    if (symbol === "/") symbol = "";
    addSymbol.value = symbol;
    addRoot.innerHTML = "";
    addRoot.disabled = true;
    $("recAdd").disabled = true;
    if (!symbol) return;
    var seq = ++rootsSeq;
    fetch("/api/roots?symbol=" + encodeURIComponent(symbol))
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (seq !== rootsSeq) return;
        var roots = res.roots && res.roots.length ? res.roots : [symbol];
        roots.forEach(function (r) {
          var o = el("option", null, r);
          o.value = r;
          addRoot.appendChild(o);
        });
        addRoot.value = roots.find(function (r) { return /W$/.test(r); }) || roots[0];
        addRoot.disabled = false;
        $("recAdd").disabled = false;
      });
  }
  addSymbol.addEventListener("change", loadRoots);
  addSymbol.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { ev.preventDefault(); loadRoots(); }
  });
  $("recAdd").addEventListener("click", function () {
    var c = { symbol: addSymbol.value, root: addRoot.value, all: false };
    if (draft.some(function (d) { return d.symbol === c.symbol && d.root === c.root; })) {
      message(c.symbol + " " + c.root + " is already on the list.", true);
      return;
    }
    draft.push(c);
    addSymbol.value = "";
    addRoot.innerHTML = "";
    addRoot.disabled = true;
    $("recAdd").disabled = true;
    changed();
  });

  $("recSave").addEventListener("click", function () {
    request("PUT", { combos: draft });
  });
  $("recRevert").addEventListener("click", function () {
    draft = saved.map(function (c) { return Object.assign({}, c); });
    changed();
  });
  $("recForget").addEventListener("click", function () { request("DELETE"); });

  // Copy log: the clipboard API where the window allows it, else the log's
  // text selected and copied the old way.
  function copyLog() {
    var log = $("recLog");
    var text = log.textContent;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () { return copySelected(log); });
    }
    return copySelected(log);
  }
  function copySelected(node) {
    var range = document.createRange();
    range.selectNodeContents(node);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    var ok = document.execCommand("copy");
    sel.removeAllRanges();
    return ok ? Promise.resolve() : Promise.reject(new Error("couldn't copy"));
  }
  $("recCopyLog").addEventListener("click", function () {
    var b = $("recCopyLog");
    copyLog().then(function () { b.textContent = "Copied"; },
                   function () { b.textContent = "Couldn't copy"; })
      .then(function () { setTimeout(function () { b.textContent = "Copy log"; }, 1500); });
  });

  // Another computer's recorder (server/remote.py): everything on this tab
  // is that computer's while the About tab says to read its recordings.
  function remoteNote() {
    fetch("/api/remote", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (st) {
        var on = !!(st && st.configured && st.enabled);
        $("recRemote").hidden = !on;
        if (on) {
          $("recRemote").textContent = "This is " + st.host + "'s recorder: what you change here changes " +
            "there. This computer's own recorder is paused. Switch back on the About tab.";
        }
      }, function () { /* a phone: nothing to say */ });
  }

  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "recorder") { poll(); remoteNote(); }
  });
  remoteNote();
  setInterval(poll, POLL_MS);
  poll();
})();
