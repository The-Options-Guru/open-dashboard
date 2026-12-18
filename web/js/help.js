// The Help tab: how the app works, in one place, so the tabs keep to what's on
// screen (live status, costs, warnings). Part of the shell (js/shell.js),
// free like Connections and About.
//
// The text is web/help.md, drawn with the About tab's Markdown reader
// (js/about.js), which builds elements rather than HTML. Each "# " heading
// is a section, listed at the top; a click there scrolls to it. A section's
// id is its heading in lowercase with dashes (help-recorder), and a "## "
// heading's adds its own to its section's (help-recorder-stored-tape).
//
// A tab points into it with a "?" button: <button class="help-q"
// data-help="help-recorder-stored-tape">?</button>. A click steps to the
// Help tab (Back returns) and scrolls to that heading.

(function () {
  "use strict";
  var el = OpenDashboard.util.el;

  var ready = null;   // resolves once the text is on the page

  function slug(text) {
    return text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  }

  function mount(panel) {
    ready = fetch("/help.md", { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.text();
      })
      .then(function (text) {
        panel.textContent = "";
        var t = el("h2", "section-title");
        t.appendChild(el("span", null, "Help"));
        panel.appendChild(t);

        var card = el("div", "chart-card about-card");
        var body = window.ODAbout.markdown(text, false);
        var contents = el("ul", "help-contents");
        var section = "help";
        Array.prototype.slice.call(body.querySelectorAll("h3, h4")).forEach(function (h) {
          if (h.tagName === "H4") {
            h.id = section + "-" + slug(h.textContent);
            return;
          }
          section = h.id = "help-" + slug(h.textContent);
          var link = el("button", "help-link", h.textContent);
          link.type = "button";
          link.addEventListener("click", function () { h.scrollIntoView({ behavior: "smooth", block: "start" }); });
          contents.appendChild(el("li")).appendChild(link);
        });
        card.appendChild(contents);
        card.appendChild(body);
        panel.appendChild(card);
      })
      .catch(function (e) {
        panel.textContent = "";
        panel.appendChild(el("p", "hint", "Couldn't load the help (" + e.message + ")."));
      });
    return ready;
  }

  // The Help tab, at one heading.
  function open(id) {
    window.OpenDashboard.showTab("help");
    (ready || Promise.resolve()).then(function () {
      var h = document.getElementById(id);
      if (h) h.scrollIntoView({ block: "start" });
    });
  }

  document.addEventListener("click", function (ev) {
    var q = ev.target.closest && ev.target.closest("[data-help]");
    if (!q) return;
    ev.preventDefault();
    open(q.getAttribute("data-help"));
  });

  window.ODHelp = { mount: mount, open: open };
})();
