// Hand downloads to the local app (main.py / api_server.py). Three ways in: the
// right-click menu, the in-page video badges (content.js), and — while the
// popup toggle is on — downloads the browser starts itself, for the file types
// listed in the app under Settings -> Browser -> Auto Capture Links.
// The app listened on 5000 until it moved to 21456 - 5000 is Flask's default
// and collides with too much else. Chrome updates extensions within hours while
// the desktop app is updated by hand, so both are in the wild for a while: try
// the new port, fall back to the old, remember which answered. Without this,
// publishing the move would break every existing user until they happened to
// update the app, with their clicks piling silently into the offline queue.
const PORTS = [21456, 5000];
const LEGACY_PORT = 5000;
const BASE_KEY = "appBase";
let cachedBase = null;            // per service-worker life; storage outlives it

const ignoreErr = () => void chrome.runtime.lastError;

// Firefox gives every install a random extension address, so the app cannot
// know it in advance and /pair (locked to the store listings' ids) refuses it.
// There the token is pasted into the popup once, and the messages say so.
const ON_FIREFOX = String((chrome.runtime.getURL && chrome.runtime.getURL("")) || "")
  .startsWith("moz-extension:");

const origins = () => PORTS.map((p) => `http://127.0.0.1:${p}`);

/** Whether a /ping answer is HyperFetch's own. Any server on the old port
 *  would do otherwise - Flask and ASP.NET development servers listen on 5000
 *  and answer every path - and it was then remembered, and handed every
 *  download's link, the page's cookies and the pairing token. */
function isHyperFetch(r) {
  if (!r || !r.ok || typeof r.json !== "function") return Promise.resolve(false);
  return r.json().then((j) => !!j && j.status === "ok" && "needsToken" in j, () => false);
}

/** Origin of a HyperFetch that answers, preferring the remembered one.
 *  Resolves to the preferred origin even when nothing answers, so callers fail
 *  exactly as they did before and the offline queue still holds the download. */
function appBase() {
  if (cachedBase) return Promise.resolve(cachedBase);
  return new Promise((resolve) => {
    chrome.storage.local.get({ [BASE_KEY]: "" }, (v) => {
      ignoreErr();
      const remembered = v && v[BASE_KEY];
      const order = remembered
        ? [remembered].concat(origins().filter((o) => o !== remembered))
        : origins();
      const tryAt = (i) => {
        // nothing answered: the new port, never a remembered one, which may
        // be a stranger that answered once
        if (i >= order.length) return resolve(origins()[0]);
        fetch(`${order[i]}/ping`)
          .then(isHyperFetch)
          .then((ours) => {
            if (!ours) throw new Error("not HyperFetch");
            cachedBase = order[i];
            chrome.storage.local.set({ [BASE_KEY]: cachedBase }, ignoreErr);
            resolve(cachedBase);
          })
          .catch(() => tryAt(i + 1));
      };
      tryAt(0);
    });
  });
}

// Firefox's pairing. Its address is a random moz-extension:// UUID, so /pair can
// never recognise it. It asks /pair/request with a four-digit code instead, the
// app puts the same code in front of the person, and once they allow it the
// answer carries the token. The code is kept until then, so every ask - and the
// popup and welcome page, which show it - speaks of the same one.
const PAIR_CODE_KEY = "pairCode";
let lastPairing = null;              // the app's latest answer, for the toast

function pairCode() {
  return new Promise((resolve) => {
    chrome.storage.local.get({ [PAIR_CODE_KEY]: "" }, (v) => {
      ignoreErr();
      let code = (v && v[PAIR_CODE_KEY]) || "";
      if (!/^\d{4}$/.test(code)) {
        const n = new Uint32Array(1);
        crypto.getRandomValues(n);
        code = String(n[0] % 10000).padStart(4, "0");
        chrome.storage.local.set({ [PAIR_CODE_KEY]: code }, ignoreErr);
      }
      resolve(code);
    });
  });
}

/** Ask the app to pair this Firefox. Resolves { status, code, token }: status is
 *  the app's answer - "approved", "pending", "denied", "busy", or "unavailable"
 *  when it has no window to ask in - or "unreachable" when no answer came, which
 *  is also how an app too old to know /pair/request looks. */
function requestPairing() {
  return pairCode().then((code) => appBase()
    .then((b) => fetch(`${b}/pair/request`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    }))
    .then((r) => r.json().then((j) => j, () => ({})))
    .then((j) => ({ status: (j && j.status) || "unreachable", token: (j && j.token) || "", code }),
          () => ({ status: "unreachable", token: "", code }))
    .then((res) => {
      lastPairing = res;
      if (res.status === "approved" && res.token) {
        chrome.storage.local.set({ token: res.token }, ignoreErr);
        chrome.storage.local.remove(PAIR_CODE_KEY, ignoreErr);
      }
      return res;
    }));
}

// What a click that failed for want of pairing should say.
function unpairedText() {
  if (!ON_FIREFOX) return "HyperFetch couldn't pair — open the app and try again";
  if (lastPairing && lastPairing.status === "pending") {
    return `Approve HyperFetch in the app — code ${lastPairing.code}`;
  }
  return "HyperFetch isn't paired — paste the token from the app's Settings into the HyperFetch popup";
}

// Ask the app's /pair, by POST. The app knows this extension by the Origin
// header and answers nobody else. Measured on Chromium 154: a service worker's
// GET to a host it has permission for carries NO Origin, so by GET every fresh
// install was refused and never paired. A POST still carries it. An app from
// before 2.7 knows only GET there and answers a POST with 405; it is asked the
// old way then, which still works in a browser that sends the header on a GET.
function askPair(base) {
  return fetch(`${base}/pair`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }).then((r) => (r.status === 405 ? fetch(`${base}/pair`) : r));
}

