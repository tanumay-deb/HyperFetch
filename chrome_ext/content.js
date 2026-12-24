// The page side of the extension: the in-page video badges, the grab-links
// panel, and magnet/.torrent clicks. Ordinary link clicks are left alone here —
// capturing the downloads the browser starts is background.js's job, because
// only the worker sees them, and only once Chrome has named the file.

let captureEnabled = true;
// media-sniffer panel globals (declared before the storage callbacks below,
// which can run synchronously and call applyBadgeCorner)
let panelRoot = null;
let panelContainer = null;
// which corner the floating download panel sits in — draggable (snaps to the
// nearest corner on drop) and settable from the popup; both persist here
let badgeCorner = "top-right";
// page-session dismissal: dragging the panel onto the drop zone hides it, and
// every video's download button in the tab, until the next reload.
// Deliberately NOT persisted — a hidden gesture shouldn't make a lasting
// change the user can't find their way back from; reload restores it.
let badgeHidden = false;
chrome.storage.local.get({ enabled: true, badgeCorner: "top-right" }, (v) => {
  captureEnabled = v.enabled;
  badgeCorner = v.badgeCorner || "top-right";
  applyBadgeCorner();
});
chrome.storage.onChanged.addListener((ch) => {
  if (ch.enabled) {
    captureEnabled = ch.enabled.newValue;
    // reflect the toggle on the download badges right away
    if (typeof scheduleReposition === 'function') scheduleReposition();
  }
  if (ch.badgeCorner) {
    badgeCorner = ch.badgeCorner.newValue;
    applyBadgeCorner();
  }
});

// pin the panel wrapper to its corner (20px margins). Called on create, after a
// drag-drop snap, and when the popup changes the setting.
function applyBadgeCorner() {
  if (!panelRoot) return;
  const w = panelRoot.getElementById("wrapper");
  if (!w) return;
  const [v, h] = (badgeCorner || "top-right").split("-");   // e.g. "top-right"
  w.style.top = v === "top" ? "20px" : "auto";
  w.style.bottom = v === "bottom" ? "20px" : "auto";
  w.style.left = h === "left" ? "20px" : "auto";
  w.style.right = h === "right" ? "20px" : "auto";
}

// After an update, the page script in tabs that were already open keeps
// running, but it has lost its link to the extension: Chrome does not re-inject
// into open tabs, and every chrome.* call from the old script throws "Extension
// context invalidated". Only reloading the page fixes that, so the page says so
// instead of a click doing nothing at all.
const UPDATED_MSG = "HyperFetch was updated — reload this page to use it";
function extensionGone() {
  try { return !(chrome.runtime && chrome.runtime.id); } catch (e) { return true; }
}

function sendToApp(url, suggestedName = null, opts = {}) {
  if (extensionGone()) {
    if (!opts.quiet) showToast(UPDATED_MSG);
    return;
  }
  const filename = suggestedName || url.split("/").pop().split("?")[0];
  // If the app is offline, exactly one of two things happens — never both:
  //   - the worker holds the download and the app fetches it when it is back, or
  //   - this page opens the file in the browser, and nothing is held.
  // Both at once is how one click became two copies: the browser's straight
  // away, and the app's when the queue replayed on the next launch.
  // A batch (quiet), an explicit noNavigate, and a video stream manifest never
  // fall back to the browser — opening an .m3u8 saves the playlist text, not
  // the video — so those are the ones held.
  const manifest = /\.(m3u8|mpd)(?:[?#]|$)/i.test(url);
  const fallBack = !opts.quiet && !opts.noNavigate && !manifest;
  // route via the background worker so the browser's cookies for this URL
  // are attached (needed for Google Drive and other login-gated downloads)
  // hlsMaster: the playlist a stream's quality was picked from. The app reads
  // there whether the stream's sound is a playlist of its own, which the
  // picked one does not carry: alone it was saved without sound.
  // frameId: the frame whose player asked for a stream the page's list sends.
  // The worker asks that frame for its address: the Referer its server checks,
  // and what the player's own button sends.
  const msg = Object.assign({ type: "DOWNLOAD_URL", url, filename, hold: !fallBack },
                            opts.hlsMaster ? { hlsMaster: opts.hlsMaster } : {},
                            opts.frameId > 0 ? { frameId: opts.frameId } : {});
  try {
    chrome.runtime.sendMessage(msg, (res) => {
      if (res && res.unpaired) {
        showToast("Pair the extension first — open the HyperFetch popup");
        return;
      }
      if (chrome.runtime.lastError || !res || !res.ok) {
        if (opts.quiet) return;
        if (!fallBack) {
          showToast("App offline — queued until HyperFetch is running");
          return;
        }
        showToast("App offline — downloading in browser");
        window.location.href = url;
      } else if (!opts.quiet) {
        showToast("Sent to Download Manager");
      }
    });
  } catch (e) {
    // The extension went away between the check above and this call.
    if (!opts.quiet) showToast(UPDATED_MSG);
  }
}

// Capture clicks on magnet: / .torrent links so they go to HyperFetch only,
// instead of the OS default handler (uTorrent etc.) also firing. An explicit
// click fits the manual-capture model; preventDefault stops the navigation that
// would otherwise hand the magnet to the system handler.
document.addEventListener("click", (e) => {
  // Once the extension has updated under this page nothing here can reach it,
  // so the click is left to the browser, which can still hand a magnet to
  // whatever the system has registered for it.
  if (!captureEnabled || extensionGone()) return;
  const a = e.target && e.target.closest && e.target.closest("a[href]");
  if (!a) return;
  const href = a.href || "";
  if (href.startsWith("magnet:") || /\.torrent(\?.*)?$/i.test(href)) {
    e.preventDefault();
    e.stopPropagation();
    sendToApp(href);
  }
}, true);

function showToast(msg) {
  const toast = document.createElement("div");
  toast.textContent = msg;
  toast.style.cssText = `
    position: fixed; bottom: 20px; right: 20px;
    background: linear-gradient(135deg, #6366f1, #8b5cf6);
    color: white; padding: 12px 18px; border-radius: 10px;
    font: 600 13px 'Segoe UI', sans-serif; z-index: 2147483647;
    box-shadow: 0 4px 16px rgba(0,0,0,.45);
  `;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 3000);
}

// --- Media Sniffer UI ---
const sniffedMedia = new Map();
// variant-playlist URLs that belong to a parsed master — suppressed as standalone
// rows so a master isn't duplicated by the chunklists the player also requests.
const hlsVariantUrls = new Set();

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "HYPERFETCH_ADDRESS") {
    // The worker asks this frame's address for a stream the page's list sends.
    // Only for a stream this frame was told of: once "Server 2" has put another
    // player here, the old player's stream is not this page's.
    const ours = sniffedMedia.has(msg.url) || hlsVariantUrls.has(msg.url);
    sendResponse({ href: ours ? location.href : "" });
  } else if (msg.type === "SNIFFED_MEDIA") {
    addSniffedMedia(msg);
  } else if (msg.type === "SNIFFED_HLS_MASTER") {
    addHlsMaster(msg);
  } else if (msg.type === "HYPERFETCH_TOAST") {
    // result of a right-click "Download with HyperFetch" (the menu has no UI)
    showToast(msg.text);
  } else if (msg.type === "HYPERFETCH_GRAB") {
    showGrabPanel(collectLinks(msg.scope));
  } else if (msg.type === "HYPERFETCH_HIDE_BADGES") {
    hideBadges();
  } else if (msg.type === "HYPERFETCH_BADGES_HIDDEN") {
    sendResponse({ hidden: badgeHidden });     // a frame asks the page
  }
});

