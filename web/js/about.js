// The terms: shown before anything else on first run, until the user
// agrees to them, and always on the About tab. Part of the shell
// (js/shell.js); the routes are server/about.py.
//
// LICENSE.md is drawn with a small Markdown reader covering what it uses
// (headings, paragraphs, "- " lists, **bold**, *italic*), building elements
// rather than HTML so nothing in the file can run as markup.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  function inline(parent, text) {
    text.split(/(\*\*[^*]+\*\*|\*[^*]+\*)/).forEach(function (part) {
      if (/^\*\*[^*]+\*\*$/.test(part)) parent.appendChild(el("strong", null, part.slice(2, -2)));
      else if (/^\*[^*]+\*$/.test(part)) parent.appendChild(el("em", null, part.slice(1, -1)));
      else if (part) parent.appendChild(document.createTextNode(part));
    });
  }

  // `untitled`: leave out the file's own top heading, where the page has one.
  function markdown(text, untitled) {
    var out = el("div", "about-text");
    text = text.replace(/\r\n/g, "\n");
    if (untitled) text = text.replace(/^\s*# [^\n]*\n/, "");
    text.split(/\n\s*\n/).forEach(function (block) {
      var lines = block.split("\n").filter(function (l) { return l.trim(); });
      if (!lines.length) return;
      var m = /^(#{1,3})\s+(.*)$/.exec(lines[0]);
      if (m) {
        out.appendChild(el(m[1].length === 1 ? "h3" : "h4", null, m[2]));
        lines = lines.slice(1);
        if (!lines.length) return;
      }
      if (/^- /.test(lines[0])) {
        var items = [];   // each item's text; indented lines continue the one before
        lines.forEach(function (l) {
          if (/^- /.test(l)) items.push(l.slice(2));
          else if (items.length) items[items.length - 1] += " " + l.trim();
        });
        var ul = el("ul");
        items.forEach(function (t) { inline(ul.appendChild(el("li")), t); });
        out.appendChild(ul);
        return;
      }
      var p = el("p");
      inline(p, lines.map(function (l) { return l.trim(); }).join(" "));
      out.appendChild(p);
    });
    return out;
  }

  function post(url, body, method) {
    return fetch(url, {
      method: method || "POST", cache: "no-store",
      headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || "HTTP " + r.status);
        return j;
      });
    });
  }

  // First run: the terms and an acknowledgement, in `container`. Resolves once the user has agreed.
  function gate(container, about) {
    return new Promise(function (resolve) {
      var box = el("div", "chart-card about-gate");
      box.appendChild(el("p", "about-welcome", "Welcome to Open Dashboard. Before you start, please read this."));
      box.appendChild(markdown(about.license));

      var agree = el("label", "about-agree");
      var check = el("input");
      check.type = "checkbox";
      agree.appendChild(check);
      agree.appendChild(document.createTextNode(" I agree to these terms."));
      box.appendChild(agree);

      var go = el("button", "od-button od-primary", "Continue");
      go.type = "button";
      go.disabled = true;
      var msg = el("p", "conn-message");
      check.addEventListener("change", function () { go.disabled = !check.checked; });
      go.addEventListener("click", function () {
        go.disabled = true;
        post("/api/about/acknowledge", { version: about.version })
          .then(function () { box.remove(); resolve(); })
          .catch(function (e) {
            msg.textContent = e.message;
            msg.className = "conn-message error";
            go.disabled = !check.checked;
          });
      });
      var bar = el("div", "about-bar");
      bar.appendChild(go);
      box.appendChild(bar);
      box.appendChild(msg);
      container.appendChild(box);
      check.focus();
    });
  }

  function place(label, value) {
    var row = el("tr");
    row.appendChild(el("td", null, label));
    row.appendChild(el("td", "about-path", value));
    return row;
  }

  // The Discord sign-in for the members' chat (server/license.py), with
  // signing out when signed in.
  var LICENSE = {
    none: "Not signed in: members of our Discord server sign in on the Chat tab",
    invalid: "Not signed in: the saved sign-in isn't valid",
    other_pc: "Not signed in: the saved sign-in is for another computer",
    newer_version: "Not signed in: this version came out after you signed in here; sign in again",
    expired: "Not signed in: the app couldn't recheck your membership lately; connect to the internet, or sign in again",
    not_member: "Not signed in: your Discord account no longer has a member role",
    not_in_server: "Not signed in: your Discord account isn't in the server",
  };

  // Where to support the project and join our Discord (server/about.py).
  function supportCard(support, discord) {
    var card = el("div", "chart-card about-card");
    card.appendChild(el("p", null, "Open Dashboard is free, open source and built by one person. If it " +
      "helps your trading, supporting it keeps it going: new connections, new tabs and fixes. Our " +
      "Discord is where to ask questions, share setups and hear about new versions."));
    var bar = el("div", "about-bar");
    [[support, "Support the project", true], [discord, "Join our Discord", false]].forEach(function (b) {
      if (!b[0]) return;
      var link = el("a", "od-button" + (b[2] ? " od-primary" : ""), b[1]);
      link.href = b[0];
      link.target = "_blank";
      link.rel = "noopener";
      link.style.textDecoration = "none";
      link.style.marginRight = "8px";
      bar.appendChild(link);
    });
    card.appendChild(bar);
    return card;
  }

  function discordRow(lic) {
    var row = el("tr");
    row.appendChild(el("td", null, "Discord"));
    var cell = el("td");
    // A supporter has a Patreon role in the Discord server (the license token's `supporter`).
    cell.appendChild(el("span", null, lic.source === "license"
      ? (lic.supporter ? "Signed in as a supporter, thank you" : "Signed in for the members' chat") +
        "; membership " + (lic.until ? "last checked " : "checked ") +
        new Date(lic.since * 1000).toLocaleDateString()
      : LICENSE[lic.source] || "Not signed in"));
    if (lic.source === "license") {
      var out = el("button", "od-button", "Sign out");
      out.type = "button";
      out.style.marginLeft = "12px";
      out.addEventListener("click", function () {
        out.disabled = true;
        post("/api/license/signout", {}).then(function () { location.reload(); })
          .catch(function () { out.disabled = false; });
      });
      cell.appendChild(out);
    }
    row.appendChild(cell);
    return row;
  }

  function copyText(text, box) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () { return copyFrom(box); });
    }
    return copyFrom(box);
  }

  function copyFrom(box) {
    box.focus();
    box.select();
    return document.execCommand("copy") ? Promise.resolve() : Promise.reject(new Error("couldn't copy"));
  }

  // Getting help: the diagnostics to paste into a message (server/diagnostics.py),
  // shown as well as copied so it's plain what's being sent, and the logs folder.
  function helpCard() {
    var card = el("div", "chart-card about-card");
    card.appendChild(el("p", null, "Something not working? Copy the diagnostics and paste them into your " +
      "message: the version, the operating system, which services are connected and the app's recent log. " +
      "No keys or passwords are included."));
    var bar = el("div", "about-bar");
    var copy = el("button", "od-button od-primary", "Copy diagnostics");
    copy.type = "button";
    var open = el("button", "od-button", "Open logs folder");
    open.type = "button";
    open.style.marginLeft = "8px";
    bar.appendChild(copy);
    bar.appendChild(open);
    card.appendChild(bar);
    var msg = el("p", "conn-message");
    card.appendChild(msg);
    var box = el("textarea", "about-diagnostics");
    box.readOnly = true;
    box.hidden = true;
    box.rows = 12;
    card.appendChild(box);

    function say(text, error) {
      msg.textContent = text;
      msg.className = "conn-message" + (error ? " error" : "");
    }
    copy.addEventListener("click", function () {
      copy.disabled = true;
      fetch("/api/about/diagnostics", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          box.value = j.text;
          box.hidden = false;
          return copyText(j.text, box);
        })
        .then(function () { say("Copied. Paste it into your message."); },
              function (e) { say(box.hidden ? e.message : "Couldn't copy: select the text below and copy it.", true); })
        .then(function () { copy.disabled = false; });
    });
    open.addEventListener("click", function () {
      post("/api/about/open-logs", {}).then(function () { say(""); }, function (e) { say(e.message, true); });
    });
    return card;
  }

  // Removing the user's keys and data (server/forget.py): what the Windows
  // uninstaller offers, and on a Mac, which has none, the way to. Asked twice,
  // then the app closes and the removing happens once it has.
  function removeCard(about) {
    var card = el("div", "chart-card about-card");
    card.appendChild(el("p", null, "Remove my keys and data: the keys of your saved connections, and " +
      "everything in your folder (" + about.where.folder + "): settings, stored data, the recorder's " +
      "tape and your own indicators. The app closes to do it. The Discord sign-in stays; sign out above " +
      "for that."));
    var bar = el("div", "about-bar");
    var ask = el("button", "od-button conn-remove", "Remove my keys and data…");
    ask.type = "button";
    var yes = el("button", "od-button od-primary", "Yes, remove them and close");
    yes.type = "button";
    yes.hidden = true;
    var no = el("button", "od-button", "Cancel");
    no.type = "button";
    no.hidden = true;
    no.style.marginLeft = "8px";
    [ask, yes, no].forEach(function (b) { bar.appendChild(b); });
    card.appendChild(bar);
    var msg = el("p", "conn-message");
    card.appendChild(msg);

    function asking(on) {
      ask.hidden = on;
      yes.hidden = no.hidden = !on;
      msg.textContent = on ? "This can't be undone." : "";
      msg.className = "conn-message" + (on ? " error" : "");
    }
    ask.addEventListener("click", function () { asking(true); });
    no.addEventListener("click", function () { asking(false); });
    yes.addEventListener("click", function () {
      yes.disabled = no.disabled = true;
      post("/api/about/forget", { confirm: "remove" }).then(function () {
        msg.textContent = "Removing once the app has closed. You can close this page.";
        msg.className = "conn-message";
      }, function (e) {
        msg.textContent = e.message;
        yes.disabled = no.disabled = false;
      });
    });
    return card;
  }

  // A newer version (server/updates.py): said here and by a dot on the About
  // tab, downloaded and installed only when asked. Hidden in a copy that
  // doesn't look for one (run from source, or told not to).
  function updatesCard() {
    var card = el("div", "chart-card about-card");
    card.hidden = true;
    var line = el("p");
    var notes = el("div");
    var bar = el("div", "about-bar");
    var msg = el("p", "conn-message");
    // Looking by itself (server/updates.py set_auto): the privacy note's off switch.
    var autoRow = el("label", "about-auto");
    var autoBox = el("input");
    autoBox.type = "checkbox";
    autoRow.appendChild(autoBox);
    autoRow.appendChild(document.createTextNode(" Look for new versions by itself, at start and every few " +
      "hours. It sends nothing about you: only which system (Windows, Mac or Linux) it's for."));
    autoBox.addEventListener("change", function () {
      autoBox.disabled = true;
      post("/api/updates/auto", { enabled: autoBox.checked }, "PUT").then(draw, function () { refresh(); });
    });
    [line, notes, bar, msg, autoRow].forEach(function (n) { card.appendChild(n); });
    var timer = null;
    var shown = "";   // the version whose notes are drawn

    function button(text, primary, fn) {
      var b = el("button", "od-button" + (primary ? " od-primary" : ""), text);
      b.type = "button";
      if (bar.firstChild) b.style.marginLeft = "8px";
      b.addEventListener("click", function () { b.disabled = true; fn(); });
      bar.appendChild(b);
      return b;
    }

    // The installer in the member's browser, to run by hand.
    function open(url) {
      if (window.pywebview && window.pywebview.api) window.pywebview.api.open_url(url);
      else window.open(url, "_blank", "noopener");
    }

    function act(url) {
      post(url, {}).then(draw, function (e) {
        refresh();
        msg.textContent = e.message;
        msg.className = "conn-message error";
      });
    }

    function draw(s) {
      var tab = document.getElementById("tab-about");
      var a = s.available;
      if (tab) {
        tab.classList.toggle("tab-update", Boolean(a));
        tab.title = a ? "Version " + a.version + " is available" : "";
      }
      card.hidden = !s.enabled && !a && !s.failed;
      autoRow.hidden = !s.enabled;
      autoBox.checked = s.auto !== false;
      autoBox.disabled = false;
      bar.textContent = "";
      msg.textContent = s.error || "";
      msg.className = "conn-message" + (s.error ? " error" : "");
      if (!a || shown !== a.version) {
        notes.textContent = "";
        shown = a ? a.version : "";
        if (a && a.notes) notes.appendChild(markdown(a.notes));
      }
      clearTimeout(timer);
      timer = setTimeout(refresh, s.phase === "downloading" ? 1000 : 30 * 60 * 1000);

      if (!a) {
        line.textContent = s.failed
          ? "The update to version " + s.failed.version + " didn't install: this is still version " + s.current +
            ". The computer may have blocked it. Download it and install it yourself."
          : "Version " + s.current + " is the newest." +
            (s.checkedAt ? " Last checked " + new Date(s.checkedAt * 1000).toLocaleString() + "." : "");
        if (s.failed) button("Download version " + s.failed.version, true, function () { open(s.failed.url); refresh(); });
        button("Check now", false, function () { act("/api/updates/check"); });
        if (s.problem && !s.error) msg.textContent = "The last check didn't work: " + s.problem + ".";
        return;
      }
      var size = " (" + Math.max(1, Math.round(a.size / 1e6)) + " MB)";
      var name = "Version " + a.version;
      if (!s.canInstall) {
        line.textContent = name + " is available" + size + ". Download it, close the app, and install it " +
          "the way you first did; your settings, keys and data stay.";
        button("Download " + name.toLowerCase(), true, function () { open(a.url); refresh(); });
      } else if (s.phase === "downloading") {
        line.textContent = "Downloading " + name.toLowerCase() + "… " + Math.floor(100 * s.done / a.size) + "%";
      } else if (s.phase === "ready") {
        line.textContent = name + " is ready to install. The app closes, installs it and reopens, in about a " +
          "minute; your settings, keys and data stay." +
          (s.recording ? " The recorder is running and stops while the app is closed." : "");
        button("Restart and update", true, function () { act("/api/updates/install"); });
      } else if (s.phase === "installing") {
        line.textContent = "Installing " + name.toLowerCase() + ": the app closes now and reopens when it's done.";
      } else {
        var failedBefore = s.failed && s.failed.version === a.version;
        line.textContent = failedBefore
          ? name + " didn't install last time: this is still version " + s.current + ". The computer may " +
            "have blocked it. Try again, or download it and install it yourself."
          : name + " is available" + size + ". This is version " + s.current + ".";
        button(s.phase === "failed" || failedBefore ? "Try again" : "Download update", true,
               function () { act("/api/updates/download"); });
        if (s.phase === "failed" || failedBefore) {
          button("Download it yourself", false, function () { open(a.url); refresh(); });
        }
      }
    }

    function refresh() {
      fetch("/api/updates", { cache: "no-store" }).then(function (r) { return r.json(); })
        .then(draw, function () { /* the app is closing, or try again later */ });
    }
    document.addEventListener("od:tab-shown", function (ev) {
      if (ev.detail.name === "about") refresh();
    });
    refresh();
    return card;
  }

  // Watching from a phone (server/phone.py): the switch, pairing by QR
  // code, and the paired phones.
  var KINDS = { tailscale: "Tailscale: at home and away", home: "home network", other: "network" };

  function qrSvg(rows) {
    var n = rows.length, q = 4;   // q: the quiet zone readers need around it
    var svg = OpenDashboard.util.svgEl("svg", {
      viewBox: "0 0 " + (n + 2 * q) + " " + (n + 2 * q), width: 220, height: 220,
      "shape-rendering": "crispEdges", class: "phone-qr", role: "img", "aria-label": "Pairing code" });
    svg.appendChild(OpenDashboard.util.svgEl("rect", {
      x: 0, y: 0, width: n + 2 * q, height: n + 2 * q, fill: "#fff" }));
    var d = "";
    rows.forEach(function (row, y) {
      for (var x = 0; x < row.length; x++) if (row[x] === "1") d += "M" + (x + q) + " " + (y + q) + "h1v1h-1z";
    });
    svg.appendChild(OpenDashboard.util.svgEl("path", { d: d, fill: "#000" }));
    return svg;
  }

  function when(s) {
    return s ? new Date(s * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
  }

  function phoneCard(lic) {
    var wrap = el("div");
    var h = el("h2", "section-title");
    h.style.marginTop = "24px";
    h.appendChild(el("span", null, "Watch from your phone"));
    var q = el("button", "help-q", "?");
    q.type = "button";
    q.title = "Pairing, and watching away from home (Help)";
    q.setAttribute("aria-label", "Help");
    q.setAttribute("data-help", "help-watching-from-your-phone");
    h.appendChild(q);
    wrap.appendChild(h);
    var card = el("div", "chart-card about-card");
    wrap.appendChild(card);
    card.appendChild(el("p", null, "Paired phones can watch every tab in their own browser: on your home " +
      "Wi-Fi, or away from home over Tailscale (on this computer or on your router). A phone can only " +
      "watch: settings, connections and keys, Ask AI and chat messages stay on this computer. " +
      "Nothing goes through any server of ours."));
    var line = el("p");
    var bar = el("div", "about-bar");
    var pairing = el("div", "phone-pairing");
    var list = el("div");
    var msg = el("p", "conn-message");
    [line, bar, pairing, list, msg].forEach(function (n) { card.appendChild(n); });
    var state = null, poll = null, chosen = "", pairedBefore = 0;

    function fail(e) { msg.textContent = e.message; msg.className = "conn-message error"; }
    function say(text) { msg.textContent = text; msg.className = "conn-message"; }

    function refresh() {
      return fetch("/api/phone", { cache: "no-store" }).then(function (r) { return r.json(); })
        .then(draw).catch(function () { /* next time */ });
    }

    function stopPairing() {
      if (poll) clearInterval(poll);
      poll = null;
      pairing.textContent = "";
    }

    function startPairing() {
      say("");
      post("/api/phone/pair", { address: chosen }).then(function (r) {
        pairing.textContent = "";
        pairing.appendChild(qrSvg(r.qr));
        var side = el("div", "phone-pairing-text");
        side.appendChild(el("p", null, "Scan this with your phone's camera. It works once, for the next " +
          Math.round(r.expiresIn / 60) + " minutes."));
        side.appendChild(el("p", null, "Or type this address in the phone's browser. To pair another " +
          "computer running Open Dashboard, paste it on that computer's About tab, under Recordings " +
          "from another computer."));
        side.appendChild(el("code", "about-path phone-link", r.url));
        var copy = el("button", "od-button", "Copy address");
        copy.type = "button";
        copy.style.marginRight = "8px";
        copy.addEventListener("click", function () {
          navigator.clipboard.writeText(r.url).then(function () { copy.textContent = "Copied"; },
            function () { copy.textContent = "Select it and copy"; });
        });
        side.appendChild(copy);
        var cancel = el("button", "od-button", "Cancel");
        cancel.type = "button";
        cancel.addEventListener("click", stopPairing);
        side.appendChild(cancel);
        pairing.appendChild(side);
        pairedBefore = state.phones.length;
        var ends = Date.now() + r.expiresIn * 1000;
        if (poll) clearInterval(poll);
        poll = setInterval(function () {
          if (Date.now() > ends) { stopPairing(); say("The pairing code ran out. Pair again when ready."); return; }
          refresh();
        }, 2000);
      }, fail);
    }

    function draw(s) {
      state = s;
      line.textContent = !s.enabled ? "Phone access is off. Nothing on the network can reach Open Dashboard."
        : s.error ? "Phone access is on, but " + s.error + ". Set another under [phone] port in settings.toml."
        : s.listening ? "Phone access is on: listening on port " + s.port + ". If a phone can't connect, " +
          "see \"If it doesn't connect\" in Help (the ? above)."
        : "Phone access is on: starting…";
      bar.textContent = "";
      var toggle = el("button", "od-button" + (s.enabled ? "" : " od-primary"),
                      s.enabled ? "Turn off phone access" : "Turn on phone access");
      toggle.type = "button";
      toggle.addEventListener("click", function () {
        toggle.disabled = true;
        stopPairing();
        post("/api/phone", { enabled: !s.enabled }, "PUT").then(draw, function (e) { fail(e); refresh(); });
      });
      bar.appendChild(toggle);
      if (s.enabled && s.listening) {
        if (!s.addresses.length) {
          bar.appendChild(el("span", "conn-message", "  This computer has no network address right now."));
        } else {
          var pick = el("select");
          pick.style.marginLeft = "8px";
          pick.setAttribute("aria-label", "Address the phone uses");
          s.addresses.forEach(function (a) {
            var o = el("option", null, a.address + " (" + (KINDS[a.kind] || a.kind) + ")");
            o.value = a.address;
            pick.appendChild(o);
          });
          if (s.addresses.some(function (a) { return a.address === chosen; })) pick.value = chosen;
          chosen = pick.value;
          var open = el("div", "conn-message");
          var warn = function () {
            var a = s.addresses.filter(function (x) { return x.address === chosen; })[0];
            open.textContent = a && a.kind !== "tailscale"
              ? "Not encrypted at this address: someone else on the same network could watch along " +
                "(watch only; no keys or settings). A Tailscale address is encrypted."
              : "";
          };
          pick.addEventListener("change", function () { chosen = pick.value; stopPairing(); warn(); });
          bar.appendChild(pick);
          var go = el("button", "od-button od-primary", "Pair a phone");
          go.type = "button";
          go.style.marginLeft = "8px";
          go.addEventListener("click", startPairing);
          bar.appendChild(go);
          bar.appendChild(open);
          warn();
        }
      }
      if (!s.enabled) stopPairing();
      if (poll && s.phones.length > pairedBefore) {
        stopPairing();
        say("Paired: " + s.phones[s.phones.length - 1].name + ".");
      }
      list.textContent = "";
      if (s.phones.length) {
        var table = el("table", "conn-table");
        s.phones.forEach(function (p) {
          var row = el("tr");
          row.appendChild(el("td", null, p.name));
          row.appendChild(el("td", "about-path", p.address + " · paired " + when(p.paired) +
            " · last seen " + when(p.seen)));
          var cell = el("td");
          var rm = el("button", "od-button", "Remove");
          rm.type = "button";
          rm.addEventListener("click", function () {
            rm.disabled = true;
            post("/api/phone/" + encodeURIComponent(p.id), {}, "DELETE").then(draw, fail);
          });
          cell.appendChild(rm);
          row.appendChild(cell);
          table.appendChild(row);
        });
        list.appendChild(table);
      }
    }

    document.addEventListener("od:tab-shown", function (ev) {
      if (ev.detail.name === "about" && !poll) refresh();
    });
    refresh();
    return wrap;
  }

  // Recordings from another computer (server/remote.py): pairing with the
  // computer that records, the switch, and forgetting it.
  var REMOTE_STATUS = {
    ok: "connected",
    not_paired: "it doesn't know this computer any more: forget it and pair again",
    unreachable: "can't reach it right now",
    error: "it answered with an error",
  };

  function remoteCard() {
    var wrap = el("div");
    var h = el("h2", "section-title");
    h.style.marginTop = "24px";
    h.appendChild(el("span", null, "Recordings from another computer"));
    var hint = el("span", "hint", "");
    h.appendChild(hint);
    var q = el("button", "help-q", "?");
    q.type = "button";
    q.title = "Recording on one computer and watching on another (Help)";
    q.setAttribute("aria-label", "Help");
    q.setAttribute("data-help", "help-recording-on-another-computer");
    h.appendChild(q);
    wrap.appendChild(h);
    var card = el("div", "chart-card about-card");
    wrap.appendChild(card);
    card.appendChild(el("p", null, "Let a computer that stays on (an old laptop, a Linux box) do the " +
      "recording, and watch here. The Flow tab, GEX history, the AI's recorded data and the Chain tab's " +
      "open interest change then come from that computer, and the Recorder tab runs its recorder. Live " +
      "data still comes from this computer's own connections. Only for your own computers: passing " +
      "market data on to someone else isn't allowed by the data services."));
    var line = el("p");
    var bar = el("div", "about-bar");
    var msg = el("p", "conn-message");
    [line, bar, msg].forEach(function (n) { card.appendChild(n); });

    function fail(e) { msg.textContent = e.message; msg.className = "conn-message error"; }

    function button(text, primary, onClick) {
      var b = el("button", "od-button" + (primary ? " od-primary" : ""), text);
      b.type = "button";
      b.style.marginRight = "8px";
      b.addEventListener("click", function () { b.disabled = true; msg.textContent = ""; onClick(b); });
      bar.appendChild(b);
      return b;
    }

    // The other tabs hold what they loaded from the old source: start them over.
    function reload() { location.reload(); }

    function unpaired() {
      hint.textContent = "";
      line.textContent = "On the computer that records: About tab, turn on phone access, choose Pair a " +
        "phone, then Copy address. Paste that address here.";
      bar.textContent = "";
      var input = el("input");
      input.type = "text";
      input.placeholder = "http://192.168.1.20:8788/pair?code=…";
      input.setAttribute("aria-label", "Pairing address from the other computer");
      input.style.minWidth = "320px";
      input.style.marginRight = "8px";
      bar.appendChild(input);
      var go = button("Pair", true, function (b) {
        post("/api/remote/pair", { link: input.value }).then(reload, function (e) { b.disabled = false; fail(e); });
      });
      input.addEventListener("keydown", function (ev) { if (ev.key === "Enter") go.click(); });
    }

    function draw(st) {
      if (!st.configured) return unpaired();
      hint.textContent = st.host;
      var said = st.status ? " (" + (REMOTE_STATUS[st.status] || st.status) + ")." : ".";
      line.textContent = st.enabled
        ? "On: this computer shows " + st.host + "'s recordings and runs its recorder" + said +
          " This computer's own recorder is paused."
        : "Off: this computer shows and records its own" + said;
      bar.textContent = "";
      button(st.enabled ? "Use this computer's recordings" : "Use " + st.host + "'s recordings", !st.enabled,
        function (b) {
          post("/api/remote", { enabled: !st.enabled }, "PUT").then(reload, function (e) { b.disabled = false; fail(e); });
        });
      if (st.from === "app") {
        button("Forget " + st.host, false, function (b) {
          post("/api/remote", {}, "DELETE").then(reload, function (e) { b.disabled = false; fail(e); });
        });
      } else {
        bar.appendChild(el("span", "conn-message", "Set in settings.toml ([remote])."));
      }
    }

    // A phone watching gets a refusal: no card there.
    fetch("/api/remote", { cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); }).then(draw)
      .catch(function () { wrap.textContent = ""; });
    return wrap;
  }

  // The About tab.
  function mount(panel) {
    function json(url) {
      return fetch(url, { cache: "no-store" }).then(function (r) { return r.json(); });
    }
    return Promise.all([json("/api/about"), json("/api/license")]).then(function (got) {
      var about = got[0];
      panel.textContent = "";
      var t = el("h2", "section-title");
      t.appendChild(el("span", null, "About Open Dashboard"));
      t.appendChild(el("span", "hint", "Version " + about.appVersion));
      panel.appendChild(t);

      var intro = el("div", "chart-card about-card");
      intro.appendChild(el("p", null, "A local trading workstation, without the trading. It runs on this " +
        "computer and brings together the data services you already subscribe to, using your own " +
        "accounts. Free and open source (GNU GPL v3). Nothing leaves this computer except the calls to " +
        "those services, the Discord sign-in and members' chat if you use them, and a look for a newer " +
        "version of the app."));
      intro.appendChild(el("p", "hint", "An independent project: not affiliated with, endorsed by or sponsored " +
        "by any broker, data provider, exchange or AI provider it connects to. Their names and trademarks " +
        "belong to their owners."));
      var table = el("table", "conn-table");
      table.appendChild(place("Your folder", about.where.folder));
      // settings.toml is optional: listed only where there is one.
      table.appendChild(place("Settings", about.where.settingsExists ? about.where.settings
        : "None (optional, for advanced settings; everything else is set in the app)"));
      table.appendChild(place("Connections", about.where.connections));
      table.appendChild(place("Keys", about.where.keys));
      table.appendChild(place("Stored data", about.where.database));
      table.appendChild(discordRow(got[1]));
      intro.appendChild(table);
      panel.appendChild(intro);
      if (about.support || about.discord) panel.appendChild(supportCard(about.support, about.discord));
      panel.appendChild(updatesCard());
      panel.appendChild(helpCard());
      panel.appendChild(removeCard(about));
      panel.appendChild(phoneCard(got[1]));
      panel.appendChild(remoteCard());

      var l = el("h2", "section-title");
      l.style.marginTop = "24px";
      l.appendChild(el("span", null, "Terms"));
      if (about.acknowledgedAt) {
        l.appendChild(el("span", "hint", "You agreed on " +
          new Date(about.acknowledgedAt).toLocaleDateString()));
      }
      panel.appendChild(l);
      var terms = el("div", "chart-card about-card");
      terms.appendChild(markdown(about.license, true));
      panel.appendChild(terms);
      panel.appendChild(noticesCard());
    });
  }

  // THIRD-PARTY-NOTICES.txt, which the terms point to: in the
  // installed app's own folder, so shown here. Fetched on asking (~140 KB).
  function noticesCard() {
    var wrap = el("div");
    var n = el("h2", "section-title");
    n.style.marginTop = "24px";
    n.appendChild(el("span", null, "Third-party notices"));
    wrap.appendChild(n);
    var card = el("div", "chart-card about-card");
    card.appendChild(el("p", null, "The open-source components Open Dashboard includes, and their licenses."));
    var show = el("button", "od-button", "Show notices");
    show.type = "button";
    show.addEventListener("click", function () {
      show.disabled = true;
      fetch("/api/about/notices", { cache: "no-store" }).then(function (r) {
        if (!r.ok) throw new Error();
        return r.text();
      }).then(function (text) {
        show.remove();
        card.appendChild(el("pre", "about-notices", text));
      }).catch(function () {
        show.remove();
        card.appendChild(el("p", null, "The notices aren't in this copy: they come with the installed app."));
      });
    });
    card.appendChild(show);
    wrap.appendChild(card);
    return wrap;
  }

  // markdown: also the Help tab's reader (js/help.js).
  window.ODAbout = { gate: gate, mount: mount, markdown: markdown };
})();
