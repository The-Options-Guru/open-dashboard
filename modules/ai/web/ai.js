// The AI tab: a chat with the user's own AI model about the data on screen,
// through /api/m/ai/. Replies stream in as they're written.
//
// The conversation lives here only (a reload starts over). What goes with
// each question besides the chat is shown in "What is sent", fetched from
// the same code the server sends it with, for the parts ticked. The parts
// are whatever the tabs offer (/api/m/ai/parts: Exposure, flow, chain,
// insiders, news, earnings and so on), a tick box each, built here;
// the insider ones go without 10b5-1 plan trades when the Insiders tab says so.
// While the whole market's are still being read (server/insiders_market.py),
// it asks again every few seconds with the tab on screen, which also keeps
// the reading going. The starter questions tick what they're about and ask.
// The picker in the heading chooses the model asked first; when it fails
// before answering, the server asks the connection's others in turn, and
// the reply says which one it came from and which were skipped.
// Replies are put on the page as text, never as HTML (common.js, which this
// shares with the ask box on the other tabs, ask.js). A conversation begun
// in one of those boxes can be carried on here (ai:continue).

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var $ = function (id) { return document.getElementById(id); };
  var logEl = $("aiLog");
  if (!logEl) return;
  var ODAi = window.ODAi;     // common.js
  var API = ODAi.API;
  var format = ODAi.format;

  var selection = null;   // {symbol, root, expiration}
  var history = [];       // [{role, content}], finished turns only
  var busy = null;        // the AbortController of the reply being written
  var contextSeq = 0;
  var READING_MS = 5000;
  var readingTimer = null;
  // The model picker: the connection's models (from the context), then the
  // provider's free and paid ones (or the groups it names, as Ollama's
  // local and cloud ones), read once the tab is first shown. The
  // pick is kept in the page's storage (common.js); the connection's setting
  // is left alone. A paid pick shows its price beside the picker.
  var picker = $("aiModelPick");
  var connModels = [];
  var connection = null;    // the connection serving the AI, from the context
  var catalog = null;       // {free, paid, groups}; null until read (or when it couldn't be)
  var catalogAsked = false;
  // The tick boxes: one for each part the tabs offer, in the order their
  // text goes, ticked as each part says. Nothing is read or sent until
  // they're here (partsReady).
  var partsReady = false;

  function included() {
    return Array.prototype.slice.call($("aiInclude").querySelectorAll("input:checked"))
      .map(function (b) { return b.value; });
  }

  function loadParts() {
    OpenDashboard.util.getJSON(API + "parts").then(function (body) {
      var boxes = $("aiInclude");
      Array.prototype.slice.call(boxes.querySelectorAll("label")).forEach(function (l) { l.remove(); });
      (body.parts || []).forEach(function (part) {
        var label = el("label");
        if (part.title) label.title = part.title;
        var box = el("input");
        box.type = "checkbox";
        box.value = part.name;
        box.checked = !!part.default;
        label.appendChild(box);
        label.appendChild(document.createTextNode(" " + part.label));
        boxes.appendChild(label);
      });
      partsReady = true;
      loadContext();
    }).catch(function () {
      // The tab is locked or the app is starting: asked again when it's shown.
    });
  }

  function detail() {
    var on = $("aiDetail").querySelector("input:checked");
    return on ? on.value : "standard";
  }

  var plans = ODAi.plans;

  // -- the model picker ------------------------------------------------------

  function storedModel() { return ODAi.storedModel(connection); }
  function keepPick(model) { ODAi.keepPick(model, connection); }

  function paidOf(id) {
    return catalog && catalog.paid.filter(function (m) { return m.id === id; })[0];
  }

  function dollars(n) { return "$" + (n > 0 && n < 0.01 ? n.toPrecision(2) : n.toFixed(2)); }

  function group(label, models, text) {
    if (!models.length) return;
    var g = el("optgroup");
    g.label = label;
    models.forEach(function (m) {
      var o = el("option", null, text(m));
      o.value = m.id;
      o.title = m.id;
      g.appendChild(o);
    });
    picker.appendChild(g);
  }

  function fillModels() {
    var want = storedModel() || picker.value;
    picker.innerHTML = "";
    var listed = function (m) { return connModels.indexOf(m.id) < 0; };
    group(connModels.length > 1 ? "Your models, in the order tried" : "Your model",
      connModels.map(function (id) { return { id: id }; }),
      function (m) {
        var i = connModels.indexOf(m.id);
        var notes = (i ? ["backup " + i] : []).concat(paidOf(m.id) ? ["paid"] : []);
        return m.id + (notes.length ? " (" + notes.join(", ") + ")" : "");
      });
    // A pick from an earlier visit stays on offer until the catalog says
    // whether it still exists.
    if (want && catalog === null && connModels.indexOf(want) < 0) {
      group("Picked before", [{ id: want }], function (m) { return m.id; });
    }
    if (catalog) {
      catalog.groups.forEach(function (g) {
        group(g.label, g.models.filter(listed), function (m) { return m.name; });
      });
      group("Free models", catalog.free.filter(listed), function (m) { return m.name; });
      group("Paid models (per million tokens in / out)", catalog.paid.filter(listed), function (m) {
        return m.name + " · " + dollars(m.prompt) + " / " + dollars(m.completion);
      });
    }
    picker.value = want;
    // An older copy's bare id, still offered: kept with its connection now.
    if (want && picker.value === want && catalog && connection) keepPick(want);
    if (!want || picker.value !== want) {
      // The provider's list no longer has it (retired, or the connection
      // changed): forgotten, so the Chart's AI stops asking for it too.
      if (want && catalog && connection && storedModel() === want) keepPick("");
      picker.value = connModels[0] || "";
    }
    showPrice();
  }

  // What the pick costs, when it costs anything: billed to the user's own
  // account, so it should never be a surprise.
  function showPrice() {
    var paid = paidOf(picker.value);
    $("aiModelPrice").textContent = paid
      ? "Paid: " + dollars(paid.prompt) + " in / " + dollars(paid.completion) + " out per million tokens"
      : "";
  }

  // Read the provider's models once, when the tab is first on screen: the
  // list is long, and most visits never open this tab.
  function loadCatalog() {
    if (catalogAsked) return;
    catalogAsked = true;
    fetch(API + "models")
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body) { catalogAsked = false; return; }
        if (body.models) connModels = body.models;
        if (!body.catalog_error) catalog = { free: body.free || [], paid: body.paid || [], groups: body.groups || [] };
        else catalogAsked = false;   // try again next time the tab comes up
        fillModels();
      })
      .catch(function () { catalogAsked = false; });
  }

  picker.addEventListener("change", function () {
    showPrice();
    keepPick(picker.value && picker.value !== connModels[0] ? picker.value : "");
  });

  // -- the conversation ------------------------------------------------------

  function scrollDown() { logEl.scrollTop = logEl.scrollHeight; }

  function addTurn(role, text) {
    $("aiEmpty").hidden = true;
    var turn = el("div", "ai-turn ai-" + role);
    var body = el("div", "ai-body");
    if (role === "user") body.textContent = text;
    turn.appendChild(body);
    logEl.appendChild(turn);
    scrollDown();
    return { turn: turn, body: body };
  }

  function setBusy(controller) {
    busy = controller;
    $("aiSend").textContent = controller ? "Stop" : "Send";
    $("aiSend").classList.toggle("od-primary", !controller);
    $("aiNew").disabled = !!controller;
    Array.prototype.forEach.call(document.querySelectorAll("#aiStarters .ai-starter"),
      function (b) { b.disabled = !!controller; });
  }

  function finish(reply, text, error, from) {
    ODAi.finish(reply, text, error, from);
    scrollDown();
  }

  function send(question) {
    if (busy || !partsReady || !question.trim()) return;
    var turns = history.concat([{ role: "user", content: question }]);
    addTurn("user", question);
    var reply = addTurn("assistant");
    var thinking = el("span", "ai-thinking", "Thinking…");
    reply.body.appendChild(thinking);
    var said = { text: "", model: "", skipped: [] };
    var controller = new AbortController();
    setBusy(controller);
    loadContext();

    var s = selection || {};
    ODAi.chat({ messages: turns, symbol: s.symbol, root: s.root, expiration: s.expiration,
                include: included(), plans: plans(), detail: detail(), model: picker.value || undefined },
      controller.signal, said, function (now, waiting) {
        if (waiting) thinking.textContent = "Thinking… (" + waiting + " didn't answer; asking the next model)";
        if (now.text) { format(reply.body, now.text); scrollDown(); }
      }).then(function () {
      history = turns.concat([{ role: "assistant", content: said.text }]);
      finish(reply, said.text, null, said);
    }).catch(function (err) {
      var stopped = err.name === "AbortError";
      // A reply cut short still counts as said, so a follow-up has it.
      history = said.text ? turns.concat([{ role: "assistant", content: said.text }]) : turns;
      finish(reply, said.text, stopped ? "Stopped." : "No reply: " + err.message, said);
    }).then(function () {
      setBusy(null);
      $("aiInput").focus();
    });
  }

  // -- what is sent ----------------------------------------------------------

  function loadContext() {
    // A local read, so it's fetched on every change, on screen or not.
    if (!selection || !partsReady) return;
    var s = selection;
    var mine = ++contextSeq;
    clearTimeout(readingTimer);
    var q = "symbol=" + encodeURIComponent(s.symbol) + "&root=" + encodeURIComponent(s.root) +
            "&expiration=" + encodeURIComponent(s.expiration) +
            "&include=" + encodeURIComponent(included().join(",")) + "&plans=" + (plans() ? "1" : "0") +
            "&detail=" + detail();
    fetch(API + "context?" + q)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body || mine !== contextSeq) return;
        $("aiModel").textContent = body.provider;
        var models = body.models || (body.model ? [body.model] : []);
        var switched = (body.connection || null) !== connection;
        if (switched && connection) {   // another provider: its own list, read again
          catalog = null;
          catalogAsked = false;
          picker.innerHTML = "";        // and none of the last one's models
        }
        connection = body.connection || null;
        if (switched || models.join() !== connModels.join()) { connModels = models; fillModels(); }
        if (switched && panel && !panel.hidden) loadCatalog();
        $("aiContext").textContent = body.context || "Nothing: no market data is ticked.";
        $("aiTokens").textContent = body.tokens
          ? "About " + body.tokens.toLocaleString() + " tokens with each question, before the chat so far"
          : "";
        $("aiSentSummary").textContent = "What is sent to " + body.provider + " with each question";
        $("aiSentNote").textContent =
          "The app's instructions to the model (explain, never advise), the chat so far, and this, " +
          "brought up to date as each question goes:";
        if (body.reading) {
          readingTimer = setTimeout(function () {
            var panel = logEl.closest(".module-panel");
            if (!panel || !panel.hidden) loadContext();
          }, READING_MS);
        }
      })
      .catch(function () {});
  }

  // -- wiring ----------------------------------------------------------------

  $("aiForm").addEventListener("submit", function (e) {
    e.preventDefault();
    if (busy) { busy.abort(); return; }
    var q = $("aiInput").value;
    if (!q.trim()) return;
    $("aiInput").value = "";
    send(q);
  });
  $("aiInput").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!busy) $("aiForm").requestSubmit();   // Stop is a click, never a stray Enter
    }
  });
  $("aiNew").addEventListener("click", function () {
    history = [];
    Array.prototype.slice.call(logEl.querySelectorAll(".ai-turn")).forEach(function (t) { t.remove(); });
    $("aiEmpty").hidden = false;
    $("aiInput").focus();
  });
  $("aiInclude").addEventListener("change", loadContext);
  var keptDetail = $("aiDetail").querySelector('input[value="' + ODAi.storedDetail() + '"]');
  if (keptDetail) keptDetail.checked = true;
  $("aiDetail").addEventListener("change", function () {
    ODAi.keepDetail(detail());
    loadContext();
  });
  // A starter question: tick the parts it's about, then ask it for the
  // selected symbol. The other ticks stay as the user left them.
  $("aiStarters").addEventListener("click", function (e) {
    var b = e.target.closest(".ai-starter");
    if (!b || busy || !selection) return;
    (b.getAttribute("data-needs") || "").split(",").forEach(function (part) {
      var box = $("aiInclude").querySelector('input[value="' + part + '"]');
      if (box) box.checked = true;
    });
    send(b.getAttribute("data-ask").replace(/\{symbol\}/g, selection.symbol));
  });

  // A conversation begun in another tab's ask box (ask.js), carried on here
  // with everything this tab can send: {turns, include}. Its turns replace
  // the chat here, and the parts it was sending are ticked beside whatever
  // already is.
  document.addEventListener("ai:continue", function (e) {
    var d = e.detail || {};
    if (busy || !partsReady || !Array.isArray(d.turns) || !d.turns.length) return;
    Array.prototype.slice.call(logEl.querySelectorAll(".ai-turn")).forEach(function (t) { t.remove(); });
    history = d.turns.slice();
    history.forEach(function (t) {
      var turn = addTurn(t.role, t.content);
      if (t.role !== "user") format(turn.body, t.content);
    });
    (d.include || []).forEach(function (part) {
      var box = $("aiInclude").querySelector('input[value="' + part + '"]');
      if (box) box.checked = true;
    });
    loadContext();
    OpenDashboard.showTab("ai");
    $("aiInput").focus();
  });

  function follow(s) {
    if (!s || !s.symbol) return;
    selection = s;
    $("aiTitle").textContent = "Ask about " + s.symbol + " " + s.root + " " +
      (s.expiration === "ALL" ? "all expirations" : s.expiration);
    loadContext();
  }
  if (window.OpenDashboard && OpenDashboard.selection) follow(OpenDashboard.selection());
  document.addEventListener("od:selection", function (e) { follow(e.detail); });
  document.addEventListener("od:tab-shown", function (e) {
    if (e.detail && e.detail.name !== "ai") return;
    if (!partsReady) loadParts();
    loadContext();   // the GEX tab may have refreshed
    loadCatalog();
  });
  var panel = logEl.closest(".module-panel");
  loadParts();
  if (panel && !panel.hidden) loadCatalog();
})();