// ---------------------------------------------------------------------------
// Batch link grabber. The content script is the only side that can see the DOM,
// so the menu item in background.js just asks us to collect and show.

// Extensions worth offering. Deliberately not "every href": a page is mostly
// navigation, and a list padded with links to other pages is a list nobody
// reads.
const GRAB_EXT = new RegExp(
  "\\.(zip|rar|7z|tar|gz|bz2|xz|iso|dmg|exe|msi|apk|deb|rpm|pkg" +
  "|pdf|epub|mobi|djvu|docx?|xlsx?|pptx?|odt|ods|csv|txt|rtf" +
  "|mp4|mkv|avi|mov|wmv|flv|webm|m4v|mpe?g|ts" +
  "|mp3|flac|wav|aac|ogg|opus|m4a|wma" +
  "|jpe?g|png|gif|webp|bmp|svg|tiff?|avif|heic" +
  "|torrent)(\\?|#|$)", "i");

function grabKind(url) {
  if ((url || "").startsWith("magnet:")) return "torrent";
  const m = (url || "").split("?")[0].match(/\.([a-z0-9]{2,5})$/i);
  const e = m ? m[1].toLowerCase() : "";
  if (/^(mp4|mkv|avi|mov|wmv|flv|webm|m4v|mpeg|mpg|ts)$/.test(e)) return "video";
  if (/^(mp3|flac|wav|aac|ogg|opus|m4a|wma)$/.test(e)) return "audio";
  if (/^(jpg|jpeg|png|gif|webp|bmp|svg|tif|tiff|avif|heic)$/.test(e)) return "image";
  if (/^(zip|rar|7z|tar|gz|bz2|xz|iso|dmg)$/.test(e)) return "archive";
  if (/^(exe|msi|apk|deb|rpm|pkg)$/.test(e)) return "app";
  if (e === "torrent") return "torrent";
  return "file";
}

function collectLinks(scope) {
  const out = new Map();                       // url -> {url, name, kind}
  const add = (raw) => {
    if (!raw) return;
    let url = raw;
    if (!url.startsWith("magnet:")) {
      // against the document's base, as the browser resolves the link: a
      // <base href> (single-page apps, file listings) is not the page's
      // address, and the link sent was not the file (B24)
      try { url = new URL(raw, document.baseURI || location.href).href; } catch (e) { return; }
      if (!/^https?:/i.test(url)) return;      // no blob:, data:, javascript:
      if (!GRAB_EXT.test(url)) return;
    }
    if (out.has(url)) return;
    out.set(url, { url, name: filenameFromUrl(url), kind: grabKind(url) });
  };

  if (scope === "images") {
    document.querySelectorAll("img[src]").forEach((i) => add(i.src));
    // the <a> around a thumbnail is usually the full-size original
    document.querySelectorAll("a[href]").forEach((a) => {
      if (a.querySelector("img") && grabKind(a.href) === "image") add(a.href);
    });
    return [...out.values()];
  }

  let roots = [document];
  if (scope === "selection") {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed) return [];
    roots = [];
    for (let i = 0; i < sel.rangeCount; i++) {
      const frag = sel.getRangeAt(i).cloneContents();
      roots.push(frag);
      // a selection that lands INSIDE one link clones no <a> at all
      const anc = sel.getRangeAt(i).commonAncestorContainer;
      const host = anc.nodeType === 1 ? anc : anc.parentElement;
      const near = host && host.closest && host.closest("a[href]");
      if (near) add(near.getAttribute("href"));
    }
  }
  roots.forEach((r) =>
    r.querySelectorAll("a[href]").forEach((a) =>
      add(a.getAttribute ? a.getAttribute("href") : a.href)));
  return [...out.values()];
}

let grabHost = null;