// Auto-pairing: pull the token straight from the app instead of asking the user
// to copy/paste it. The app only answers /pair for THIS extension's id (locked
// via CORS there), so other extensions and websites can't read the token.
// Firefox asks instead (requestPairing above): no id of its can be on that list.
function fetchPairToken() {
  if (ON_FIREFOX) {
    return requestPairing().then((r) => (r.status === "approved" && r.token) || "");
  }
  return appBase().then(askPair)
    .then((r) => (r.ok ? r.json() : null))
    .then((j) => {
      const t = (j && j.token) || "";
      if (t) chrome.storage.local.set({ token: t });
      return t;
    })
    .catch(() => "");
}

// The stored token, or a freshly auto-paired one if none is stored yet.
function getToken() {
  return new Promise((resolve) => {
    chrome.storage.local.get({ token: "" }, ({ token }) =>
      token ? resolve(token) : fetchPairToken().then(resolve));
  });
}

// capture on/off toggle, cached for the high-frequency media sniffer. The
// pairing token is NOT cached in a global: MV3 evicts the service worker after
// ~30s idle, and a menu/message event wakes it before the async storage.get
// callback can hydrate a global — so a cached token would still be "" on that
// first wake-triggered send and the app would 401 it. Reading the token fresh
// from storage at send time (in sendToApp) avoids that race.
let captureEnabled = true;
chrome.storage.local.get({ enabled: true }, (v) => { captureEnabled = v.enabled; });
chrome.storage.onChanged.addListener((ch) => {
  if (ch.enabled) captureEnabled = ch.enabled.newValue;
});

// ---------------------------------------------------------------------------
// Applying updates. The store delivers a new version on its own, but Chrome only
// switches to it "the next time the background page gets unloaded" — for this
// extension, when this worker stops. The media sniffer below listens to every
// response on every page, so while anybody is browsing the worker hardly ever
// stops, and a downloaded update can wait for days: a laptop stayed on 1.5 for
// three, until the extension was removed and added again.
//
// So once an update is ready, reload onto it as soon as nothing is being handed
// over. A reload mid-handoff could lose an explicit click, or leave a file
// downloading in both Chrome and the app. Held downloads, the pairing token and
// the settings all live in storage, so they come through a reload untouched.
//
// UPDATE_WAIT_MS is the backstop: a handoff still unfinished after a minute is a
// wedged app, and it must not hold every future update back with it. If this
// worker stops before either fires, Chrome applies the update itself.
const UPDATE_WAIT_MS = 60 * 1000;
let busy = 0;                        // handoffs in flight
let updateReady = false;
let reloading = false;
let updateTimer = null;

function beginWork() { busy++; }
function endWork() {
  busy = Math.max(0, busy - 1);
  applyUpdateIfIdle();
}
function reloadOntoUpdate() {
  if (reloading) return;
  reloading = true;
  clearTimeout(updateTimer);
  chrome.runtime.reload();
}
function applyUpdateIfIdle() {
  if (updateReady && busy === 0) reloadOntoUpdate();
}
if (chrome.runtime.onUpdateAvailable) {
  chrome.runtime.onUpdateAvailable.addListener(() => {
    if (updateReady) return;
    updateReady = true;
    updateTimer = setTimeout(reloadOntoUpdate, UPDATE_WAIT_MS);
    applyUpdateIfIdle();
  });
}

// ---------------------------------------------------------------------------
// Offline queue. When the app is not running, a download is held here instead
// of being lost, and replayed the next time we know the app is up.
//
// Cookies are deliberately NOT stored. They are the one part of a captured
// download that is genuinely sensitive, chrome.storage.local is not encrypted,
// and a queued item may sit there for days. They are re-read at replay time,
// which is also when they are actually valid.
const PENDING_KEY = "pending";
const PENDING_MAX = 50;              // a bounded buffer, not a download history
// Held for an hour, then dropped. Most real downloads sit behind a link that
// expires — a signed CDN URL, a session token — so replaying an old one does not
// fetch the file. It fetches the server's "link expired" page, which the app
// then saves under the file's name: a 431-byte "jwt:expired" page as an .exe, a
// 55-byte "You have timed out" as a .zip. An hour covers "the app was closed
// when I clicked" without replaying yesterday.
const PENDING_TTL_MS = 60 * 60 * 1000;
const fresh = (p) => Date.now() - (p.at || 0) < PENDING_TTL_MS;
let flushing = false;

// Every change to the held list, one at a time: a change reads the list and
// writes it back, and two that overlapped both read the old list - the last
// write won, and 20 links sent with the app closed left about one (B25).
let pendingChain = Promise.resolve();
function changePending(change) {
  pendingChain = pendingChain.then(() => new Promise((resolve) => {
    chrome.storage.local.get({ [PENDING_KEY]: [] }, (v) => {
      let next;
      try {
        next = change(v[PENDING_KEY] || []);
      } catch (e) {
        console.warn('[HyperFetch] held list:', e);
      }
      if (next === undefined) { resolve(); return; }
      chrome.storage.local.set({ [PENDING_KEY]: next }, () => { ignoreErr(); resolve(); });
    });
  }));
  return pendingChain;
}

function holdPending(item) {
  changePending((stored) => {
    const list = stored.filter((p) => p.url !== item.url && fresh(p));
    // A replay that failed keeps the age it already had. Re-stamping it would
    // let an expired link live for as long as the app kept blinking.
    list.push({ ...item, at: item.at || Date.now() });
    // keep the NEWEST on overflow: an old queued click is the one the user has
    // most likely forgotten about
    return list.slice(-PENDING_MAX);
  });
}

