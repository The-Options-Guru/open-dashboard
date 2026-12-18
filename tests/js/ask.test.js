// The ask box on the other tabs (modules/ai/web/ask.js), with the AI tab's
// own script and what they share (ai.js, common.js), on a stand-in page: the
// button shows only on a tab that offers an `ask` part, the box sends that
// tab's parts and nothing else, each tab keeps its own chat, and "Continue
// in AI tab" carries it over.
//
//   node --test "tests/js/*.test.js"
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const REPO = path.resolve(__dirname, "..", "..");
const listeners = {};
function El(tag) {
  const e = { tag, tagName: tag.toUpperCase(), children: [], hidden: false, value: "", checked: false, disabled: false,
    textContent: "", className: "", attrs: {}, on: {}, id: "",
    classes: {}, classList: { toggle(c, on) { e.classes[c] = !!on; }, add() {}, remove() {} },
    appendChild(c) { c.parent = e; e.children.push(c); return c; },
    remove() { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); },
    addEventListener(n, f) { e.on[n] = f; },
    setAttribute(k, v) { e.attrs[k] = v; }, getAttribute(k) { return e.attrs[k] || ""; },
    closest() { return panels.ai; }, focus() { focused = e; }, requestSubmit() { e.on.submit({ preventDefault() {} }); },
    all() { const out = []; (function walk(n) { n.children.forEach(c => { out.push(c); walk(c); }); })(e); return out; },
    querySelector(sel) { return e.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const all = e.all();
      let m;
      if (sel === "label") return all.filter(x => x.tag === "label");
      if (sel === "input:checked") return all.filter(x => x.tag === "input" && x.checked);
      if ((m = /^input\[value="(.+)"\]$/.exec(sel))) return all.filter(x => x.tag === "input" && x.value === m[1]);
      if ((m = /^\.([\w-]+)$/.exec(sel))) return all.filter(x => (" " + x.className + " ").includes(" " + m[1] + " "));
      return [];
    } };
  Object.defineProperty(e, "innerHTML", { set() { e.children = []; }, get() { return ""; } });
  return e;
}
let focused = null;   // eslint-disable-line no-unused-vars
const byId = {}, panels = { gex: El("section"), ai: El("section"), flow: El("section"), chain: El("section") };
Object.keys(panels).forEach(n => { panels[n].id = "panel-" + n; panels[n].hidden = n !== "gex"; });
["gex", "flow", "ai"].forEach(n => { byId["tab-" + n] = El("button"); });
byId["tab-gex"].textContent = "Exposure"; byId["tab-flow"].textContent = "Flow"; byId["tab-ai"].textContent = "AI";
const root = El("div");
const fetched = [], posted = [];
global.document = {
  getElementById: id => byId[id] || root.all().find(x => x.id === id) || (id.startsWith("ai") && id !== "aiAskOpen" ? (byId[id] = El("div")) : null),
  addEventListener(n, f) { (listeners[n] = listeners[n] || []).push(f); },
  dispatchEvent(ev) { (listeners[ev.type] || []).forEach(f => f(ev)); },
  createTextNode: t => ({ tag: "#text", textContent: t, children: [] }),
  createElement: El,
  querySelectorAll: () => [],
  querySelector: sel => sel === ".viz-root" ? root : Object.values(panels).find(p => !p.hidden) };
global.CustomEvent = function (type, init) { this.type = type; this.detail = init && init.detail; };
global.localStorage = { getItem: k => k === "od.aiModel" ? JSON.stringify({ model: "picked/model", connection: "ai" }) : k === "od.aiDetail" ? "full" : null,
  setItem() {}, removeItem() {} };
global.window = global;
global.TextDecoder = require("util").TextDecoder;
const PARTS = [
  { name: "gex", label: "Exposure", title: "t", default: true, module: "gex", ask: true,
    starters: [{ label: "Describe exposure", ask: "Describe {symbol}'s exposure." }] },
  { name: "flow", label: "Flow", title: "", default: true, module: "flow", ask: false },
  { name: "chain", label: "Chain", title: "", default: true, module: "chain", ask: true },
  { name: "news", label: "News", title: "n", default: true, module: "news", ask: false }];
// Chain offers an `ask` part too, but has no data provider: it shows a notice, not its page.
const MODULES = [{ name: "gex", missing: [] }, { name: "flow", missing: [] }, { name: "ai", missing: [] },
                 { name: "chain", missing: ["option_chains"] }];