function showGrabPanel(items) {
  if (grabHost) { grabHost.remove(); grabHost = null; }
  if (!items.length) {
    showToast("No downloadable links found here");
    return;
  }
  grabHost = document.createElement("div");
  grabHost.id = "hyperfetch-grab-root";
  grabHost.style.cssText = "all:initial;position:fixed;inset:0;z-index:2147483647;";
  // closed shadow root, like the media panel: the page's own CSS cannot reach
  // in and restyle this, and our styles cannot leak out onto the page
  const root = grabHost.attachShadow({ mode: "closed" });
  const style = document.createElement("style");
  style.textContent = `
    .back{position:fixed;inset:0;background:rgba(0,0,0,.55);
      display:flex;align-items:center;justify-content:center;
      font:13px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;}
    .box{background:#191c25;color:#e8ecf4;border:1px solid #2a2f3b;
      border-radius:14px;width:min(680px,92vw);max-height:82vh;
      display:flex;flex-direction:column;box-shadow:0 18px 48px rgba(0,0,0,.5);}
    .hd{display:flex;align-items:center;gap:10px;padding:14px 16px;
      border-bottom:1px solid #2a2f3b;}
    .hd b{font-size:14px;font-weight:800;}
    .sub{color:#8b97ad;font-size:12px;}
    .tools{display:flex;gap:6px;padding:10px 16px;border-bottom:1px solid #2a2f3b;
      align-items:center;flex-wrap:wrap;}
    button{font:inherit;background:#20242f;color:#e8ecf4;border:1px solid #2a2f3b;
      border-radius:8px;padding:6px 12px;cursor:pointer;}
    button:hover{background:#252a37;}
    button.primary{background:#7c5cff;border-color:#7c5cff;color:#fff;font-weight:700;}
    .list{overflow:auto;padding:6px 8px;}
    .row{display:flex;align-items:center;gap:10px;padding:7px 8px;border-radius:8px;}
    .row:hover{background:#20242f;}
    .row input{width:16px;height:16px;accent-color:#7c5cff;flex:none;}
    .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
    .kind{color:#8b97ad;font-size:11px;flex:none;text-transform:uppercase;
      letter-spacing:.4px;}
    .ft{display:flex;gap:8px;justify-content:flex-end;padding:12px 16px;
      border-top:1px solid #2a2f3b;}
    .count{margin-right:auto;color:#8b97ad;align-self:center;}`;
  root.appendChild(style);

  const back = document.createElement("div");
  back.className = "back";
  const box = document.createElement("div");
  box.className = "box";
  back.appendChild(box);

  const kinds = [...new Set(items.map((i) => i.kind))].sort();
  box.innerHTML =
    `<div class="hd"><b>Downloadable links</b>` +
    `<span class="sub">${items.length} found on this page</span></div>` +
    `<div class="tools"><button id="all">Select all</button>` +
    `<button id="none">Select none</button>` +
    kinds.map((k) => `<button data-kind="${k}">${k}</button>`).join("") +
    `</div><div class="list" id="list"></div>` +
    `<div class="ft"><span class="count" id="count"></span>` +
    `<button id="cancel">Cancel</button>` +
    `<button class="primary" id="send">Send to HyperFetch</button></div>`;

  const list = box.querySelector("#list");
  items.forEach((it, i) => {
    const row = document.createElement("label");
    row.className = "row";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = true;
    cb.dataset.i = String(i);
    const nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = it.name || it.url;
    nm.title = it.url;
    const kd = document.createElement("span");
    kd.className = "kind";
    kd.textContent = it.kind;
    row.append(cb, nm, kd);
    list.appendChild(row);
  });

  const boxes = () => [...list.querySelectorAll("input")];
  const sync = () => {
    const n = boxes().filter((b) => b.checked).length;
    box.querySelector("#count").textContent = `${n} selected`;
    box.querySelector("#send").disabled = n === 0;
  };
  list.addEventListener("change", sync);
  box.querySelector("#all").onclick = () => { boxes().forEach((b) => b.checked = true); sync(); };
  box.querySelector("#none").onclick = () => { boxes().forEach((b) => b.checked = false); sync(); };
  box.querySelectorAll("[data-kind]").forEach((b) => {
    b.onclick = () => {
      boxes().forEach((x) => x.checked = items[+x.dataset.i].kind === b.dataset.kind);
      sync();
    };
  });

  const close = () => { if (grabHost) { grabHost.remove(); grabHost = null; } };
  box.querySelector("#cancel").onclick = close;
  back.addEventListener("click", (e) => { if (e.target === back) close(); });
  // Escape closes it — a full-screen overlay with no keyboard exit is a trap
  const onKey = (e) => {
    if (e.key === "Escape") { close(); document.removeEventListener("keydown", onKey, true); }
  };
  document.addEventListener("keydown", onKey, true);

  box.querySelector("#send").onclick = () => {
    const picked = boxes().filter((b) => b.checked).map((b) => items[+b.dataset.i]);
    close();
    // A panel opened before an update outlives the extension it came from.
    if (extensionGone()) { showToast(UPDATED_MSG); return; }
    // quiet: one toast for the batch, not twenty — and never a navigation
    picked.forEach((it) => sendToApp(it.url, it.name, { quiet: true }));
    showToast(`Sent ${picked.length} link${picked.length === 1 ? "" : "s"} to HyperFetch`);
  };

  sync();
  root.appendChild(back);
  document.documentElement.appendChild(grabHost);
}

function formatSize(bytes) {
  if (!bytes) return "Unknown size";
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return `${bytes.toFixed(1)} ${units[i]}`;
}

