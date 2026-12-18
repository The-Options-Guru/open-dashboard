// What the AI tab (ai.js) and the ask box on the other tabs (ask.js) share,
// as window.ODAi: a reply put on the page, a question streamed from
// /api/m/ai/chat, and the two choices kept in the page's storage (the
// model picked and how much detail goes).
//
// A reply is put on the page as text, never as HTML: the model's output is
// formatted with a few safe rules (paragraphs, lists, bold, code).

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var API = "/api/m/ai/";

  // The model asked first, picked on the AI tab. It's kept with the
  // connection it was made for ({model, connection}; older copies kept the
  // id alone), so switching AI connection doesn't send the new one a model
  // it doesn't have: the Chart's AI reads it too (web/js/indicators.js).
  var MODEL_KEY = "od.aiModel";
  // How much of each part goes: "standard" (the default) or "full".
  var DETAIL_KEY = "od.aiDetail";

  // The pick for `connection`, the one serving now, or "".
  function storedModel(connection) {
    var raw = "";
    try { raw = localStorage.getItem(MODEL_KEY) || ""; } catch (e) { return ""; }
    var pick = null;
    try { pick = JSON.parse(raw); } catch (e) { /* an older copy's bare id */ }
    if (!pick || typeof pick !== "object") return raw;
    return typeof pick.model === "string" && (!connection || pick.connection === connection) ? pick.model : "";
  }

  function keepPick(model, connection) {
    try {
      if (model) localStorage.setItem(MODEL_KEY, JSON.stringify({ model: model, connection: connection }));
      else localStorage.removeItem(MODEL_KEY);
    } catch (e) { /* not kept */ }
  }

  function storedDetail() {
    try { return localStorage.getItem(DETAIL_KEY) === "full" ? "full" : "standard"; } catch (e) { return "standard"; }
  }

  function keepDetail(detail) {
    try {
      if (detail === "full") localStorage.setItem(DETAIL_KEY, detail);
      else localStorage.removeItem(DETAIL_KEY);
    } catch (e) { /* not kept */ }
  }

  // The Insiders tab's "Leave out 10b5-1 plan trades" box, so the model gets
  // the trades listed there; kept in when that tab isn't on the page.
  function plans() {
    var box = document.getElementById("insNoPlans");
    return !(box && box.checked);
  }

  // -- formatting a reply, as DOM nodes ----------------------------------------

  // **bold** and `code` inside one line.
  function inline(parent, text) {
    var re = /(\*\*([^*]+)\*\*|`([^`]+)`)/g, at = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > at) parent.appendChild(document.createTextNode(text.slice(at, m.index)));
      parent.appendChild(m[2] != null ? el("strong", null, m[2]) : el("code", null, m[3]));
      at = re.lastIndex;
    }
    if (at < text.length) parent.appendChild(document.createTextNode(text.slice(at)));
  }

  function format(target, text) {
    target.innerHTML = "";
    var list = null;
    text.split("\n").forEach(function (line) {
      var item = /^\s*(?:[-*•]|\d+[.)])\s+(.*)$/.exec(line);
      if (item) {
        var ordered = /^\s*\d/.test(line);
        if (!list || (list.tagName === "OL") !== ordered) {
          list = el(ordered ? "ol" : "ul");
          target.appendChild(list);
        }
        var li = el("li");
        inline(li, item[1]);
        list.appendChild(li);
        return;
      }
      list = null;
      if (!line.trim()) return;
      var heading = /^\s*#{1,6}\s+(.*)$/.exec(line);
      var p = el("p", heading ? "ai-heading" : null);
      inline(p, heading ? heading[1] : line);
      target.appendChild(p);
    });
  }

  // The notes under a finished reply: where it came from, the models that
  // were skipped on the way, and what went wrong, if anything.
  // `from`: {model, skipped: [{model, error}]}.
  function finish(reply, text, error, from) {
    if (text) {
      format(reply.body, text);
      reply.turn.appendChild(el("div", "ai-note",
        "Analysis, not advice." + (from.model ? " From " + from.model + "." : "")));
    } else {
      reply.body.textContent = "";
    }
    // Only when there's a reply: with none, the error already names each.
    if (text) from.skipped.forEach(function (s) {
      reply.turn.appendChild(el("div", "ai-note", "Skipped " + s.model + ": " + s.error));
    });
    if (error) reply.turn.appendChild(el("div", "ai-error", error));
  }

  // -- asking ------------------------------------------------------------------

  // POST `body` to the chat route and follow the reply as it's written.
  // `said` is the caller's, filled as lines arrive: {text, model, skipped},
  // so a reply cut short still has what was said. progress(said, waiting)
  // is called on each change; `waiting` names a model that was just
  // skipped. Resolves when the reply is whole; rejects with the provider's
  // error, or an AbortError when `signal` stops it.
  function chat(body, signal, said, progress) {
    return fetch(API + "chat", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
      signal: signal,
    }).then(function (r) {
      if (!r.ok) {
        return r.json().catch(function () { return {}; }).then(function (b) {
          throw new Error(b.error || b.detail || "HTTP " + r.status);
        });
      }
      var reader = r.body.getReader();
      var decoder = new TextDecoder();
      var buffer = "";
      var error = null;
      function pump() {
        return reader.read().then(function (chunk) {
          if (chunk.done) return;
          buffer += decoder.decode(chunk.value, { stream: true });
          var lines = buffer.split("\n");
          buffer = lines.pop();
          lines.forEach(function (line) {
            if (!line) return;
            var msg = JSON.parse(line);
            if (msg.skipped) said.skipped.push(msg.skipped);
            if (msg.model) said.model = msg.model;
            if (msg.text) said.text += msg.text;
            if (msg.error) error = msg.error;
            if (msg.skipped || msg.text) progress(said, msg.skipped ? msg.skipped.model : null);
          });
          return pump();
        });
      }
      return pump().then(function () {
        if (error) throw new Error(error);
      });
    });
  }

  window.ODAi = {
    API: API, storedModel: storedModel, keepPick: keepPick, storedDetail: storedDetail,
    keepDetail: keepDetail, plans: plans, format: format, finish: finish, chat: chat,
  };
})();
