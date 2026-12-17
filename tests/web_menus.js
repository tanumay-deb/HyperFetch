// The web page (web/index.html + app.js) in jsdom with a stand-in server: its
// menus take focus and give it back, the filter that is on is said, each card's
// controls name its file. Checks itself and exits 1 on a miss, so CI's extension
// job runs it (it has node and jsdom); tests/test_web_menus.py,
// test_web_filters_a11y.py and test_web_card_names.py read its lines too.
//   node tests/web_menus.js <folder holding node_modules/jsdom> <repo root>
const fs = require("fs"), path = require("path");
const { JSDOM } = require(path.resolve(process.argv[2], "node_modules", "jsdom"));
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
const lines = [];
const log = (...a) => { const s = a.map(String).join(" "); lines.push(s); console.log(s); };
const WANT = [
  "sort open: menu shown true focus -> Added role null",
  "sort Esc: hidden true focus -> sortBtn",
  "sort pick: hidden true focus -> sortBtn",
  "card menu open: shown true focus -> Resume role null",
  "card menu Esc: hidden true focus -> more",
  "chips pressed: all=false active=false paused=true done=false failed=false",
  "nav current: Compressed",
  "card names: Select a.zip | a.zip | Resume a.zip, Remove from list a.zip, More actions a.zip",
  "net wait: 4 B / 10 B · Waiting for the internet…",
];
(async () => {
  await tick(); await tick();
  const $ = (id) => w.document.getElementById(id);
  const act = () => w.document.activeElement;
  const say = (el) => el === w.document.body ? "body" : (el.id || el.dataset.act || el.dataset.sort || el.textContent.trim().slice(0, 20));
  const sortBtn = $("sortBtn"); sortBtn.focus(); sortBtn.click(); await tick();
  log("sort open: menu shown", !$("sortMenu").hidden, "focus ->", say(act()), "role", $("sortMenu").getAttribute("role"));
  w.document.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape" })); await tick();
  log("sort Esc: hidden", $("sortMenu").hidden, "focus ->", say(act()));
  sortBtn.click(); await tick(); act().click(); await tick();
  log("sort pick: hidden", $("sortMenu").hidden, "focus ->", say(act()));
  const more = w.document.querySelector('[data-act="more"]');
  if (more) {
    more.focus(); more.click(); await tick();
    log("card menu open: shown", !$("cardMenu").hidden, "focus ->", say(act()), "role", $("cardMenu").getAttribute("role"));
    w.document.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape" })); await tick();
    log("card menu Esc: hidden", $("cardMenu").hidden, "focus ->", say(act()));
  }
  // which filter is on, as a screen reader hears it
  w.document.querySelector('.chip[data-state="paused"]').click(); await tick();
  log("chips pressed:", [...$("chips").children].map((c) => c.dataset.state + "=" + c.getAttribute("aria-pressed")).join(" "));
  const rows = [...$("nav").children];
  rows[1].click(); await tick();
  log("nav current:", rows.filter((r) => r.getAttribute("aria-current") === "true").map((r) => r.dataset.cat).join(","));
  // each card's checkbox, progress bar and buttons carry the file's name
  const card = w.document.querySelector(".card");
  if (card) {
    const pick = card.querySelector(".pick"), track = card.querySelector('[role="progressbar"]');
    log("card names:", pick.getAttribute("aria-label"), "|", track && track.getAttribute("aria-label"), "|",
      [...card.querySelectorAll(".act button")].map((b) => b.getAttribute("aria-label")).join(", "));
  }
  // a download the engine holds until the internet is back, as the card says it
  Object.assign(D, { status: "Downloading", netWait: true });
  w.document.querySelector('.chip[data-state="all"]').click();   // Paused hid it
  await new Promise((r) => w.setTimeout(r, 1700));      // the next poll
  const sub = w.document.querySelector(".card .sub");
  log("net wait:", sub && sub.textContent);
  const missed = WANT.filter((x) => !lines.includes(x));
  if (missed.length) {
    console.error("web page check failed; missing:\n  " + missed.join("\n  "));
    process.exit(1);
  }
  process.exit(0);
})();