function updatePanel() {
  if (IN_FRAME) return;                // one list, the page's: a frame shows its button only
  if (sniffedMedia.size === 0) return;
  if (badgeHidden) return;             // dismissed for this page view
  if (!document.body) return;          // started before the page (document_start): drawn at DOMContentLoaded

  if (!panelContainer) {
    panelContainer = document.createElement("div");
    panelContainer.id = "hyperfetch-media-sniffer-root";
    
    // Attach Shadow DOM to prevent host page CSS conflicts
    panelRoot = panelContainer.attachShadow({mode: 'closed'});
    
    const style = document.createElement("style");
    style.textContent = `
      #wrapper {
        position: fixed; top: 20px; right: 20px;
        z-index: 2147483647;
        font-family: 'Segoe UI', system-ui, sans-serif;
      }
      #toggle {
        background: linear-gradient(135deg, #6366f1, #8b5cf6);
        color: white; border: none; border-radius: 20px;
        padding: 10px 16px; font-weight: bold; cursor: grab;
        box-shadow: 0 4px 12px rgba(0,0,0,0.3);
        display: flex; align-items: center; gap: 8px;
        transition: transform 0.2s; font-size: 13px;
        touch-action: none;
      }
      #toggle:active { cursor: grabbing; }
      #toggle:hover { transform: scale(1.05); }
      #list-container {
        display: none; background: #111a2e;
        border: 1px solid #243352; border-radius: 12px;
        margin-bottom: 10px; width: 320px; max-height: 400px;
        overflow-y: auto; box-shadow: 0 8px 24px rgba(0,0,0,0.5);
        color: #e5e9f5; flex-direction: column;
      }
      .header {
        padding: 12px 16px; background: #1a2540;
        border-bottom: 1px solid #243352; font-weight: 600;
        border-radius: 12px 12px 0 0; display: flex;
        justify-content: space-between; align-items: center; font-size: 14px;
      }
      .close-btn { 
        cursor: pointer; color: #8b97b8; background: none; 
        border: none; font-size: 18px; padding: 0; 
      }
      .close-btn:hover { color: white; }
      .hdr-btns { display: flex; align-items: center; gap: 10px; }
      .hide-btn {
        cursor: pointer; color: #8b97b8; background: none; font-size: 12px;
        border: 1px solid #243352; border-radius: 6px; padding: 2px 8px;
      }
      .hide-btn:hover { color: white; }
      .item {
        padding: 12px 16px; border-bottom: 1px solid #243352;
        display: flex; flex-direction: column; gap: 6px;
      }
      .item:last-child { border-bottom: none; }
      .filename { font-weight: 600; font-size: 13px; word-break: break-all; }
      .meta { font-size: 11px; color: #8b97b8; }
      .variant-row {
        display: flex; align-items: center; justify-content: space-between;
        gap: 8px; padding-top: 6px;
      }
      .variant-row .meta { flex: 1; }
      .btn-download {
        background: #243352; color: white; border: none;
        padding: 6px 12px; border-radius: 6px; cursor: pointer;
        font-size: 12px; font-weight: bold; align-self: flex-start;
      }
      .btn-download:hover { background: #6366f1; }
      ::-webkit-scrollbar { width: 8px; }
      ::-webkit-scrollbar-thumb { background: #243352; border-radius: 4px; }
      ::-webkit-scrollbar-thumb:hover { background: #6366f1; }
      /* drag-to-dismiss target: only rendered while a drag is in progress, and
         pointer-events:none so it never steals the drag's pointer capture —
         the hit test is done in code against its rect */
      #dropzone {
        position: fixed; left: 50%; bottom: 26px;
        transform: translateX(-50%) scale(0.92);
        z-index: 2147483646; pointer-events: none;
        display: none; flex-direction: column; align-items: center; gap: 7px;
        padding: 13px 22px 11px; border-radius: 16px;
        background: rgba(17,26,46,0.94); border: 1px solid #243352;
        color: #8b97b8; font-family: 'Segoe UI', system-ui, sans-serif;
        font-size: 12px; font-weight: 600; white-space: nowrap;
        box-shadow: 0 8px 24px rgba(0,0,0,0.45);
        opacity: 0; transition: opacity .14s ease, transform .14s ease;
      }
      #dropzone.show { display: flex; opacity: 1; transform: translateX(-50%) scale(1); }
      #dropzone.armed {
        border-color: #f87171; color: #fff;
        background: rgba(248,113,113,0.20);
        transform: translateX(-50%) scale(1.06);
      }
      #dz-x {
        width: 34px; height: 34px; border-radius: 50%;
        display: flex; align-items: center; justify-content: center;
        background: #243352; color: #e5e9f5; font-size: 15px;
        transition: background .14s ease;
      }
      #dropzone.armed #dz-x { background: #f87171; color: #fff; }
    `;
    panelRoot.appendChild(style);
    
    const wrapper = document.createElement("div");
    wrapper.id = "wrapper";
    
    const listContainer = document.createElement("div");
    listContainer.id = "list-container";
    
    // Hide every download button for this page view. Dropping the panel on
    // the target did it, and nothing else: "Hide buttons" is the same with
    // one click, for those who cannot drag (WCAG 2.5.7, 2026-12-06). The
    // corner is NOT re-persisted - otherwise dismissing would also move the
    // panel to a bottom corner on the next page.
    const dismissAll = () => {
      hideBadges();
      try { chrome.runtime.sendMessage({ type: "HYPERFETCH_HIDE_BADGES" }, () => void chrome.runtime.lastError); }
      catch (e) { /* the extension was reloaded: this page's own are gone */ }
      panelContainer.remove();
      panelContainer = null; panelRoot = null;
      showToast("Download buttons hidden — reload the page to bring them back");
    };

    const header = document.createElement("div");
    header.className = "header";
    header.innerHTML = `<span>Media Found</span><span class="hdr-btns">` +
      `<button class="hide-btn" title="Hide every download button on this page until it is reloaded">Hide buttons</button>` +
      `<button class="close-btn" aria-label="Close list">&times;</button></span>`;
    header.querySelector(".close-btn").onclick = () => {
      listContainer.style.display = "none";
    };
    header.querySelector(".hide-btn").onclick = dismissAll;
    listContainer.appendChild(header);
    
    const itemsDiv = document.createElement("div");
    itemsDiv.id = "items";
    listContainer.appendChild(itemsDiv);
    
    const toggle = document.createElement("button");
    toggle.id = "toggle";
    // click toggles the list; a DRAG (past a small threshold) moves the panel and
    // snaps it to the nearest corner on release (persisted, shared across sites)
    let dragged = false;
    toggle.onclick = () => {
      if (dragged) { dragged = false; return; }    // suppress the click after a drag
      listContainer.style.display = listContainer.style.display === "flex" ? "none" : "flex";
    };
    // drag-to-dismiss target, revealed at the bottom centre during a drag
    const dropZone = document.createElement("div");
    dropZone.id = "dropzone";
    dropZone.innerHTML = `<div id="dz-x">&#10005;</div><span>Release to hide</span>`;

    // is the pointer over the dismiss target? Rect + padding (not a radius) so
    // the hit area matches what the user actually sees, plus a little slack.
    const overDropZone = (x, y) => {
      if (!dropZone.classList.contains("show")) return false;
      const r = dropZone.getBoundingClientRect();
      const pad = 20;
      return x >= r.left - pad && x <= r.right + pad &&
             y >= r.top - pad && y <= r.bottom + pad;
    };
    toggle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const startX = e.clientX, startY = e.clientY;
      const rect = wrapper.getBoundingClientRect();
      const offX = startX - rect.left, offY = startY - rect.top;
      let armed = false;
      const move = (ev) => {
        if (!dragged && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 6) return;
        if (!dragged) dropZone.classList.add("show");   // reveal only once dragging starts
        dragged = true;
        wrapper.style.top = (ev.clientY - offY) + "px";
        wrapper.style.left = (ev.clientX - offX) + "px";
        wrapper.style.right = "auto"; wrapper.style.bottom = "auto";
        armed = overDropZone(ev.clientX, ev.clientY);
        dropZone.classList.toggle("armed", armed);
      };
      const up = (ev) => {
        window.removeEventListener("pointermove", move, true);
        window.removeEventListener("pointerup", up, true);
        dropZone.classList.remove("show", "armed");
        if (!dragged) return;
        if (armed) {                         // dropped on the target
          dismissAll();
          return;
        }
        // snap to the nearest corner and persist it
        const r = wrapper.getBoundingClientRect();
        const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
        badgeCorner = (cy < window.innerHeight / 2 ? "top" : "bottom") + "-" +
                      (cx < window.innerWidth / 2 ? "left" : "right");
        try { chrome.storage.local.set({ badgeCorner }); } catch (e) { /* updated under this page */ }
        applyBadgeCorner();
      };
      window.addEventListener("pointermove", move, true);
      window.addEventListener("pointerup", up, true);
    });

    wrapper.appendChild(listContainer);
    wrapper.appendChild(toggle);
    panelRoot.appendChild(wrapper);
    panelRoot.appendChild(dropZone);
    document.body.appendChild(panelContainer);
    applyBadgeCorner();                            // pin to the saved corner
  }
  
  const toggle = panelRoot.getElementById("toggle");
  toggle.innerHTML = `<span>⬇️ Download Media (${sniffedMedia.size})</span>`;
  
  const itemsDiv = panelRoot.getElementById("items");
  itemsDiv.innerHTML = "";
  
  Array.from(sniffedMedia.values()).reverse().forEach(media => {
    const item = document.createElement("div");
    item.className = "item";
    if (media.isMaster) renderMasterItem(item, media);
    else renderSingleItem(item, media);
    itemsDiv.appendChild(item);
  });
}

const STREAM_BADGE =
  '<span style="background:#6366f1;color:#fff;border-radius:4px;' +
  'padding:1px 6px;font-size:10px;margin-left:6px;">STREAM</span>';

