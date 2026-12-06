// Used by tests/test_web_menus.py: runs web/index.html + app.js in jsdom with a stand-in
// server; checks the sort menu and the card menu move focus in and back.
const fs = require("fs"), path = require("path");
const { JSDOM } = require(process.argv[2] + "/node_modules/jsdom");
const root = process.argv[3];
const html = fs.readFileSync(path.join(root, "web/index.html"), "utf8").replace(/<script[^>]*src=[^>]*><\/script>/g, "");
const dom = new JSDOM(html, { url: "http://127.0.0.1:21456/ui/", runScripts: "outside-only", pretendToBeVisual: true });
const w = dom.window;
const D = { id: "t1", name: "a.zip", status: "Paused", percent: 40, totalBytes: 10, doneBytes: 4, added: 1, category: "Compressed" };
w.fetch = async (p) => ({ ok: true, status: 200, json: async () =>
  p.includes("/api/session") ? { enabled: true, hasPassword: true, authed: true }
  : p.includes("/api/downloads") ? { downloads: [D] } : {} });
w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: () => () => ({}) });
w.eval(fs.readFileSync(path.join(root, "web/app.js"), "utf8"));
const tick = () => new Promise((r) => w.setTimeout(r, 50));
(async () => {
  await tick(); await tick();
  const $ = (id) => w.document.getElementById(id);
  const act = () => w.document.activeElement;
  const say = (el) => el === w.document.body ? "body" : (el.id || el.dataset.act || el.dataset.sort || el.textContent.trim().slice(0, 20));
  const sortBtn = $("sortBtn"); sortBtn.focus(); sortBtn.click(); await tick();
  console.log("sort open: menu shown", !$("sortMenu").hidden, "focus ->", say(act()), "role", $("sortMenu").getAttribute("role"));
  w.document.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape" })); await tick();
  console.log("sort Esc: hidden", $("sortMenu").hidden, "focus ->", say(act()));
  sortBtn.click(); await tick(); act().click(); await tick();
  console.log("sort pick: hidden", $("sortMenu").hidden, "focus ->", say(act()));
  const more = w.document.querySelector('[data-act="more"]');
  if (!more) { console.log("no more button"); process.exit(0); }
  more.focus(); more.click(); await tick();
  console.log("card menu open: shown", !$("cardMenu").hidden, "focus ->", say(act()), "role", $("cardMenu").getAttribute("role"));
  w.document.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape" })); await tick();
  console.log("card menu Esc: hidden", $("cardMenu").hidden, "focus ->", say(act()));
  // which filter is on, as a screen reader hears it (test_web_filters_a11y.py)
  w.document.querySelector('.chip[data-state="paused"]').click(); await tick();
  console.log("chips pressed:", [...$("chips").children].map((c) => c.dataset.state + "=" + c.getAttribute("aria-pressed")).join(" "));
  const rows = [...$("nav").children];
  rows[1].click(); await tick();
  console.log("nav current:", rows.filter((r) => r.getAttribute("aria-current") === "true").map((r) => r.dataset.cat).join(","));
  // each card's checkbox, progress bar and buttons carry the file's name
  const card = w.document.querySelector(".card");
  if (card) {
    const pick = card.querySelector(".pick"), track = card.querySelector('[role="progressbar"]');
    console.log("card names:", pick.getAttribute("aria-label"), "|", track && track.getAttribute("aria-label"), "|",
      [...card.querySelectorAll(".act button")].map((b) => b.getAttribute("aria-label")).join(", "));
  }
  process.exit(0);
})();