function flushPending() {
  if (flushing) return;              // one drain at a time, or a replay that
  flushing = true;                   // fails re-queues into its own retry
  let list = [];
  // clear FIRST: each replay goes back through sendToApp, which re-holds it
  // if the app has gone away again mid-drain
  changePending((stored) => {
    if (!stored.length) return undefined;
    list = stored.filter(fresh);     // expired ones are dropped unsent
    return [];
  }).then(() => {
    list.forEach((p) => sendToApp(p.url, p.filename, p.referrer,
                                  () => {}, { ...p.extra, heldAt: p.at, storeId: p.storeId }));
    flushing = false;
  });
}

// Send a download to the app WITH the browser's cookies for that URL —
// required for auth-gated hosts (Google Drive, attachments behind login).
// Authenticated with the pairing token (read fresh from storage so a freshly
// woken service worker never sends an empty one) so only this paired extension
// can queue.
function sendToApp(url, filename, referrer, done, extra) {
  // noHold and heldAt steer the offline queue below, and storeId picks the
  // cookie store (a Firefox container's); the app sees none of them.
  const { noHold, heldAt, storeId, ...wire } = extra || {};
  // Work in flight until done() has run, so an update is not applied halfway
  // through a handoff. finish() runs done() once only: it is reached from both
  // the success and the failure path. A done() that throws is logged, not
  // rethrown — rethrown, it would land in the .catch below and hold a download
  // the app had already taken, to be fetched a second time on replay.
  beginWork();
  let finished = false;
  const finish = (...args) => {
    if (finished) return;
    finished = true;
    try { done(...args); } catch (e) { console.error(e); } finally { endWork(); }
  };
  getToken().then((token) => {
    chrome.cookies.getAll(storeId ? { url, storeId } : { url }, (cookies) => {
      ignoreErr();
      const cookieStr = (cookies || []).map((c) => `${c.name}=${c.value}`).join("; ");
      const post = (tok) => appBase().then((b) => fetch(`${b}/download`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-HyperFetch-Token": tok },
        body: JSON.stringify(Object.assign({
          url,
          filename: filename || "",
          cookies: cookieStr,
          referrer: referrer || "",
          userAgent: navigator.userAgent,
          token: tok
        }, wire))
      }));
      post(token)
        .then((r) => {
          // stale token (e.g. the app was reinstalled -> new token): drop it,
          // re-pair once, and retry so the user never has to re-pair by hand.
          if (r.status === 401) {
            chrome.storage.local.remove("token");
            return fetchPairToken().then((t2) => (t2 ? post(t2) : r));
          }
          return r;
        })
        .then((r) => {
          if (r.ok) flushPending();      // app is up — drain anything held
          return r.json().then(
            (j) => finish(r.ok, r.status, j),
            () => finish(r.ok, r.status, {}));
        })
        .catch(() => {
          // The remembered port may simply be the wrong one now — updating the
          // desktop app moves it, and a worker that resolved before the update
          // would otherwise keep talking to the dead one for its whole life.
          // Dropping it costs one extra probe and makes the next call re-look.
          cachedBase = null;
          chrome.storage.local.remove(BASE_KEY, ignoreErr);
          // status 0 = the app is not listening at all (as opposed to a 401,
          // which means it IS there and refused us). Hold the download instead
          // of dropping it: a click that vanished because the app happened to
          // be closed is the most annoying way to lose one.
          //
          // Two exceptions, both because the browser ends up with the file
          // anyway — and holding it too meant the next launch replayed the
          // queue and the app fetched a second copy of something already in
          // the Downloads folder:
          //   - a capture (auto): the browser's own download was only paused
          //     while we asked, and carries on as soon as we let go of it;
          //   - a send whose page falls back to the browser (noHold): content.js
          //     opens the file itself when this fails.
          // Only an explicit request with no fallback — right-click, grab links,
          // a video stream the browser cannot save — is worth keeping.
          if (!wire.auto && !noHold) {
            holdPending(Object.assign({ url, filename: filename || "", referrer: referrer || "",
                                        extra: wire, at: heldAt }, storeId ? { storeId } : {}));
          }
          finish(false, 0, {});
        });
    });
  });
}

// Firefox tabs carry the cookie store they browse in - a container's, or a
// private window's - and a login lives in that store alone. Chrome's tabs have
// no such field, and there the default store is the right one.
const storeOf = (tab) => (tab && tab.cookieStoreId ? { storeId: tab.cookieStoreId } : {});

// A second link sent with a download (hlsMaster, origUrl): a web address or nothing.
const webLink = (u) => typeof u === "string" && /^https?:\/\//i.test(u);

// Sites whose videos the app fetches with yt-dlp from the page's address -
// the app's yt_dl._SITES (tests/test_extension_frames.py keeps them one list).
const YTDLP_SITES = [
  "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "twitch.tv",
  "tiktok.com", "instagram.com", "facebook.com", "twitter.com", "x.com",
  "soundcloud.com", "reddit.com", "bilibili.com", "rumble.com", "ok.ru"
];
function onYtdlpSite(u) {
  let host = "";
  try { host = new URL(u).hostname; } catch (e) { return false; }
  return YTDLP_SITES.some((s) => host === s || host.endsWith("." + s));
}