function renderSingleItem(item, media) {
  // Built with DOM methods (not innerHTML) — media.filename / media.mime are
  // host-controlled. media.mime is the raw Content-Type header verbatim, so a
  // malicious origin could otherwise inject e.g. `<img src=x onerror=...>` and
  // get script execution inside our shadow DOM.
  const name = document.createElement("div");
  name.className = "filename";
  name.textContent = media.filename || "";
  if (media.kind === "hls") name.insertAdjacentHTML("beforeend", STREAM_BADGE);
  const meta = document.createElement("div");
  meta.className = "meta";
  const sizeTxt = media.kind === "hls" ? "Video stream" : formatSize(media.size);
  meta.textContent = `${sizeTxt} • ${media.mime || 'unknown'}`;
  const btn = document.createElement("button");
  btn.className = "btn-download";
  btn.textContent = "Download with HyperFetch";
  btn.onclick = (e) => {
    e.preventDefault();
    sendToApp(media.url, media.filename, { frameId: media.frameId });
  };
  item.appendChild(name);
  item.appendChild(meta);
  item.appendChild(btn);
}

function bitrateText(bps) {
  if (!bps) return '';
  return bps >= 1e6 ? (bps / 1e6).toFixed(1) + ' Mbps'
                    : Math.round(bps / 1e3) + ' kbps';
}

// A master playlist: title header + one selectable row per quality variant.
// Built with DOM methods (not innerHTML) since variant URLs/labels are
// host-controlled.
function renderMasterItem(item, media) {
  const head = document.createElement("div");
  head.className = "filename";
  head.textContent = media.title;
  head.insertAdjacentHTML("beforeend", STREAM_BADGE);
  item.appendChild(head);

  media.variants.forEach((v) => {
    const row = document.createElement("div");
    row.className = "variant-row";

    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = [v.label, v.size ? '~' + formatSize(v.size) : null,
                        bitrateText(v.bandwidth)].filter(Boolean).join(' • ');

    const btn = document.createElement("button");
    btn.className = "btn-download";
    btn.textContent = "Download " + v.label;
    btn.onclick = (e) => {
      e.preventDefault();
      sendToApp(v.url, media.title + ' ' + v.label + '.m3u8',
                { hlsMaster: media.master, frameId: media.frameId });
    };

    row.appendChild(meta);
    row.appendChild(btn);
    item.appendChild(row);
  });
}

function addSniffedMedia(media) {
  if (hlsVariantUrls.has(media.url)) return;  // already listed under a master
  const owner = media.owner;                  // the element that plays it by this address
  delete media.owner;
  const had = sniffedMedia.get(media.url);
  if (had) {
    if (owner) ownedBy(had, owner);
    return;
  }
  if (owner) ownedBy(media, owner);
  // generic stream names (master.m3u8, index.m3u8…) -> use the page title
  if (!media.filename || isGenericName(media.filename)) {
    media.filename = buildName(sanitizeName(document.title), media.url, media.kind);
  }
  sniffedMedia.set(media.url, media);
  updatePanel();
  // a sniffed stream can make a blob/MSE <video> downloadable -> attach a badge
  try { syncOverlays(); scheduleReposition(); } catch (e) { /* ignore */ }
}

// A parsed HLS master: one entry exposing every quality variant. `url` is the
// best variant so the existing badge / bestSniffedStream path grabs top quality.
function addHlsMaster(msg) {
  const variants = msg.variants || [];
  variants.forEach((v) => {
    hlsVariantUrls.add(v.url);
    sniffedMedia.delete(v.url);  // drop a chunklist row that arrived before the master
  });
  const existing = sniffedMedia.get(msg.url);
  if (existing && existing.isMaster) return;
  const title = sanitizeName(document.title) || 'video';
  const best = variants[0];
  sniffedMedia.set(msg.url, {
    url: best ? best.url : msg.url,
    master: msg.url,             // sent with the quality picked (sendToApp)
    kind: 'hls',
    isMaster: true,
    title: title,
    variants: variants,
    size: best ? best.size : 0,
    mime: 'application/x-mpegurl',
    frameId: msg.frameId,
    duration: msg.duration || 0,
    live: !!msg.live
  });
  updatePanel();
  try { syncOverlays(); scheduleReposition(); } catch (e) { /* ignore */ }
}

function filenameFromUrl(url) {
  return (url || '').split('?')[0].split('/').pop() || 'media_file';
}

// ---- name the saved file after the actual video title, not the URL ----
function sanitizeName(s) {
  return (s || '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ')  // illegal filename chars
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/, '')                    // no trailing dot/space
    .slice(0, 120);
}

function extFromUrl(url) {
  const m = (url || '').split('?')[0].match(/\.([a-z0-9]{2,5})$/i);
  return m ? m[1].toLowerCase() : '';
}

// Generic stream filenames carry no information — treat them as "no name".
function isGenericName(name) {
  return /^(master|index|playlist|chunklist|prog_index|media|video|stream|manifest)\.?/i
    .test((name || '').trim());
}

// Best human title for a video element: element hints -> nearby heading ->
// page og:title / <title>.
function videoTitle(video) {
  const attrs = [
    video.getAttribute && video.getAttribute('title'),
    video.getAttribute && video.getAttribute('aria-label'),
    video.getAttribute && video.getAttribute('data-title'),
  ];
  for (const a of attrs) {
    const c = sanitizeName(a);
    if (c) return c;
  }
  // climb a few ancestors looking for a caption/heading/title element - one
  // that can be seen: Vimeo's player keeps a hidden "Playing in
  // picture-in-picture" notice with "title" in its class
  const seen = (c) => typeof c.checkVisibility !== 'function' ||
    c.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  let el = video;
  for (let depth = 0; el && depth < 5; depth++, el = el.parentElement) {
    const caps = el.querySelectorAll ?
      el.querySelectorAll('figcaption, h1, h2, [itemprop="name"], [class*="title" i]') : [];
    for (const cap of caps) {
      if (!seen(cap)) continue;
      const c = sanitizeName(cap.textContent);
      if (c && c.length > 1) return c;
    }
  }
  const meta = document.querySelector(
    'meta[property="og:title"], meta[name="og:title"], meta[name="twitter:title"]');
  const metaTitle = sanitizeName(meta && meta.getAttribute('content'));
  if (metaTitle) return metaTitle;
  return sanitizeName(document.title);
}

// Build the saved filename: <title>.<ext>. HLS stays .m3u8 so the app rewrites
// it to .ts; direct files keep their real extension.
function buildName(title, url, kind) {
  const ext = kind === 'hls' ? 'm3u8' : (extFromUrl(url) || 'mp4');
  let base = sanitizeName(title);
  if (!base) {
    const fromUrl = filenameFromUrl(url).replace(/\.[a-z0-9]+$/i, '');
    base = isGenericName(fromUrl) ? '' : sanitizeName(fromUrl);
  }
  if (!base) base = 'video';
  base = base.replace(new RegExp('\\.' + ext + '$', 'i'), '');  // avoid double ext
  return base + '.' + ext;
}

