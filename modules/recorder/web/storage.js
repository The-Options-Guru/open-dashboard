// The Recorder tab's "Stored tape": each tape's size on disk, how long tape
// is kept, and deleting it by hand (server/tape_files.py, via
// /api/m/recorder/storage).
//
// A delete asks twice, in place: the first click shows what will go and a
// red button to confirm it; nothing else on the page waits on it.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var keepEl = $("stoKeep");
  if (!keepEl) return;
  var API = "/api/m/recorder/storage";
  var POLL_MS = 30000;

  var busy = false;
  var confirming = null;   // {connection, all, days} while a delete waits to be confirmed
  var olderChoice = {};    // connection -> the days chosen in its "older than" box
  var last = null;         // the latest status

  function size(bytes) {
    if (bytes >= 1e9) return (bytes / 1e9).toFixed(1) + " GB";
    if (bytes >= 1e6) return Math.round(bytes / 1e6) + " MB";
    return Math.max(0, Math.round(bytes / 1e3)) + " KB";
  }

  function keepLabel(days) {
    return days ? (days >= 365 ? "1 year" : days + " days") : "forever";
  }

  function message(text, isError) {
    $("stoMessage").textContent = text || "";
    $("stoMessage").classList.toggle("error", !!isError);
  }

  function button(text, cls, onClick) {
    var b = el("button", "rec-button" + (cls ? " " + cls : ""), text);
    b.type = "button";
    b.disabled = busy;
    b.addEventListener("click", onClick);
    return b;
  }

  function render(res) {
    last = res;
    $("stoTotal").textContent = res.tapes.length ? size(res.totalBytes) + " in all" : "";

    if (!keepEl.options.length) {
      res.choices.forEach(function (d) {
        var o = el("option", null, d ? "the last " + keepLabel(d) : "everything, forever");
        o.value = String(d);
        keepEl.appendChild(o);
      });
    }
    if (document.activeElement !== keepEl) keepEl.value = String(res.keepDays);
    keepEl.disabled = busy;

    var body = $("stoRows");
    body.innerHTML = "";
    if (!res.tapes.length) {
      var tr = el("tr");
      var td = el("td", "sto-empty", "Nothing recorded yet.");
      td.colSpan = 4;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    var olderDays = res.choices.filter(function (d) { return d; });
    res.tapes.forEach(function (t) {
      var tr = el("tr");
      tr.appendChild(el("td", null, t.connection));
      tr.appendChild(el("td", null, size(t.bytes)));
      tr.appendChild(el("td", null, t.firstDay
        ? (t.firstDay === t.lastDay ? t.firstDay : t.firstDay + " to " + t.lastDay) : "—"));
      var cell = el("td");
      var actions = el("span", "sto-actions");
      cell.appendChild(actions);

      if (t.recording) {
        actions.appendChild(el("span", "sto-busy", "Recording now: can be cleaned after today's session"));
      } else if (confirming && confirming.connection === t.connection) {
        actions.appendChild(el("span", "sto-busy", confirming.all
          ? "Delete all of " + t.connection + "'s tape? It can't be recorded again."
          : "Delete " + t.connection + "'s tape older than " + keepLabel(confirming.days) + "?"));
        actions.appendChild(button("Delete", "sto-danger", function () { remove(confirming); }));
        actions.appendChild(button("Cancel", "", function () { confirming = null; render(last); }));
      } else {
        var pick = el("select");
        pick.setAttribute("aria-label", "How much of " + t.connection + "'s tape to keep");
        olderDays.forEach(function (d) {
          var o = el("option", null, "older than " + keepLabel(d));
          o.value = String(d);
          pick.appendChild(o);
        });
        pick.value = String(olderChoice[t.connection] || olderDays[0]);
        pick.disabled = busy;
        pick.addEventListener("change", function () { olderChoice[t.connection] = Number(pick.value); });
        actions.appendChild(pick);
        actions.appendChild(button("Delete…", "", function () {
          confirming = { connection: t.connection, all: false, days: Number(pick.value) };
          render(last);
        }));
        actions.appendChild(button("Delete all…", "", function () {
          confirming = { connection: t.connection, all: true };
          render(last);
        }));
      }
      tr.appendChild(cell);
      body.appendChild(tr);
    });
  }

  function send(method, path, body) {
    busy = true;
    if (last) render(last);
    return fetch(API + path, {
      method: method,
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    }).finally(function () { busy = false; });
  }

  function remove(c) {
    confirming = null;
    message("Deleting…");
    var body = c.all ? { connection: c.connection, all: true }
                     : { connection: c.connection, olderThanDays: c.days };
    send("POST", "/delete", body)
      .then(function (res) {
        render(res);
        message("Deleted. " + size(res.freedBytes) + " freed.");
      })
      .catch(function (err) {
        if (last) render(last);
        message("Not deleted: " + err.message, true);
      });
  }

  keepEl.addEventListener("change", function () {
    var days = Number(keepEl.value);
    send("PUT", "", { keepDays: days })
      .then(function (res) {
        render(res);
        message(days ? "Saved. Days older than " + keepLabel(days) + " are being deleted now."
                     : "Saved. Tape is kept forever: watch its size here.");
      })
      .catch(function (err) {
        if (last) render(last);
        message("Not saved: " + err.message, true);
      });
  });

  function poll() {
    if (busy || confirming) return;
    if (last && !keepEl.offsetParent) return;   // only while the tab is on screen
    fetch(API, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) { if (res && !busy && !confirming) render(res); })
      .catch(function () {});
  }

  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "recorder") poll();
  });
  setInterval(poll, POLL_MS);
  poll();
})();