// The right-click menu. One of three ways a download reaches the app; the other
// two are the in-page video badges (content.js) and the browser-download
// capture further down.
chrome.runtime.onInstalled.addListener((details) => {
  // first install (not updates): open the bundled welcome/onboarding page —
  // it live-checks for the desktop app and walks through the 3 steps
  if (details && details.reason === "install" && chrome.tabs && chrome.tabs.create) {
    chrome.tabs.create({ url: chrome.runtime.getURL("welcome.html") }, ignoreErr);
  }
  // removeAll() first so an extension UPDATE doesn't hit "duplicate id" — the
  // prior registration persists across update and create() with the same id
  // surfaces an error to chrome://extensions otherwise.
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "hyperfetch-download",
      title: "Download with HyperFetch",
      contexts: ["link", "image", "video", "audio"]
    }, ignoreErr);
    // A .torrent link or a magnet is not "a file to download" — say what it
    // actually does, so the menu matches the outcome.
    chrome.contextMenus.create({
      id: "hyperfetch-add-torrent",
      title: "Add torrent to HyperFetch",
      contexts: ["link"],
      targetUrlPatterns: ["*://*/*.torrent", "*://*/*.torrent?*", "magnet:*"]
    }, ignoreErr);
    chrome.contextMenus.create({
      id: "hyperfetch-all-images",
      title: "Download all images on this page",
      contexts: ["image"]
    }, ignoreErr);
    chrome.contextMenus.create({
      id: "hyperfetch-selection-links",
      title: "Download all links in selection",
      contexts: ["selection"]
    }, ignoreErr);
    chrome.contextMenus.create({
      id: "hyperfetch-grab-links",
      title: "Show all downloadable links…",
      contexts: ["page", "frame"]
    }, ignoreErr);
    // Media-page sites (YouTube etc.) play via blob:/MSE, so there is no
    // capturable media URL — instead offer a PAGE-level item that sends the page
    // URL to the app, whose yt-dlp engine resolves the actual video. Shown only
    // on hosts the app routes through yt-dlp ("*." matches the bare host too).
    chrome.contextMenus.create({
      id: "hyperfetch-download-page",
      title: "Download video on this page with HyperFetch",
      contexts: ["page", "frame", "video"],
      documentUrlPatterns: YTDLP_SITES.map((s) => "*://*." + s + "/*")
    }, ignoreErr);
  });
});

// after removal, Chrome opens this hosted feedback page (bundled pages are gone
// by then). Guarded: absent in the jsdom test harness.
if (chrome.runtime.setUninstallURL) {
  chrome.runtime.setUninstallURL("https://tanumay-deb.github.io/HyperFetch/uninstall.html", ignoreErr);
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  // The collect-from-page items are handled by the content script, which is the
  // only side that can see the DOM.
  const COLLECT = {
    "hyperfetch-all-images": "images",
    "hyperfetch-selection-links": "selection",
    "hyperfetch-grab-links": "all"
  };
  if (COLLECT[info.menuItemId]) {
    // the page script runs in every frame (1.9.6): one panel, in the frame clicked
    if (tab && tab.id >= 0)
      chrome.tabs.sendMessage(tab.id,
        { type: "HYPERFETCH_GRAB", scope: COLLECT[info.menuItemId] },
        { frameId: info.frameId || 0 }, ignoreErr);
    return;
  }
  if (info.menuItemId !== "hyperfetch-download" &&
      info.menuItemId !== "hyperfetch-add-torrent" &&
      info.menuItemId !== "hyperfetch-download-page") return;
  let url, name;
  if (info.menuItemId === "hyperfetch-download-page") {
    // send the PAGE url — the app's yt-dlp engine resolves the real video
    url = (tab && tab.url) || info.pageUrl;
    name = "";                       // yt-dlp fills in the video title
  } else {
    url = info.linkUrl || info.srcUrl;
    // A magnet has no filename to derive; splitting one yields the literal
    // "magnet:", which the app would then use as the download's name.
    name = (!url || url.startsWith("magnet:")) ? ""
      : url.split("?")[0].split(/[\\/]/).pop() || "";
  }
  if (!url || url.startsWith("blob:") || url.startsWith("data:")) return;
  // a frame's own address first: an embedded player's video server checks it
  const referrer = info.frameUrl || (tab && tab.url) || info.pageUrl || "";
  // read the capture flag fresh — the cached global may be unhydrated on a
  // wake-triggered click.
  chrome.storage.local.get({ enabled: true }, ({ enabled }) => {
    if (!enabled) return;
    sendToApp(url, name, referrer, (ok, status) => {
      // surface the result in the page (the menu has no UI of its own) so a
      // pairing/offline failure isn't silently swallowed.
      const text = ok ? "Sent to HyperFetch"
        : status === 401 ? unpairedText()
        : "HyperFetch app offline";
      if (tab && tab.id >= 0)
        chrome.tabs.sendMessage(tab.id, { type: "HYPERFETCH_TOAST", text },
                                { frameId: 0 }, ignoreErr);   // one, on the page
    }, storeOf(tab));
  });
});

// Retry the held queue whenever this service worker wakes, and on browser
// start. MV3 evicts the worker after ~30s idle and wakes it for menu clicks,
// messages and downloads, so this retries often enough without an alarms
// permission — which would mean a new permission prompt for every user.
function retryPendingIfAppIsUp() {
  appBase().then((b) => fetch(`${b}/ping`))
    .then((r) => { if (r.ok) flushPending(); })
    .catch(() => {});
}
if (chrome.runtime.onStartup) chrome.runtime.onStartup.addListener(retryPendingIfAppIsUp);
retryPendingIfAppIsUp();