// ===================================================================
//  Per-element download badge
//  A floating "Download" button pinned to the TOP-RIGHT corner of every
//  downloadable <video>. It must NOT be a child of <video> (children of a
//  <video> are fallback content and never render). Instead each badge is a
//  position:fixed shadow-DOM host tracked to the video's bounding rect, so it
//  works for blob:/MSE players too (via a network-sniffed stream) and follows
//  scroll / resize / fullscreen.
// ===================================================================
const videoOverlays = new Map();   // HTMLVideoElement -> { host, btn }
// skip tiny thumbnails / tracking pixels. This script runs in every frame
// (1.9.6, for embedded players); inside one only a player's size counts -
// advert frames (300x250, 336x280) hold videos too.
const IN_FRAME = window.self !== window.top;
const MIN_W = IN_FRAME ? 400 : 120, MIN_H = IN_FRAME ? 225 : 68;
// Under this a box (a thumbnail) gets a round arrow, not "Download": the full
// button covered most of one, and a preview stopped when the pointer met it.
// 480x270 since 1.9.10: grid tiles run 300-420 px wide (YouTube's ~400x225),
// and at 360x200 those still got the full button.
const FULL_W = 480, FULL_H = 270;

// The panel's hide drop hides every button in the tab: the worker passes it
// on to the frames. A frame that loads later (another player) asks the page
// before its first; no answer (worker restarting) is "not hidden".
let hiddenKnown = !IN_FRAME, hiddenAsked = false;
function hideBadges() {
  badgeHidden = true;
  videoOverlays.forEach((ov) => ov.host.remove());
  videoOverlays.clear();
}
function askHidden() {
  if (hiddenAsked) return;
  hiddenAsked = true;
  const known = (res) => {
    hiddenKnown = true;
    if (res && res.hidden) hideBadges();
    else { syncOverlays(); scheduleReposition(); }
  };
  try {
    chrome.runtime.sendMessage({ type: "HYPERFETCH_BADGES_HIDDEN" }, (res) => {
      void chrome.runtime.lastError;
      known(res);
    });
  } catch (e) { known(null); }
}

// A stream is the player's own video when its length is the player's: within
// SAME_*, the difference a playlist's rounded segment lengths make. Past
// OTHER_* it is another video. In between it may be either (some playlists
// round every segment up), so it stays in, behind one that matches.
const SAME_LENGTH_S = 2, SAME_LENGTH_PART = 0.02;
const OTHER_LENGTH_S = 10, OTHER_LENGTH_PART = 0.25;
// A file with fewer bytes than this per second of the player's video cannot be
// that video: 8 kB/s is 64 kbit/s, less than any picture needs.
const MIN_BYTES_PER_S = 8000;

// The site a host belongs to: its last two labels, three where the second-last
// is one of the short public ones (co.uk, com.au). It only puts the page's own
// media hosts ahead of anybody else's.
function siteOf(host) {
  const p = String(host || '').toLowerCase().split('.').filter(Boolean);
  if (p.length <= 2) return p.join('.');
  const short = p[p.length - 1].length === 2 && /^(co|com|org|net|gov|edu|ac)$/.test(p[p.length - 2]);
  return p.slice(short ? -3 : -2).join('.');
}

// A sniffed address that a <video>/<audio> on the page plays as its own src is
// that element's: a clip a thumbnail plays on hover, a trailer. It stays so
// after the element is gone. It is never ANOTHER player's stream - but it may
// well be its own element's: <video src="…m3u8"> that a script then takes over
// plays the same playlist through a blob.
function ownedBy(m, el) {
  m.owned = true;
  (m.owners || (m.owners = new WeakSet())).add(el);
}

function markOwnedStreams() {
  document.querySelectorAll('video, audio').forEach((el) => {
    const own = [el.currentSrc, el.src];
    el.querySelectorAll('source').forEach((s) => own.push(s.src));
    own.forEach((u) => {
      const m = u && sniffedMedia.get(u);
      if (m) ownedBy(m, el);
    });
  });
}

// The network-sniffed stream a blob/MSE <video> is playing, or null.
//
// It was the newest stream seen in the tab, HLS first. Seen 2026-10-03 on one
// video page: an ad network's live stream that had started after the film, and
// the "-preview.webm" a thumbnail plays on hover, were each sent in the film's
// place, named after the page. So a stream has to be able to be this player's:
//   - not one ANOTHER element plays by its own address;
//   - not one another frame asked for: the worker sends a frame only the
//     streams it asked for (1.9.6), as a player's requests come from its own;
//   - for a player that has a length: not a live stream, not a stream of
//     another length, not a file too small for that length.
// Among those left: one whose length is the player's, then the page's own
// site, then HLS before a file, then the newest - the old rule, last.
function bestSniffedStream(video) {
  markOwnedStreams();
  const length = video ? video.duration : NaN;
  const hasLength = Number.isFinite(length) && length > 0;
  const page = siteOf(location.hostname);
  let best = null, bestRank = null, order = 0;
  sniffedMedia.forEach((m) => {
    order++;
    if (!m.url || m.url.startsWith('blob:') || m.url.startsWith('data:')) return;
    // the page is sent its frames' streams too, for its list: not for its button
    if (!IN_FRAME && m.frameId > 0) return;
    if (m.owned && !(video && m.owners && m.owners.has(video))) return;
    let same = 0;
    if (hasLength) {
      if (m.live) return;
      if (m.duration > 0) {
        const off = Math.abs(m.duration - length);
        if (off > Math.max(OTHER_LENGTH_S, length * OTHER_LENGTH_PART)) return;
        same = off <= Math.max(SAME_LENGTH_S, length * SAME_LENGTH_PART) ? 2 : 1;
      } else if (m.kind === 'file' && m.size > 0 && m.size < length * MIN_BYTES_PER_S) {
        return;
      }
    } else if (length === Infinity && m.live) {
      same = 2;                              // a broadcast, and so is the player's
    }
    let host = '';
    try { host = new URL(m.url).hostname; } catch (e) { /* not an address; no site */ }
    const rank = [same, siteOf(host) === page ? 1 : 0, m.kind === 'hls' ? 1 : 0, order];
    const better = !bestRank || rank.some((r, i) =>
      r > bestRank[i] && rank.slice(0, i).every((q, j) => q === bestRank[j]));
    if (better) { best = m; bestRank = rank; }
  });
  return best;
}

// The stream each player was last found on through MSE, and on which page.
const lastStreamOf = new WeakMap();   // HTMLVideoElement -> { stream, page }