function reply(lines) {
  const chunks = [Buffer.from(lines.map(l => JSON.stringify(l) + "\n").join(""))];
  return { ok: true, body: { getReader: () => ({ read: () => Promise.resolve(chunks.length ? { value: chunks.shift() } : { done: true }) }) } };
}
global.fetch = (url, init) => {
  if (init && init.method === "POST") {
    posted.push(JSON.parse(init.body));
    return Promise.resolve(reply([{ skipped: { model: "picked/model", error: "busy" } }, { model: "m2" },
                                  { text: "The call wall is **110**." }, { done: true }]));
  }
  fetched.push(url);
  return Promise.resolve({ ok: true, json: () => Promise.resolve(
    url.endsWith("parts") ? { parts: PARTS }
      : url === "/api/modules" ? MODULES
      : { provider: "Fake", models: ["m"], connection: "ai", context: "GEX text", tokens: 1234 }) });
};
let shown = null;
global.OpenDashboard = { selection: () => ({ symbol: "XYZ", root: "XYZW", expiration: "2030-01-18" }),
  showTab: name => { shown = name; },
  util: { el: (tag, cls, text) => { const e = El(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; },
    getJSON: url => fetch(url).then(r => r.json()) } };
byId.aiInclude = El("div"); byId.aiDetail = El("span"); byId.aiLog = El("div");
for (const f of ["common.js", "ai.js", "ask.js"]) (0, eval)(fs.readFileSync(path.join(REPO, "modules", "ai", "web", f), "utf8"));
const tick = () => new Promise(r => setTimeout(r, 30));
const text = e => [e.textContent, ...e.children.map(text)].join("");
const submit = (form, q) => { form.children[0].value = q; form.on.submit({ preventDefault() {} }); return tick(); };
const small = () => !!root.children[1].classes["ai-drawer-small"];
const show = name => {
  Object.keys(panels).forEach(n => { panels[n].hidden = n !== name; });
  document.dispatchEvent({ type: "od:tab-shown", detail: { name } });
  return tick();
};

test("the ask box: one tab's data, its own chat, carried to the AI tab", async () => {
  await tick();
  const fab = root.children[0], box = root.children[1];
  const [head, logs, starters, form, sent, foot] = box.children;
  const [title, fresh, shrink] = head.children;

  // On a tab that offers an `ask` part: the button, and nothing read yet.
  assert.deepEqual([fab.hidden, box.hidden], [false, true]);
  assert.equal(fetched.filter(u => u.includes("context") && u.includes("include=gex&")).length, 0);

  fab.on.click();
  await tick();
  assert.deepEqual([fab.hidden, box.hidden], [true, false]);
  assert.equal(head.children[0].textContent, "Ask about Exposure · XYZ XYZW 2030-01-18");
  assert.equal(fetched.filter(u => u.includes("context")).pop(),
    "/api/m/ai/context?symbol=XYZ&root=XYZW&expiration=2030-01-18&include=gex&plans=1&detail=full");
  assert.equal(sent.children[0].textContent, "What is sent to Fake");
  assert.match(sent.children[1].textContent, /about 1,234 tokens/);
  assert.equal(sent.children[2].textContent, "GEX text");
  assert.deepEqual([fresh.disabled, foot.children[0].disabled], [true, true], "nothing to clear or carry");

  // Shrunk to its title bar and back: still open, nothing read meanwhile.
  const before = fetched.length;
  shrink.on.click();
  assert.deepEqual([box.hidden, fab.hidden, small(), shrink.title], [false, true, true, "Restore"]);
  assert.equal(fetched.length, before);
  title.on.click();
  assert.deepEqual([box.hidden, small(), shrink.title], [false, false, "Minimize"]);
  await tick();

  // A question sends this tab's parts only, to the model and at the detail picked on the AI tab.
  await submit(form, "Where is the call wall?");
  assert.deepEqual(posted[0].include, ["gex"]);
  assert.deepEqual([posted[0].model, posted[0].detail, posted[0].messages.length], ["picked/model", "full", 1]);
  const log = logs.children[0];
  assert.deepEqual(log.children.slice(1).map(t => t.className + ": " + text(t)), [
    "ai-turn ai-user: Where is the call wall?",
    "ai-turn ai-assistant: The call wall is 110.Analysis, not advice. From m2.Skipped picked/model: busy"]);
  await submit(form, "And the put wall?");
  assert.equal(posted[1].messages.map(m => m.role).join(","), "user,assistant,user");

  // The tab's own starter question, asked for the symbol selected.
  assert.deepEqual(starters.children.map(b => b.textContent), ["Describe exposure"]);
  starters.children[0].on.click();
  await tick();
  assert.equal(posted[2].messages[posted[2].messages.length - 1].content, "Describe XYZ's exposure.");
  assert.deepEqual(posted[2].include, ["gex"]);

  // A tab with no `ask` part has neither; coming back finds the chat as it was.
  await show("flow");
  assert.deepEqual([fab.hidden, box.hidden], [true, true]);
  await show("gex");
  assert.deepEqual([box.hidden, log.children.length - 1], [false, 6]);

  // Nor has a tab that offers one but didn't load (no data provider).
  await show("chain");
  assert.deepEqual([fab.hidden, box.hidden], [true, true]);
  await show("gex");

  // A tab that shows one thing or another says which of its parts is on screen.
  PARTS.push({ name: "also", label: "Also", title: "", default: true, module: "gex", ask: true });
  const narrow = ev => { if (ev.detail.tab === "gex") ev.detail.parts = ["gex", "someone-elses"]; };
  document.addEventListener("ai:ask-parts", narrow);
  document.dispatchEvent({ type: "ai:ask-refresh" });
  await tick();
  assert.match(fetched.filter(u => u.includes("context")).pop(), /include=gex&/);

  // Continue in AI tab: the chat goes there, with this tab's part ticked beside the rest.
  foot.children[0].on.click();
  await tick();
  assert.deepEqual([shown, box.hidden, byId.aiLog.children.length], ["ai", true, 6]);
  byId.aiInput.value = "more";
  byId.aiForm.on.submit({ preventDefault() {} });
  await tick();
  assert.equal(posted[3].messages.length, 7);
  assert.deepEqual(posted[3].include, ["gex", "flow", "chain", "news"]);
});