// Relay for content scripts (they cannot read cookies themselves).
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "HYPERFETCH_FLUSH") {   // popup saw the app answer
    retryPendingIfAppIsUp();
    sendResponse({ ok: true });
    return false;
  }
  if (msg && msg.type === "PAIR_REQUEST") {       // Firefox popup / welcome page
    // The pages show the code and the answer; the token stays in here.
    requestPairing().then((r) => sendResponse({ status: r.status, code: r.code }));
    return true;
  }
  // The page's hide drop hides the video buttons of every frame in its tab
  // (no frameId: all of them), and a frame that loads later asks the page.
  // Kept by the page, not here: a reload brings them back, and the worker may
  // have been restarted since.
  if (msg && msg.type === "HYPERFETCH_HIDE_BADGES" && sender && sender.tab) {
    chrome.tabs.sendMessage(sender.tab.id, { type: "HYPERFETCH_HIDE_BADGES" }, {}, ignoreErr);
    return false;
  }
  if (msg && msg.type === "HYPERFETCH_BADGES_HIDDEN" && sender && sender.tab) {
    chrome.tabs.sendMessage(sender.tab.id, { type: "HYPERFETCH_BADGES_HIDDEN" }, { frameId: 0 }, (res) => {
      ignoreErr();
      sendResponse({ hidden: !!(res && res.hidden) });
    });
    return true;
  }
  if (msg && msg.type === "PENDING_COUNT") {
    chrome.storage.local.get({ [PENDING_KEY]: [] },
      (v) => sendResponse({ count: (v[PENDING_KEY] || []).filter(fresh).length }));
    return true;
  }
  if (msg && msg.type === "DOWNLOAD_URL") {
    // the sending frame's address: an embedded player's, not the site around it
    const own = (sender && (sender.url || (sender.tab && sender.tab.url))) || "";
    // hold:false is the page saying it will open the file in the browser itself
    // if this fails. Holding it as well is how one click became two copies: the
    // browser's straight away, and the app's when the queue replayed.
    // hlsMaster: the playlist a stream's quality was picked from (content.js)
    const send = (ref) => sendToApp(msg.url, msg.filename, ref,
      (ok, status) => sendResponse({ ok, unpaired: status === 401 }),
      Object.assign(msg.hold === false ? { noHold: true } : {},
                    webLink(msg.hlsMaster) ? { hlsMaster: msg.hlsMaster } : {},
                    storeOf(sender && sender.tab)));
    // A stream the page's list sends for a player in a frame (frameId): that
    // frame's address, as the player's own button sends - the list sent the
    // site's, and a server that checks it refused the download. The frame is
    // asked (the worker keeps no record of frames, and may have been restarted);
    // it answers only for a stream it was told of, else the page's address goes.
    const tabId = sender && sender.tab ? sender.tab.id : -1;
    const go = () => {
      if (!webLink(msg.hlsMaster) && variantMaster.has(msg.url)) msg.hlsMaster = variantMaster.get(msg.url);
      if (Number.isInteger(msg.frameId) && msg.frameId > 0 && tabId >= 0 &&
          msg.frameId !== sender.frameId) {
        chrome.tabs.sendMessage(tabId, { type: "HYPERFETCH_ADDRESS", url: msg.hlsMaster || msg.url },
          { frameId: msg.frameId }, (res) => {
            ignoreErr();
            send(res && webLink(res.href) ? res.href : own);
          });
      } else {
        send(own);
      }
    };
    // a quality whose master may still be being read (see variantMaster)
    if (!webLink(msg.hlsMaster) && !variantMaster.has(msg.url) && hlsReading.size) {
      Promise.race([Promise.allSettled([...hlsReading]),
                    new Promise((r) => setTimeout(r, HLS_WAIT_MS))]).then(go);
    } else {
      go();
    }
    return true; // keep the message channel open for the async response
  }
});

// Capture browser-initiated downloads (clicking a Download button or link) and
// route them to the app instead of Chrome, for the file types the app lists.
//
// onDeterminingFilename, not onCreated. onCreated fires before Chrome has named
// the file, so the only thing to judge its type by was the URL — and most real
// downloads end on a redirect with no extension in it: a GitHub release
// (release-assets.githubusercontent.com/.../86bf6e94-...), a signed CDN link, a
// FileDownload?token=. The app saw no extension, answered "ignored", and Chrome
// named the file setup.exe a moment later. By this event Chrome has read the
// name from the server's headers, so the type the app judges is the real one.
//
// It also closes a race. Chrome holds the download here until suggest() is
// called, so nothing is saved while the app decides. onCreated ran alongside
// the transfer, and a small fast file could finish in Chrome before the cancel
// arrived — one copy in Chrome, another in the app.
//
// Every path must call suggest() exactly once, and soon, because the download
// waits for it. A closed app fails at once (nothing is listening), and
// HANDOFF_WAIT_MS caps a slow one — after which the file just stays with Chrome.
const HANDOFF_WAIT_MS = 1500;

