// The Chat tab, from /api/m/chat/: the members' chat, which is one channel
// of the Discord server. The list is the channel's latest messages; the box
// under it posts as the Discord account this computer was unlocked with.
//
// The app's own server holds the live link to the chat (modules/chat/api.py)
// while this tab is on screen; the page asks that server for news every
// couple of seconds, which never leaves this machine. With another tab or
// window in front it stops asking, and the link closes soon after.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;
  var getJSON = OpenDashboard.util.getJSON;
  var etClock = OpenDashboard.util.etClock;
  var etDate = OpenDashboard.util.etDate;
  var sessionLabel = OpenDashboard.util.sessionLabel;

  var $ = function (id) { return document.getElementById(id); };
  var listEl = $("chatroomList");
  if (!listEl) return;
  var panel = listEl.closest(".module-panel") || document;
  var API = "/api/m/chat/";
  var ASK_MS = 2 * 1000;           // between asks of this machine's server
  var GROUP_S = 5 * 60;            // one person's messages this close share a heading

  var shown = "";                  // what is drawn, to draw again only on a change
  var lastId = null;               // the newest message drawn
  var version = null;              // the server's, of what is drawn
  var live = false;                // the link to the chat is up
  var signedIn = null;
  var follow = false;              // go to the newest when the list next changes (after sending)
  var sending = false;
  var sendFailed = false;          // the status line says why, until the next try or keystroke
  var timer = null, seq = 0, waiting = null;

  function tabShown() { return (panel === document || !panel.hidden) && !document.hidden; }

  function status(text, error) {
    $("chatroomStatus").textContent = text || "";
    $("chatroomStatus").classList.toggle("error", !!error);
  }

  function atBottom() { return listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight < 40; }
  function toBottom() { listEl.scrollTop = listEl.scrollHeight; $("chatroomNew").hidden = true; }

  // -- the list --------------------------------------------------------------------

  // Text with its https links made clickable; everything else stays text.
  function withLinks(parent, text) {
    var re = /https:\/\/[^\s<>"]+/g, at = 0, m;
    while ((m = re.exec(text))) {
      var url = m[0].replace(/[.,;:!?)\]]+$/, "");
      parent.appendChild(document.createTextNode(text.slice(at, m.index)));
      var a = el("a", null, url);
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      parent.appendChild(a);
      at = m.index + url.length;
      re.lastIndex = at;
    }
    parent.appendChild(document.createTextNode(text.slice(at)));
  }

  // A name's colour: the poster's Discord role colour (license-service), as
  // in Discord, kept readable here. Discord picks role colours for its dark
  // background, so on a light page one too pale is darkened, and on a dark
  // page one too dark is lightened. null for no colour, or anything but #rrggbb.
  function luminance(r, g, b) {
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  }

  function readable(color) {
    var m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color || "");
    if (!m) return null;
    var rgb = [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)];
    var bg = (getComputedStyle(document.body).backgroundColor.match(/[0-9.]+/g) || [255, 255, 255]).map(Number);
    var lightPage = luminance(bg[0], bg[1], bg[2]) > 0.5;
    var l = luminance(rgb[0], rgb[1], rgb[2]);
    var mix = function (to, share) {
      return rgb.map(function (c) { return Math.round(c + (to - c) * share); });
    };
    if (lightPage && l > 0.55) rgb = mix(0, Math.min(0.6, (l - 0.4) / l));
    else if (!lightPage && l < 0.3) rgb = mix(255, 0.45);
    return "rgb(" + rgb.join(", ") + ")";
  }

  function message(m, prev) {
    var first = !prev || prev.name !== m.name || m.at - prev.at > GROUP_S || !!m.reply;
    var box = el("div", "chatroom-msg" + (first ? " first" : ""));
    if (m.reply) box.appendChild(el("div", "chatroom-reply", "↪ " + m.reply.name + ": " + m.reply.text));
    if (first) {
      var head = el("div", "chatroom-head");
      var name = el("span", "chatroom-name", m.name);
      var color = readable(m.color);
      if (color) name.style.color = color;
      head.appendChild(name);
      var when = el("span", "chatroom-time", etClock(m.at * 1000) + " ET" + (m.app ? " · from the app" : ""));
      when.title = new Date(m.at * 1000).toLocaleString();
      head.appendChild(when);
      box.appendChild(head);
    }
    if (m.text) {
      var text = el("div", "chatroom-text");
      withLinks(text, m.text);
      if (m.edited) text.appendChild(el("span", "chatroom-note", " (edited)"));
      box.appendChild(text);
    }
    (m.files || []).forEach(function (f) {
      if (!/^https:\/\//.test(f.url)) return;
      var a = el("a", "chatroom-file", "📎 " + f.name);
      a.href = f.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      box.appendChild(a);
    });
    if (m.other) box.appendChild(el("div", "chatroom-note", "(something only Discord can show)"));
    return box;
  }

  function render(messages) {
    var key = JSON.stringify(messages);
    if (key === shown) return;
    var stick = !shown || follow || atBottom();
    follow = false;
    var newest = messages.length ? messages[messages.length - 1].id : null;
    var more = shown && newest !== lastId;
    shown = key;
    lastId = newest;
    listEl.innerHTML = "";
    if (!messages.length) {
      listEl.appendChild(el("div", "chatroom-empty", "Nobody has said anything yet."));
      return;
    }
    var prev = null, day = "";
    messages.forEach(function (m) {
      var d = etDate(m.at * 1000);
      if (d !== day) {
        day = d;
        prev = null;
        var line = el("div", "chatroom-day");
        line.appendChild(el("span", null, d === etDate(Date.now()) ? "Today" : sessionLabel(d)));
        listEl.appendChild(line);
      }
      listEl.appendChild(message(m, prev));
      prev = m;
    });
    if (stick) toBottom();
    else if (more) $("chatroomNew").hidden = false;
  }

  // -- signing in (a copy with no unlock: one run from source) -----------------------

  function signIn(button, msg) {
    button.disabled = true;
    var tab = window.pywebview ? null : window.open("about:blank", "_blank");
    fetch("/api/license/signin", { method: "POST", cache: "no-store" })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error); return j; }); })
      .then(function (r) {
        if (tab) { tab.opener = null; tab.location = r.url; }
        else if (window.pywebview && window.pywebview.api) window.pywebview.api.open_url(r.url);
        else window.open(r.url, "_blank", "noopener");
        msg.textContent = "Finish signing in in your browser. The chat opens by itself.";
        button.disabled = false;
        clearInterval(waiting);
        waiting = setInterval(function () { if (tabShown()) load(); }, 3000);
      })
      .catch(function (e) {
        if (tab) tab.close();
        msg.textContent = "Couldn't start signing in: " + e.message;
        button.disabled = false;
      });
  }

  function renderSignedOut(body) {
    shown = "";
    listEl.innerHTML = "";
    $("chatroomForm").hidden = true;
    var box = el("div", "chatroom-empty",
      "The chat posts under your Discord name, and this computer hasn't signed in with Discord.");
    if (body.signIn) {
      var go = el("button", "od-button", "Sign in with Discord");
      go.type = "button";
      var msg = el("p", "hint");
      go.addEventListener("click", function () { signIn(go, msg); });
      box.appendChild(go);
      box.appendChild(msg);
    }
    listEl.appendChild(box);
  }

  // -- loading ---------------------------------------------------------------------

  function schedule() {
    clearTimeout(timer);
    if (signedIn === false) return;      // the sign-in's own poll asks
    timer = setTimeout(function () { if (tabShown()) load(); }, ASK_MS);
  }

  function load() {
    var mine = ++seq;
    getJSON(API + "messages" + (version === null ? "" : "?v=" + version))
      .then(function (body) {
        if (mine !== seq) return;
        if (!body.signedIn) {
          if (signedIn !== false) renderSignedOut(body);
          signedIn = false;
          status("");
          return;
        }
        if (signedIn === false) { clearInterval(waiting); listEl.innerHTML = ""; }
        signedIn = true;
        $("chatroomForm").hidden = false;
        if (!body.same) {
          version = body.v;
          live = body.state === "live";
          if (body.max) $("chatroomText").maxLength = body.max;
          // Until the first list comes the box stays empty, not "nobody has said anything".
          if (live || body.messages.length) render(body.messages);
          $("chatroomSend").disabled = !live || sending;
          $("chatroomWhen").textContent = live ? "" : body.problem ? "not connected" : "connecting…";
          if (!sending && !sendFailed) status(body.problem || "", !!body.problem);
        }
        schedule();
      })
      .catch(function (err) {
        if (mine !== seq) return;
        version = null;
        if (!sending && !sendFailed) status(err.message, true);     // the last good list stays
        schedule();
      });
  }

  // -- sending ---------------------------------------------------------------------

  function send() {
    var box = $("chatroomText"), text = box.value.trim();
    if (!text || sending) return;
    sending = true;
    sendFailed = false;
    $("chatroomSend").disabled = true;
    status("Sending…");
    fetch(API + "send", {
      method: "POST", cache: "no-store",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text: text }),
    })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        });
      })
      .then(function () {
        box.value = "";
        status("");
        follow = true;
        load();
      })
      .catch(function (e) { sendFailed = true; status(e.message, true); })
      .then(function () {
        sending = false;
        $("chatroomSend").disabled = !live;
        box.focus();
      });
  }

  $("chatroomForm").addEventListener("submit", function (ev) { ev.preventDefault(); send(); });
  $("chatroomText").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
  });
  $("chatroomText").addEventListener("input", function () {
    if (sendFailed) { sendFailed = false; status(""); }
  });
  $("chatroomNew").addEventListener("click", toBottom);
  listEl.addEventListener("scroll", function () { if (atBottom()) $("chatroomNew").hidden = true; });

  document.addEventListener("od:tab-shown", function (ev) {
    if (ev.detail && ev.detail.name === "chat") { load(); setTimeout(toBottom, 0); }
    else clearTimeout(timer);
  });
  document.addEventListener("visibilitychange", function () {
    if (tabShown()) load();
    else clearTimeout(timer);
  });

  if (tabShown()) load();   // the page opened on this tab
})();