// The stream this player was on before a file from somewhere else took it over,
// or null. Seen in a real browser, 2026-10-04: the player attaches the film (a
// blob); three seconds later a pre-roll advert takes the SAME element over with
// a file of its own, on the ad network's host; afterwards the film comes back.
// A badge that read the element's address sent the advert, named after the page.
// A file on the page's own site, or on the film's, is the page's own doing - a
// change of quality, a fallback - and is the video. Forgotten on the next page.
function interruptedStream(video, src) {
  const was = lastStreamOf.get(video);
  if (!was || was.page !== location.href) return null;
  if (!Array.from(sniffedMedia.values()).includes(was.stream)) return null;
  const site = (u) => { try { return siteOf(new URL(u).hostname); } catch (e) { return ''; } };
  const now = site(src);
  if (now === siteOf(location.hostname) || now === site(was.stream.url)) return null;
  return was.stream;
}

// Resolve what a video element would download, or null if nothing grabbable.
// The saved filename is the video's title (from the page), not the URL.
function getVideoDownload(video) {
  const title = videoTitle(video);
  const cands = [video.currentSrc, video.src];
  video.querySelectorAll('source').forEach((s) => cands.push(s.src));
  for (const u of cands) {
    if (u && /^https?:/i.test(u)) {
      const held = interruptedStream(video, u);
      if (held) {
        return { url: held.url, kind: held.kind, filename: buildName(title, held.url, held.kind),
                 variants: held.variants || [], master: held.master || '' };
      }
      const kind = /\.m3u8(\?.*)?$/i.test(u) ? 'hls' : 'file';
      const m = sniffedMedia.get(u);
      const variants = m && m.variants ? m.variants : [];
      return { url: u, kind, filename: buildName(title, u, kind), variants,
               master: (m && m.master) || '' };
    }
  }
  // MSE / blob element with no direct file -> fall back to a sniffed stream.
  // Only for a player that has something attached (a blob, or a MediaSource
  // handed over as srcObject): one showing a poster has asked for nothing yet,
  // so nothing sniffed so far is its video.
  const src = video.currentSrc || video.src || '';
  const attached = src.startsWith('blob:') || src.startsWith('mediasource:') ||
    (!src && !!video.srcObject);
  if (attached) {
    const s = bestSniffedStream(video);
    if (s) {
      lastStreamOf.set(video, { stream: s, page: location.href });
      return { url: s.url, kind: s.kind, filename: buildName(title, s.url, s.kind),
               variants: s.variants || [], master: s.master || '' };
    }
  }
  return null;
}

function createOverlay(video) {
  const host = document.createElement('div');
  host.className = 'hyperfetch-video-badge';
  host.style.cssText =
    'position:fixed;z-index:2147483647;margin:0;padding:0;border:0;' +
    'background:transparent;pointer-events:none;display:none;';
  const shadow = host.attachShadow({ mode: 'closed' });
  const style = document.createElement('style');
  style.textContent = `
    .badge-container {
      position: relative;
      display: inline-block;
      pointer-events: auto;
    }
    .btn-group {
      display: flex;
      align-items: stretch;
      background: linear-gradient(135deg, #6366f1, #8b5cf6);
      border-radius: 999px;
      box-shadow: 0 4px 14px rgba(0,0,0,.45);
      opacity: 0.9;
      transition: opacity 0.15s, transform 0.15s;
    }
    .btn-group:hover {
      opacity: 1;
      transform: scale(1.05);
    }
    .btn {
      border: none; background: transparent; color: #fff;
      font: 700 12px/1 'Segoe UI', system-ui, sans-serif;
      padding: 7px 12px; cursor: pointer; white-space: nowrap;
      display: inline-flex; align-items: center; gap: 6px;
    }
    .btn-arrow {
      border: none; background: transparent; color: #fff;
      padding: 0 8px 0 4px; cursor: pointer;
      display: none; align-items: center; justify-content: center;
      border-left: 1px solid rgba(255,255,255,0.2);
    }
    /* The menu hangs 8px below the button, and that gap has to belong to the
       badge: leaving the badge closes the menu, so a gap that belonged to the
       page underneath closed it on the way down to the options. The
       wrapper's padding is the bridge; with the menu closed the wrapper has
       no width, so it covers nothing on the page. */
    .menu-wrap {
      position: absolute; top: 100%; right: 0; padding-top: 8px;
    }
    .menu {
      background: #111a2e; border: 1px solid #243352;
      border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,0.5);
      display: none; flex-direction: column; min-width: 180px;
      overflow: hidden; font-family: 'Segoe UI', system-ui, sans-serif;
    }
    .menu.open { display: flex; }
    .menu-item {
      padding: 10px 14px; background: transparent; border: none;
      color: #e5e9f5; font-size: 12px; cursor: pointer;
      text-align: left; display: flex; flex-direction: column; gap: 4px;
      border-bottom: 1px solid #243352;
    }
    .menu-item:last-child { border-bottom: none; }
    .menu-item:hover { background: #1a2540; }
    .menu-item .meta { font-size: 10px; color: #8b97b8; }
    .ico { font-size: 13px; line-height: 1; }
    .small .btn {
      width: var(--side); height: var(--side); padding: 0; justify-content: center;
    }
    .small .ico { font-size: calc(var(--side) * 0.6); }
    .small .lbl, .small .btn-arrow { display: none !important; }
  `;

  const container = document.createElement('div');
  container.className = 'badge-container';

  const group = document.createElement('div');
  group.className = 'btn-group';

  const btnMain = document.createElement('button');
  btnMain.className = 'btn';
  btnMain.type = 'button';
  btnMain.innerHTML = '<span class="ico" aria-hidden="true">⬇</span><span class="lbl">Download</span>';
  // Named in words of its own: small (a thumbnail's arrow) its word is hidden,
  // and a screen reader said "down arrow, button" (2026-12-06).
  const NAME = 'Download with HyperFetch';
  btnMain.setAttribute('aria-label', NAME);

  const btnArrow = document.createElement('button');
  btnArrow.className = 'btn-arrow';
  btnArrow.type = 'button';
  btnArrow.innerHTML = '▼';
  btnArrow.setAttribute('aria-label', 'Choose quality');
  btnArrow.setAttribute('aria-haspopup', 'true');
  btnArrow.setAttribute('aria-expanded', 'false');

  const menu = document.createElement('div');
  menu.className = 'menu';

  group.appendChild(btnMain);
  group.appendChild(btnArrow);
  container.appendChild(group);
  const menuWrap = document.createElement('div');
  menuWrap.className = 'menu-wrap';
  menuWrap.appendChild(menu);
  container.appendChild(menuWrap);
  shadow.appendChild(style);
  shadow.appendChild(container);

  let currentDl = null;
  const setOpen = (on) => {
    menu.classList.toggle('open', on);
    btnArrow.setAttribute('aria-expanded', String(on));
  };
  const sent = () => {                     // shown, and said: "Sent to HyperFetch"
    const lbl = btnMain.querySelector('.lbl');
    if (lbl) lbl.textContent = 'Sent ✓';
    btnMain.setAttribute('aria-label', 'Sent to HyperFetch');
    setTimeout(() => {
      if (lbl) lbl.textContent = 'Download';
      btnMain.setAttribute('aria-label', NAME);
    }, 2000);
  };

  btnMain.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    // what the player holds now: a page can load its next video into the same
    // element, and the badge was last drawn up to half a second ago
    updateState(getVideoDownload(video));
    if (!currentDl) return;
    sendToApp(currentDl.url, currentDl.filename, { hlsMaster: currentDl.master });
    setOpen(false);
    sent();
  });

  btnArrow.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    setOpen(!menu.classList.contains('open'));
  });

  container.addEventListener('mouseleave', () => {
    setOpen(false);
  });

  (document.fullscreenElement || document.body).appendChild(host);

  const updateState = (dl) => {
    currentDl = dl;
    if (dl && dl.variants && dl.variants.length > 1) {
      btnArrow.style.display = 'flex';
      menu.innerHTML = '';
      dl.variants.forEach(v => {
        const item = document.createElement('button');
        item.className = 'menu-item';
        
        const label = document.createElement('span');
        label.style.fontWeight = 'bold';
        label.textContent = "Download " + v.label;
        item.appendChild(label);

        const meta = document.createElement('span');
        meta.className = 'meta';
        const metaText = [v.size ? '~' + formatSize(v.size) : null, bitrateText(v.bandwidth)].filter(Boolean).join(' • ');
        if (metaText) {
            meta.textContent = metaText;
            item.appendChild(meta);
        }

        item.onclick = (e) => {
          e.preventDefault();
          e.stopPropagation();
          const name = currentDl.filename.replace(/\.m3u8$/i, '') + ' ' + v.label + '.m3u8';
          sendToApp(v.url, name, { hlsMaster: currentDl.master });
          setOpen(false);
          sent();
        };
        menu.appendChild(item);
      });
    } else {
      btnArrow.style.display = 'none';
      menu.innerHTML = '';
      setOpen(false);
    }
  };

  // the size for a box w x h: the full button, or an arrow 15% of its shorter
  // side (24-30 px). Told only when it changes - this runs on every placement.
  let side = 0;
  const fit = (w, h) => {
    const small = w < FULL_W || h < FULL_H;
    const s = small ? Math.round(Math.max(24, Math.min(30, Math.min(w, h) * 0.15))) : 0;
    if (s !== side) {
      side = s;
      container.classList.toggle('small', small);
      if (small) container.style.setProperty('--side', s + 'px');
    }
    return side;
  };

  return { host, updateState, fit };
}