if (chrome.downloads && chrome.downloads.onDeterminingFilename) {
  chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
    let released = false;
    let timer = null;
    const release = () => {
      if (released) return;
      released = true;
      clearTimeout(timer);
      try { suggest(); } catch (e) { /* the download is already gone */ }
    };
    // Work in flight until the whole handoff is over: the download released
    // and, if the app took it, Chrome's copy cancelled and cleared. That can
    // outlast release() — an app answering after HANDOFF_WAIT_MS still takes
    // the file — and an update applied in between would leave it in both places.
    beginWork();
    let over = false;
    const settle = () => { if (!over) { over = true; endWork(); } };
    try {
      const url = item.finalUrl || item.url || "";
      if (!/^https?:\/\//i.test(url)) { release(); settle(); return; }  // blob:, data:, file:
      const name = (item.filename || "").split(/[\\/]/).pop()
                || url.split("?")[0].split("/").pop() || "";
      timer = setTimeout(release, HANDOFF_WAIT_MS);
      // The toggle is read fresh: this event is what wakes the worker, and the
      // cached global may not have been hydrated yet.
      chrome.storage.local.get({ enabled: true }, ({ enabled }) => {
        if (!enabled) { release(); settle(); return; }
        // auto=true lets the app apply its file-type list; it answers "ignored"
        // for anything not on it, and the download goes back to Chrome.
        // origUrl: the link the download started at. The one it was sent on
        // to is often signed and runs out - GitHub's within the hour, measured
        // 2026-11-03 - and the app keeps this one to go on from.
        const orig = item.url || "";
        const extra = Object.assign({ auto: true },
                                    orig !== url && webLink(orig) ? { origUrl: orig } : {});
        sendToApp(url, name, item.referrer || "", (ok, status, body) => {
          if (ok && body && body.status === "queued") {
            // Cancel before letting go. Releasing first would let Chrome start
            // saving the file we are about to take away from it.
            chrome.downloads.cancel(item.id, () => {
              // Cancelled, it is gone: suggest() on it is Chrome's "Unchecked
              // runtime.lastError: Download must be in progress". Not
              // cancelled (it got past us), it is still Chrome's: let it go on.
              if (chrome.runtime.lastError) { release(); settle(); return; }
              released = true; clearTimeout(timer);
              chrome.downloads.erase({ id: item.id }, () => { ignoreErr(); settle(); });
            });
          } else {
            release();
            settle();
          }
        }, extra);
      });
    } catch (e) {
      release();
      settle();
    }
    return true;                     // suggest() comes later, asynchronously
  });
} else if (chrome.downloads && chrome.downloads.onCreated) {
  // Firefox has no onDeterminingFilename, so there capture works the way it
  // first did everywhere: the download starts, the app is asked, and the
  // browser's copy is cancelled and cleared only once the app has taken it.
  // Of the two things Chrome's event fixed, one holds here anyway: Firefox has
  // named the file before it creates the download, so the app judges the real
  // type. The other does not: nothing holds the transfer while the app decides,
  // so a small, fast file can finish in Firefox before the cancel lands.
  chrome.downloads.onCreated.addListener((item) => {
    const url = item.url || "";
    if (!/^https?:\/\//i.test(url)) return;              // blob:, data:, file:
    // Work in flight until Firefox's copy is cancelled and cleared, or left
    // alone, so an update is not applied halfway through the handoff.
    beginWork();
    let over = false;
    const settle = () => { if (!over) { over = true; endWork(); } };
    try {
      const name = (item.filename || "").split(/[\\/]/).pop()
                || url.split("?")[0].split("/").pop() || "";
      chrome.storage.local.get({ enabled: true }, ({ enabled }) => {
        if (!enabled) { settle(); return; }
        sendToApp(url, name, item.referrer || "", (ok, status, body) => {
          if (ok && body && body.status === "queued") {
            chrome.downloads.cancel(item.id, () => {
              if (chrome.runtime.lastError) { settle(); return; }
              chrome.downloads.erase({ id: item.id }, () => { ignoreErr(); settle(); });
            });
          } else {
            settle();
          }
        }, Object.assign({ auto: true },
                         item.cookieStoreId ? { storeId: item.cookieStoreId } : {}));
      });
    } catch (e) {
      settle();
    }
  });
}

// --- Media Sniffer ---
// HLS/DASH playlists (the actual "grab the video" targets) and direct media.
const PLAYLIST_RE = /\.(m3u8|mpd)(\?.*)?$/i;
const MEDIA_FILE_RE = /\.(mp4|webm|m4v|mov|mkv|flv|m4a|mp3|aac|ogg|wav|flac)(\?.*)?$/i;
// individual streaming chunks — useless on their own, never surface them
const SEGMENT_RE = /\.(ts|m4s|aac|cmfv|cmfa)(\?.*)?$/i;
const SEGMENT_CT = /(mp2t|iso\.segment)/i;

// --- HLS master parsing -------------------------------------------------------
// A sniffed .m3u8 is usually a *master* listing several quality variants
// (1080p/720p/480p…), each a separate media playlist. The content script can't
// fetch+parse it (cross-origin CORS), but the worker can (host_permissions).
// We parse the master here and hand the variants to the panel so the user can
// pick a quality and see an estimated size — the master itself carries none.
// HLS master memo. Keyed by manifest URL; the value is the message payload that
// would have gone to the original tab. On a cache hit we *re-send* the cached
// payload to the new tabId rather than refusing — so opening the same video in
// a second tab still gets the variant panel without re-fetching the master.
// inFlightHls dedups concurrent webRequest hits during the awaiting fetch.
// Both clear on SW restart, which is fine: a master that failed to fetch or
// returned nothing useful (empty text, parse fail) is NOT cached, so the next
// webRequest hits will retry naturally.
const parsedHls = new Map();
const inFlightHls = new Set();
// Which master each quality came from, and the playlists being read now. A
// quality clicked in the first second - fetched by the player before its
// master had been read here - waits up to HLS_WAIT_MS for that and goes with
// its master (Edge, ~1 run in 3 sent it without).
const variantMaster = new Map();
const hlsReading = new Set();
const HLS_WAIT_MS = 3000;

// These memos live as long as the worker - all session for Firefox's
// background page - so each is bounded: past MEMO_MAX the oldest entry goes
// (a Map or Set keeps the order things went in). They grew with every stream
// seen while browsing (item 24, 2026-11-25).
const MEMO_MAX = 500;
function remember(memo, key, value) {
  memo.delete(key);                        // seen again: it goes to the end
  if (memo instanceof Map) memo.set(key, value); else memo.add(key);
  while (memo.size > MEMO_MAX) memo.delete(memo.keys().next().value);
}

function resolveUrl(u, base) {
  try { return new URL(u, base).href; } catch (e) { return u; }
}

// Parse a master playlist into [{height, bandwidth, url}], best first.
// Returns [] if `text` is a media playlist (no #EXT-X-STREAM-INF), not a master.
function parseHlsVariants(text, baseUrl) {
  const lines = text.split(/\r?\n/);
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    if (!lines[i].startsWith("#EXT-X-STREAM-INF")) continue;
    const attrs = lines[i].slice(lines[i].indexOf(":") + 1);
    // anchor to a delimiter so AVERAGE-BANDWIDTH= (often listed first) can't
    // shadow the spec-required peak BANDWIDTH=.
    const bw = /(?:^|,)\s*BANDWIDTH=(\d+)/i.exec(attrs);
    const res = /(?:^|,)\s*RESOLUTION=\d+x(\d+)/i.exec(attrs);
    let uri = "";
    for (let j = i + 1; j < lines.length; j++) {
      const l = lines[j].trim();
      if (l && !l.startsWith("#")) { uri = l; break; }
    }
    if (!uri) continue;
    out.push({
      height: res ? parseInt(res[1], 10) : 0,
      bandwidth: bw ? parseInt(bw[1], 10) : 0,
      url: resolveUrl(uri, baseUrl)
    });
  }
  out.sort((a, b) => (b.height - a.height) || (b.bandwidth - a.bandwidth));
  return out;
}

