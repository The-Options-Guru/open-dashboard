// The ask box on the other tabs: a question about what a tab shows, asked
// where it's shown, through the AI tab's routes (/api/m/ai/).
//
// A tab gets the box when it offers the AI a part that says so (`ask`, in
// the tab's own make_ai_parts; /api/m/ai/parts lists them). The box sends
// that tab's parts and nothing else, for the selection on screen: a small
// question, and cheap. This script names no tab.
//
// A tab that shows one thing or another (one company's insiders, or the
// whole market's) can say which of its parts are on screen: before reading
// or sending anything the box fires `ai:ask-parts` on `document`, with
// detail {tab, parts}, and a listener may replace `parts` with some of
// them. The tab fires `ai:ask-refresh` when its answer would change.
//
// An "Ask AI" button sits at the corner of the window while such a tab is
// on screen; it opens the box over the same corner, so the tab stays in
// view behind it. Each tab has its own short conversation, kept here only
// (a reload starts over, as on the AI tab); "Continue in AI tab" carries it
// there, where everything else can be ticked too (ai:continue, ai.js).
// The box shrinks to its title bar ("–") to get it out of the way with the
// chat still going, and closes back to the button ("×"); either way the
// chat is kept. Above the question box are the tab's own starter questions
// (its parts' `starters`), which ask what the data shows.
//
// What is sent is shown in the box, read from the same code the server
// sends it with, and only once the box is open: nothing is read from a
// provider for a box nobody opened. The model asked is the one picked on
// the AI tab, at the detail picked there (common.js).
//
// This script loads with the AI tab, which loads only on a Premium copy
// with an AI connection: without either, no tab has the button. Nor has a
// tab that didn't load itself (no data provider for it, say).

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var ODAi = window.ODAi;
  if (!ODAi || document.getElementById("aiAskOpen")) return;

  var READING_MS = 5000;
  var tabs = {};          // tab name -> its state (below), for the tabs that offer `ask` parts
  var selection = null;   // {symbol, root, expiration}
  var current = "";       // the tab on screen
  var open = false;
  var small = false;      // shrunk to its title bar
  var readingTimer = null;

  // -- the button and the box --------------------------------------------------

  function button(cls, text, title) {
    var b = el("button", cls, text);
    b.type = "button";
    if (title) { b.title = title; b.setAttribute("aria-label", title); }
    return b;
  }

  var fab = button("ai-fab", "Ask AI");
  fab.id = "aiAskOpen";
  fab.hidden = true;

  var box = el("section", "ai-drawer");
  box.hidden = true;
  box.setAttribute("aria-label", "Ask the AI about this tab");
  var head = el("div", "ai-drawer-head");
  var title = el("span", "ai-drawer-title");
  var fresh = button("od-button", "New", "Start a new chat");
  var shrink = button("ai-drawer-close", "–", "Minimize");
  var close = button("ai-drawer-close", "×", "Close");
  head.appendChild(title);
  head.appendChild(fresh);
  head.appendChild(shrink);
  head.appendChild(close);
  var logHost = el("div", "ai-drawer-logs");
  var starters = el("div", "ai-starters ai-drawer-starters");
  var form = el("form", "ai-ask ai-drawer-ask");
  var input = el("textarea");
  input.rows = 2;
  input.maxLength = 4000;
  input.setAttribute("aria-label", "Your question");
  var sendBtn = el("button", "od-button od-primary", "Send");
  sendBtn.type = "submit";
  form.appendChild(input);
  form.appendChild(sendBtn);
  var sent = el("details", "ai-drawer-sent");
  var sentSummary = el("summary", null, "What is sent");
  var sentNote = el("p", "ai-sent-note");
  var sentText = el("pre", "ai-context");
  sent.appendChild(sentSummary);
  sent.appendChild(sentNote);
  sent.appendChild(sentText);
  var foot = el("div", "ai-drawer-foot");
  var carry = button("ai-drawer-link", "Continue in AI tab",
    "Carry this chat to the AI tab, where the other tabs' data can be sent too");
  var note = el("span", "ai-note", "Goes to your AI provider through your own account. Analysis, not advice.");
  var help = button("help-q", "?", "How this works (Help)");
  help.setAttribute("data-help", "help-ai-tab-asking-on-a-tab");
  foot.appendChild(carry);
  foot.appendChild(note);
  foot.appendChild(help);
  [head, logHost, starters, form, sent, foot].forEach(function (n) { box.appendChild(n); });

  var root = document.querySelector(".viz-root") || document.body;
  root.appendChild(fab);
  root.appendChild(box);

  // -- a tab's conversation ----------------------------------------------------

  function tabTitle(name) {
    var b = document.getElementById("tab-" + name);
    return b ? b.textContent : name;
  }

  function stateFor(name) {
    if (tabs[name]) return tabs[name];
    var log = el("div", "ai-drawer-log");
    log.setAttribute("aria-live", "polite");
    log.hidden = true;
    var empty = el("p", "ai-empty");
    log.appendChild(empty);
    logHost.appendChild(log);
    tabs[name] = {
      name: name, parts: [], labels: [], log: log, empty: empty,
      starters: [],       // [{label, ask}], from the tab's parts
      history: [],        // [{role, content}], finished turns only
      busy: null,         // the AbortController of the reply being written
      seq: 0,             // the latest context asked for
      connection: null,   // the connection serving the AI, from the context
    };
    return tabs[name];
  }

  // The tab's parts that go now: all of them, unless the tab says which
  // are on screen (ai:ask-parts). Only ever its own.
  function partsOf(tab) {
    var d = { tab: tab.name, parts: tab.parts.slice() };
    document.dispatchEvent(new CustomEvent("ai:ask-parts", { detail: d }));
    var said = Array.isArray(d.parts) ? d.parts : tab.parts;
    return tab.parts.filter(function (p) { return said.indexOf(p) >= 0; });
  }

  function scrollDown(tab) { tab.log.scrollTop = tab.log.scrollHeight; }

  function addTurn(tab, role, text) {
    tab.empty.hidden = true;
    var turn = el("div", "ai-turn ai-" + role);
    var body = el("div", "ai-body");
    if (role === "user") body.textContent = text;
    turn.appendChild(body);
    tab.log.appendChild(turn);
    scrollDown(tab);
    return { turn: turn, body: body };
  }

  // The controls follow the tab on screen: its reply may still be coming
  // while another tab's box is shown.
  function showBusy() {
    var tab = tabs[current];
    var busy = !!(tab && tab.busy);
    sendBtn.textContent = busy ? "Stop" : "Send";
    sendBtn.classList.toggle("od-primary", !busy);
    fresh.disabled = busy || !tab || !tab.history.length;
    carry.disabled = busy || !tab || !tab.history.length;
    Array.prototype.forEach.call(starters.children, function (b) { b.disabled = busy; });
    // Shrunk, the title says a reply is on its way.
    box.classList.toggle("ai-drawer-busy", busy);
  }

  function send(tab, question) {
    if (tab.busy || !question.trim()) return;
    var turns = tab.history.concat([{ role: "user", content: question }]);
    addTurn(tab, "user", question);
    var reply = addTurn(tab, "assistant");
    var thinking = el("span", "ai-thinking", "Thinking…");
    reply.body.appendChild(thinking);
    var said = { text: "", model: "", skipped: [] };
    tab.busy = new AbortController();
    showBusy();
    loadContext();

    var s = selection || {};
    function done(error) {
      // A reply cut short still counts as said, so a follow-up has it.
      tab.history = said.text ? turns.concat([{ role: "assistant", content: said.text }]) : turns;
      ODAi.finish(reply, said.text, error, said);
      scrollDown(tab);
      tab.busy = null;
      showBusy();
    }
    ODAi.chat({ messages: turns, symbol: s.symbol, root: s.root, expiration: s.expiration,
                include: partsOf(tab), plans: ODAi.plans(), detail: ODAi.storedDetail(),
                model: (tab.connection && ODAi.storedModel(tab.connection)) || undefined },
      tab.busy.signal, said, function (now, waiting) {
        if (waiting) thinking.textContent = "Thinking… (" + waiting + " didn't answer; asking the next model)";
        if (now.text) { ODAi.format(reply.body, now.text); scrollDown(tab); }
      }).then(function () { done(null); }, function (err) {
        done(err.name === "AbortError" ? "Stopped." : "No reply: " + err.message);
      });
  }

  // -- what is sent ------------------------------------------------------------

  function loadContext() {
    var tab = tabs[current];
    clearTimeout(readingTimer);
    if (!open || small || !tab || !selection) return;
    var s = selection;
    var mine = ++tab.seq;
    var q = "symbol=" + encodeURIComponent(s.symbol) + "&root=" + encodeURIComponent(s.root) +
            "&expiration=" + encodeURIComponent(s.expiration) +
            "&include=" + encodeURIComponent(partsOf(tab).join(",")) +
            "&plans=" + (ODAi.plans() ? "1" : "0") + "&detail=" + ODAi.storedDetail();
    OpenDashboard.util.getJSON(ODAi.API + "context?" + q).then(function (body) {
      if (mine !== tab.seq || tab !== tabs[current]) return;
      tab.connection = body.connection || null;
      sentSummary.textContent = "What is sent to " + body.provider;
      sentNote.textContent = "The app's instructions to the model (explain, never advise), this chat, and " +
        "this tab's data, brought up to date as each question goes" +
        (body.tokens ? " (about " + body.tokens.toLocaleString() + " tokens):" : ":");
      sentText.textContent = body.context || "Nothing.";
      if (body.reading) readingTimer = setTimeout(loadContext, READING_MS);
    }).catch(function (err) {
      if (mine !== tab.seq || tab !== tabs[current]) return;
      sentSummary.textContent = "What is sent";
      sentNote.textContent = "Couldn't read it: " + err.message;
      sentText.textContent = "";
    });
  }

  // -- showing it --------------------------------------------------------------

  function update() {
    var tab = tabs[current];
    fab.hidden = !tab || open;
    box.hidden = !tab || !open;
    Object.keys(tabs).forEach(function (n) { tabs[n].log.hidden = n !== current; });
    if (!tab) return;
    var what = tabTitle(tab.name);
    fab.title = "Ask your AI model about what the " + what + " tab shows";
    var s = selection;
    title.textContent = "Ask about " + what + (s ? " · " + s.symbol + " " + s.root + " " +
      (s.expiration === "ALL" ? "all expirations" : s.expiration) : "");
    var going = partsOf(tab);
    tab.empty.textContent = "Ask about what the " + what + " tab shows, or what a number on it means. " +
      "Only this tab's data is sent (" +
      tab.labels.filter(function (l, i) { return going.indexOf(tab.parts[i]) >= 0; }).join(", ") +
      "). Answers explain the data; they don't say what to trade.";
    input.placeholder = "Ask about " + what + " (Enter to send, Shift+Enter for a new line)";
    box.classList.toggle("ai-drawer-small", small);
    shrink.textContent = small ? "▢" : "–";
    shrink.title = small ? "Restore" : "Minimize";
    shrink.setAttribute("aria-label", shrink.title);
    title.title = small ? "Restore" : "";
    // The tab's starter questions, for the symbol selected.
    starters.innerHTML = "";
    starters.hidden = !tab.starters.some(function (st) { return going.indexOf(st.part) >= 0; });
    tab.starters.forEach(function (st) {
      if (going.indexOf(st.part) < 0) return;
      var b = button("ai-starter", st.label);
      b.title = st.ask.replace(/\{symbol\}/g, s ? s.symbol : "the symbol");
      b.addEventListener("click", function () {
        if (tab.busy || !selection) return;
        send(tab, st.ask.replace(/\{symbol\}/g, selection.symbol));
      });
      starters.appendChild(b);
    });
    showBusy();
    if (!box.hidden) loadContext();
  }

  function setOpen(on) {
    open = on;
    small = false;
    update();
    if (on && tabs[current]) input.focus();
    else if (!fab.hidden) fab.focus();
  }

  function onScreen() {
    var panel = document.querySelector(".module-panel:not([hidden])");
    return panel ? panel.id.replace(/^panel-/, "") : "";
  }

  // -- wiring ------------------------------------------------------------------

  fab.addEventListener("click", function () { setOpen(true); });
  close.addEventListener("click", function () { setOpen(false); });
  function setSmall(on) {
    small = on;
    update();
    if (on) shrink.focus(); else input.focus();
  }
  shrink.addEventListener("click", function () { setSmall(!small); });
  title.addEventListener("click", function () { if (small) setSmall(false); });
  box.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { e.stopPropagation(); setOpen(false); }
  });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var tab = tabs[current];
    if (!tab) return;
    if (tab.busy) { tab.busy.abort(); return; }
    var q = input.value;
    if (!q.trim()) return;
    input.value = "";
    send(tab, q);
  });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      var tab = tabs[current];
      if (tab && !tab.busy) form.requestSubmit();   // Stop is a click, never a stray Enter
    }
  });
  fresh.addEventListener("click", function () {
    var tab = tabs[current];
    if (!tab || tab.busy) return;
    tab.history = [];
    Array.prototype.slice.call(tab.log.querySelectorAll(".ai-turn")).forEach(function (t) { t.remove(); });
    tab.empty.hidden = false;
    showBusy();
    input.focus();
  });
  carry.addEventListener("click", function () {
    var tab = tabs[current];
    if (!tab || tab.busy || !tab.history.length) return;
    setOpen(false);
    document.dispatchEvent(new CustomEvent("ai:continue",
      { detail: { turns: tab.history.slice(), include: partsOf(tab) } }));
  });

  document.addEventListener("od:selection", function (e) {
    if (!e.detail || !e.detail.symbol) return;
    selection = e.detail;
    update();
  });
  document.addEventListener("ai:ask-refresh", update);
  document.addEventListener("od:tab-shown", function (e) {
    current = (e.detail && e.detail.name) || onScreen();
    update();
  });

  // The tabs that are really there: one that's locked, couldn't load or has
  // no data provider shows a notice instead of its page, and gets no button.
  var getJSON = OpenDashboard.util.getJSON;
  Promise.all([getJSON(ODAi.API + "parts"), getJSON("/api/modules")]).then(function (got) {
    var body = got[0], loaded = {};
    (Array.isArray(got[1]) ? got[1] : []).forEach(function (m) {
      loaded[m.name] = !m.error && !m.locked && !(m.missing || []).length;
    });
    (body.parts || []).forEach(function (part) {
      if (!part.ask || !loaded[part.module]) return;
      var tab = stateFor(part.module);
      tab.parts.push(part.name);
      tab.labels.push(part.label);
      (part.starters || []).forEach(function (st) {
        tab.starters.push({ label: st.label, ask: st.ask, part: part.name });
      });
    });
    if (window.OpenDashboard.selection) selection = OpenDashboard.selection() || selection;
    current = onScreen();
    update();
  }).catch(function () { /* no parts, no button */ });
})();