// "Dashboard data": each connection's days in the dashboard's own copy of
// what the recorder uploaded (/api/m/recorder/uploaded), which deleting tape
// leaves, and deleting it: days before a date, or all. Asks twice, as above.
(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var body = $("upRows");
  if (!body) return;
  var API = "/api/m/recorder/uploaded";

  var busy = false;
  var confirming = null;   // {source, before} or {source, all: true}
  var picked = {};         // source -> the date in its box
  var last = null;

  function span(first, lastDay) {
    if (!first) return "—";
    return first === lastDay ? first : first + " to " + lastDay;
  }

  function message(text, isError) {
    $("upMessage").textContent = text || "";
    $("upMessage").classList.toggle("error", !!isError);
  }

  function button(text, cls, onClick) {
    var b = el("button", "rec-button" + (cls ? " " + cls : ""), text);
    b.type = "button";
    b.disabled = busy;
    b.addEventListener("click", onClick);
    return b;
  }

  function render(res) {
    last = res;
    body.innerHTML = "";
    if (!res.sources.length) {
      var tr = el("tr");
      var td = el("td", "sto-empty", "Nothing uploaded yet.");
      td.colSpan = 4;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    res.sources.forEach(function (s) {
      var tr = el("tr");
      var name = OpenDashboard.sourceName(s.source);
      tr.appendChild(el("td", null, name));
      tr.appendChild(el("td", null, span(s.flowFirst, s.flowLast)));
      tr.appendChild(el("td", null, span(s.oiFirst, s.oiLast)));
      var cell = el("td");
      var actions = el("span", "sto-actions");
      cell.appendChild(actions);
      if (confirming && confirming.source === s.source) {
        actions.appendChild(el("span", "sto-busy", confirming.all
          ? "Delete all of " + name + "'s dashboard data?"
          : "Delete " + name + "'s dashboard data before " + confirming.before + "?"));
        actions.appendChild(button("Delete", "sto-danger", function () { remove(confirming); }));
        actions.appendChild(button("Cancel", "", function () { confirming = null; render(last); }));
      } else {
        var date = el("input");
        date.type = "date";
        date.setAttribute("aria-label", "Delete " + name + "'s days before this date");
        date.value = picked[s.source] || "";
        date.disabled = busy;
        date.addEventListener("change", function () { picked[s.source] = date.value; });
        actions.appendChild(el("span", "sto-busy", "before"));
        actions.appendChild(date);
        actions.appendChild(button("Delete…", "", function () {
          if (!date.value) { message("Pick a date first: days before it are deleted.", true); return; }
          message("");
          confirming = { source: s.source, before: date.value };
          render(last);
        }));
        actions.appendChild(button("Delete all…", "", function () {
          confirming = { source: s.source, all: true };
          render(last);
        }));
      }
      tr.appendChild(cell);
      body.appendChild(tr);
    });
  }

  function remove(c) {
    confirming = null;
    busy = true;
    render(last);
    message("Deleting…");
    fetch(API + "/delete", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(c.all ? { source: c.source, all: true } : { source: c.source, before: c.before }),
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    }).then(function (res) {
      busy = false;
      render(res);
      message("Deleted " + res.deleted.toLocaleString() + " rows.");
    }).catch(function (err) {
      busy = false;
      if (last) render(last);
      message("Not deleted: " + err.message, true);
    });
  }

  function load() {
    if (busy || confirming) return;
    fetch(API, { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) { if (res && !busy && !confirming) render(res); })
      .catch(function () {});
  }

  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "recorder") load();
  });
  load();
})();