// Sum #EXTINF segment durations (seconds) in a media playlist.
function hlsDuration(text) {
  let total = 0, m;
  const re = /#EXTINF:\s*([\d.]+)/gi;
  while ((m = re.exec(text))) total += parseFloat(m[1]) || 0;
  return total;
}

// What one fetch of a media playlist says about it: its length, and whether it
// is a live stream's sliding window - no end tag, no #EXT-X-PLAYLIST-TYPE, and
// a first segment numbered above 0, so segments have already dropped off the
// front. The page uses both to tell a player's own stream from an ad's live
// one (content.js bestSniffedStream). The app's HLS engine starts from the same
// signs and looks twice before it refuses a stream; this only ranks.
function mediaPlaylistFacts(text) {
  const seq = /^[ \t]*#EXT-X-MEDIA-SEQUENCE:[ \t]*(\d+)/m.exec(text);
  const live = !/^[ \t]*#EXT-X-ENDLIST/m.test(text) &&
    !/^[ \t]*#EXT-X-PLAYLIST-TYPE:/m.test(text) &&
    !!seq && parseInt(seq[1], 10) > 0;
  return { duration: hlsDuration(text), live };
}

// Ask the desktop app to parse the playlist. The app has the original capture's
// cookies/referer/UA and no CORS, so it reads referer/auth-gated manifests the
// SW's own fetch can't. Resolves { variants, duration, live } - variants [] for
// single-quality; duration 0 and live false from an app too old to say - or
// null when the app is unreachable (-> caller falls back to the SW fetch).
function probeViaApp(url, referer, storeId) {
  return new Promise((resolve) => {
    // use the stored token only (no auto-pair fetch here) — the download path
    // pairs first, and an unpaired probe just falls back to the SW fetch below.
    chrome.storage.local.get({ token: "" }, ({ token }) => {
      chrome.cookies.getAll(storeId ? { url, storeId } : { url }, (cookies) => {
        ignoreErr();
        const cookieStr = (cookies || []).map((c) => `${c.name}=${c.value}`).join("; ");
        appBase().then((b) => fetch(`${b}/probe`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-HyperFetch-Token": token },
          body: JSON.stringify({ url, cookies: cookieStr, referrer: referer || "",
                                 userAgent: navigator.userAgent, token })
        }))
          .then((r) => (r.ok ? r.json() : null))
          .then((j) => resolve(j ? {
            variants: Array.isArray(j.variants) ? j.variants : [],
            duration: Number(j.duration) || 0,
            live: !!j.live,
            locked: !!j.locked,          // an app before 2.8.9 never says so
          } : null))
          .catch(() => resolve(null));   // app offline -> fall back
      });
    });
  });
}

// Fallback: fetch + parse in the worker (works for same-origin / open CDNs).
// Resolves what probeViaApp does, or null when the playlist cannot be read.
async function probeViaFetch(url) {
  let text = "";
  try { text = await (await fetch(url, { credentials: "include" })).text(); }
  catch (e) { return null; }            // couldn't read it at all
  const variants = parseHlsVariants(text, url);
  if (!variants.length) {               // single-quality / unreadable-as-master
    return Object.assign({ variants: [], locked: HLS_LOCKED.test(text) }, mediaPlaylistFacts(text));
  }
  let facts = { duration: 0, live: false };
  let best = "";                        // a master is judged by its best quality
  try {
    best = await (await fetch(variants[0].url, { credentials: "include" })).text();
    facts = mediaPlaylistFacts(best);
  } catch (e) { /* sizes omitted */ }
  const duration = facts.duration;
  return {
    variants: variants.map((v) => ({
      label: v.height ? v.height + "p"
        : (v.bandwidth ? Math.round(v.bandwidth / 1000) + " kbps" : "variant"),
      height: v.height, bandwidth: v.bandwidth, url: v.url,
      size: (duration && v.bandwidth) ? Math.round(v.bandwidth / 8 * duration) : 0
    })),
    duration,
    live: facts.live,
    locked: HLS_LOCKED.test(text + best),
  };
}

// A DASH playlist that declares DRM (<ContentProtection>) cannot be saved:
// yt-dlp stops with "This video is DRM protected" (Vimeo's player playlists,
// measured 2026-11-13). One that cannot be read is offered, as before.
async function drmProtected(url) {
  try {
    const text = await (await fetch(url, { credentials: "include" })).text();
    return /<(?:\w+:)?ContentProtection\b/i.test(text);
  } catch (e) { return false; }
}
// An HLS stream keyed with anything but AES-128 - FairPlay, PlayReady,
// Widevine, SAMPLE-AES - cannot be saved either: the app's engine stops with
// "unsupported HLS encryption". The app's /probe says "locked" (hls._LOCKED);
// the worker's own read below asks the same of what it reads. Remembered,
// so a live one is not probed again on every refresh.
const HLS_LOCKED = /#EXT-X-(?:SESSION-)?KEY:[^\r\n]*METHOD=(?!NONE\b|AES-128\b)/i;
const lockedHls = new Set();