function positionOverlay(video, ov) {
  const r = video.getBoundingClientRect();
  const vw = window.innerWidth, vh = window.innerHeight;
  const visible =
    captureEnabled && video.isConnected &&
    r.width >= MIN_W && r.height >= MIN_H &&
    r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  if (!visible) { ov.host.style.display = 'none'; return; }
  ov.host.style.display = 'block';
  const side = ov.fit(r.width, r.height), gap = side ? 6 : 10;
  const hw = ov.host.offsetWidth || side || 118, hh = ov.host.offsetHeight || side || 32;
  const top = Math.max(2, Math.min(vh - hh - 2, r.top + gap));
  const left = Math.max(2, Math.min(vw - hw - 2, r.right - hw - gap));
  ov.host.style.top = top + 'px';
  ov.host.style.left = left + 'px';
}

// add badges for downloadable videos, drop them when video/stream goes away
function syncOverlays() {
  if (badgeHidden) return;
  document.querySelectorAll('video').forEach((v) => {
    const dl = getVideoDownload(v);
    if (!dl) return;
    let ov = videoOverlays.get(v);
    if (!ov) {
      if (!hiddenKnown) { askHidden(); return; }
      ov = createOverlay(v);
      videoOverlays.set(v, ov);
    }
    ov.updateState(dl);
  });
  videoOverlays.forEach((ov, v) => {
    if (!v.isConnected || !getVideoDownload(v)) {
      ov.host.remove();
      videoOverlays.delete(v);
    }
  });
}

// reposition (rAF-throttled, not a continuous loop -> no idle CPU burn)
let _rafPending = false;
function positionAll() {
  _rafPending = false;
  videoOverlays.forEach((ov, v) => positionOverlay(v, ov));
}
// Only while there is a button to move: this runs twice a second in every
// frame, and 60 frames asking for nothing cost ~1 s of CPU per 20 s.
function scheduleReposition() {
  if (_rafPending || !videoOverlays.size) return;
  _rafPending = true;
  requestAnimationFrame(positionAll);
}

window.addEventListener('scroll', scheduleReposition, true);
window.addEventListener('resize', scheduleReposition, true);
document.addEventListener('fullscreenchange', () => {
  const container = document.fullscreenElement || document.body;
  videoOverlays.forEach((ov) => container.appendChild(ov.host));
  scheduleReposition();
});

// new/removed <video> elements anywhere on the page
const _videoObserver = new MutationObserver(() => { syncOverlays(); scheduleReposition(); });
function watchVideos() {
  try {
    _videoObserver.observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) { /* documentElement not ready yet: watched again at DOMContentLoaded */ }
}
watchVideos();

// Also scan the DOM for static media (direct <video>/<audio> src and <source>).
// Note: streaming sites use Media Source Extensions -> the src is a blob: URL
// that points at in-memory buffers, NOT a downloadable file. Those can only be
// grabbed via the HLS/DASH manifest the network sniffer catches above.
function scanDom() {
  if (!captureEnabled) return;

  // keep the per-element download badges in sync, then reposition
  try {
    syncOverlays();
    scheduleReposition();
  } catch (e) {
    console.error('HyperFetch overlay error:', e);
  }

  document.querySelectorAll('video, audio').forEach(v => {
    const urls = [];
    if (v.currentSrc) urls.push(v.currentSrc);
    if (v.src) urls.push(v.src);
    v.querySelectorAll('source').forEach(s => { if (s.src) urls.push(s.src); });
    urls.forEach(u => {
      if (!u || u.startsWith('blob:') || u.startsWith('data:')) return;
      const isHls = /\.m3u8(\?.*)?$/i.test(u);
      addSniffedMedia({
        url: u,
        filename: u.split('?')[0].split('/').pop() || 'media_file',
        mime: isHls ? 'application/x-mpegurl' : (v.tagName === 'VIDEO' ? 'video/mp4' : 'audio/mp3'),
        size: 0,
        kind: isHls ? 'hls' : 'file',
        owner: v                    // this element's own; never another player's
      });
    });
  });
}
setInterval(scanDom, 500);

// Run immediately on page load. Started at document_start (1.9.6) - so a
// player's stream sniffed while its page loads is not missed - the page has
// no body yet: the list and the video watcher wait for DOMContentLoaded.
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => {
    watchVideos();
    updatePanel();
    setTimeout(scanDom, 100);
  });
} else {
  setTimeout(scanDom, 100);
}
