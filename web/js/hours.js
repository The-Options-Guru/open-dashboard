// The app-wide hours switch: "Extended hours" in the selection bar. Off (the
// default), every view shows regular hours only, 09:30-16:00 ET, for every
// symbol, futures too; on, everything recorded (pre-market, after hours,
// overnight, a future's whole session). One choice for the whole app, kept on
// this computer (localStorage), today and past days alike.
//
//   OpenDashboard.hours.extended()        on or off
//   OpenDashboard.hours.shows(ms, close)  whether a time is shown: always when
//                                         on, else 09:30 to 16:00 (16:00 itself
//                                         with `close`: a reading at the bell)
//   OpenDashboard.hours.regular(ms, close) the same test, the switch aside
//   "od:hours" on document                 {extended} when it changes
//
// Loaded right after util.js (index.html), before any module's script.
(function () {
  "use strict";

  var OD = window.OpenDashboard = window.OpenDashboard || {};
  var KEY = "od:extended-hours";
  var OPEN = 9 * 60 + 30, CLOSE = 16 * 60;
  var on = false;
  try { on = localStorage.getItem(KEY) === "1"; } catch (e) { /* off */ }

  var fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  function etMinutes(ms) {
    var h = 0, m = 0;
    fmt.formatToParts(new Date(ms)).forEach(function (p) {
      if (p.type === "hour") h = parseInt(p.value, 10) % 24;
      if (p.type === "minute") m = parseInt(p.value, 10);
    });
    return h * 60 + m;
  }
  function regular(ms, close) {
    var m = etMinutes(ms);
    return m >= OPEN && (close ? m <= CLOSE : m < CLOSE);
  }

  function set(value) {
    value = !!value;
    if (value === on) return;
    on = value;
    try { localStorage.setItem(KEY, on ? "1" : "0"); } catch (e) { /* this visit only */ }
    if (box) box.checked = on;
    document.dispatchEvent(new CustomEvent("od:hours", { detail: { extended: on } }));
  }

  OD.hours = {
    extended: function () { return on; },
    regular: regular,
    shows: function (ms, close) { return on || regular(ms, close); },
    set: set,
  };

  // The checkbox, before the selection bar's Refresh button.
  var box = null;
  function mount() {
    var bar = document.querySelector(".selection-bar");
    if (!bar || box) return;
    var field = document.createElement("div");
    field.className = "field";
    var label = document.createElement("label");
    label.title = "Off: regular hours only, 9:30 am to 4 pm ET, on every tab and for every symbol, " +
      "futures too. On: everything recorded, pre-market, after hours and overnight included.";
    box = document.createElement("input");
    box.type = "checkbox";
    box.id = "extendedHours";
    box.checked = on;
    box.addEventListener("change", function () { set(box.checked); });
    label.appendChild(box);
    label.appendChild(document.createTextNode(" Extended hours"));
    field.appendChild(label);
    bar.insertBefore(field, document.getElementById("selectionRefresh"));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount);
  else mount();
})();