// A sniffed stream goes to the frame that asked for it - an embedded player's
// script picks its button from it (the page script runs in every frame since
// 1.9.6) - and, from a frame, to the page too: the page's "Download Media"
// list shows every stream in the tab, as it did before. A request no frame
// made (-1) is the page's.
function tellFrames(tabId, msg, frameId) {
  const own = frameId >= 0 ? frameId : 0;
  chrome.tabs.sendMessage(tabId, msg, { frameId: own }, ignoreErr);
  if (own > 0) chrome.tabs.sendMessage(tabId, msg, { frameId: 0 }, ignoreErr);
}

// Resolve a sniffed .m3u8 into a quality picker (master) or a single row. The
// page is told the frame that asked for it, its length and whether it is live:
// that is how the badge tells a player's own stream from another's.
async function handleHls(url, tabId, fallbackName, referer, storeId, frameId, dash) {
  // the frame is this request's, not the playlist's: a cached answer goes to
  // the next page with the frame that asked there
  const deliver = (payload) => {
    if (tabId >= 0) tellFrames(tabId, Object.assign({}, payload, { frameId }), frameId);
  };
  if (lockedHls.has(url)) return;
  const cached = parsedHls.get(url);   // re-deliver to a new tab, no re-probe
  if (cached) {
    deliver(cached);
    return;
  }
  if (inFlightHls.has(url)) return;
  inFlightHls.add(url);
  try {
    if (dash && await drmProtected(url)) return;
    let probed = await probeViaApp(url, referer, storeId);   // app-side (auth path)
    const appAnswered = probed !== null;
    if (!appAnswered) probed = await probeViaFetch(url);    // SW fallback
    const definite = appAnswered || probed !== null;        // got a real answer?
    const variants = probed ? probed.variants : null;
    if (probed && probed.locked) { remember(lockedHls, url); return; }
    const facts = { duration: (probed && probed.duration) || 0, live: !!(probed && probed.live) };

    if (!variants || !variants.length) {
      const payload = Object.assign({ type: "SNIFFED_MEDIA", url, mime: "application/x-mpegurl",
                                      size: 0, filename: fallbackName, kind: "hls" }, facts);
      deliver(payload);
      // cache only on a definite answer + a real tab; a transient failure or a
      // tabId<0 background request must stay retryable for the next real tab.
      if (definite && tabId >= 0) remember(parsedHls, url, payload);
      return;
    }

    variants.forEach((v) => remember(variantMaster, v.url, url));
    const payload = Object.assign({ type: "SNIFFED_HLS_MASTER", url,
                                    filename: fallbackName, variants }, facts);
    if (tabId >= 0) {
      deliver(payload);
      remember(parsedHls, url, payload);
    }
  } finally {
    inFlightHls.delete(url);
  }
}

chrome.webRequest.onResponseStarted.addListener(
  (details) => {
    if (!captureEnabled) return;

    let contentType = "";
    let contentLength = 0;
    if (details.responseHeaders) {
      for (const header of details.responseHeaders) {
        const name = header.name.toLowerCase();
        if (name === "content-type") contentType = header.value.toLowerCase();
        if (name === "content-length") contentLength = parseInt(header.value, 10) || 0;
      }
    }

    const urlNoQ = details.url.split("?")[0];

    // classify
    let kind = null;
    const isPlaylistCT = /mpegurl|dash\+xml/i.test(contentType);
    const isMediaCT = contentType.startsWith("video/") || contentType.startsWith("audio/");

    if (PLAYLIST_RE.test(details.url) || isPlaylistCT) {
      kind = "hls"; // .m3u8 / .mpd manifest
    } else if (SEGMENT_RE.test(details.url) || SEGMENT_CT.test(contentType)) {
      return; // streaming chunk — skip
    } else if (MEDIA_FILE_RE.test(details.url) || isMediaCT) {
      if (contentLength && contentLength < 100000) return; // skip tiny UI sounds
      // A plain file from a player frame on a yt-dlp site is one piece: a
      // Vimeo embed's segment.mp4 was 2 MB of picture, no sound, no header.
      // Its playlists stay (the app takes a .mpd to yt-dlp). The frame: its
      // origin in Chrome, its address in Firefox.
      if (details.frameId > 0 && onYtdlpSite(details.documentUrl || details.initiator)) return;
      kind = "file";
    } else {
      return;
    }

    let filename = urlNoQ.split("/").pop() || "media";
    if (!filename.includes(".") && isMediaCT) {
      const ext = contentType.split("/")[1].split(";")[0];
      if (ext) filename += "." + ext;
    }

    // HLS: resolve quality variants (app /probe, with SW fetch as fallback).
    // Pass the page URL so the app can send a real Referer to gated CDNs.
    if (kind === "hls") {
      const referer = details.documentUrl || details.originUrl || details.initiator || "";
      const reading = handleHls(details.url, details.tabId, filename, referer,
        details.cookieStoreId, details.frameId,
        /dash\+xml/i.test(contentType) || /\.mpd$/i.test(urlNoQ));
      hlsReading.add(reading);
      reading.finally(() => hlsReading.delete(reading));
      return;
    }

    if (details.tabId >= 0) {
      tellFrames(details.tabId, {
        type: "SNIFFED_MEDIA",
        url: details.url,
        mime: contentType || kind,
        size: contentLength,
        filename: filename,
        kind: kind,
        frameId: details.frameId
      }, details.frameId);
    }
  },
  { urls: ["<all_urls>"] },
  ["responseHeaders"]
);
