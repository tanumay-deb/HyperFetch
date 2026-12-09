# Store submission notes (Chrome, Edge, Firefox)

Copy/paste material and reviewer justifications for publishing the
"HyperFetch" extension. The desktop app must be installed
separately (the extension is a thin bridge to it).

---

## Links each listing carries

The three addresses, the same in every store:

| | Address |
| --- | --- |
| Website / homepage | `https://tanumay-deb.github.io/HyperFetch/` |
| Support | `https://github.com/tanumay-deb/HyperFetch/issues` |
| Privacy policy | `https://tanumay-deb.github.io/HyperFetch/privacy.html` |
| The desktop app (in the description) | `https://github.com/tanumay-deb/HyperFetch/releases/latest` |
| HyperFetch on the web (in the description) | `https://hyperfetch-dl.duckdns.org/` |

Use the support URL rather than an e-mail address: a listing's contact field
is public and listings are scraped.

A listing has one website field. It stays the GitHub Pages site while the
hosted site (`hyperfetch-dl.duckdns.org`) runs on a PC: that site answers
"offline" (a 503) whenever the PC is off, Edge opens the website link during
review, and the Pages site is the page about the extension and the app. The
hosted site goes in the description instead. Once it runs on a server that is
always on, it can take the website field if it is to be the main site.

A store's link does little for search by itself: the stores mark outgoing
links nofollow, or send them through a redirect. What gets the hosted site
into Google is Search Console (submit `sitemap.xml`, then "Request indexing"
on the home page) and the site answering when Google calls.

What each listing had on 2026-10-04, read from the stores' public pages:

| Store | Field, and where it is set | Had | Set to |
| --- | --- | --- | --- |
| Chrome | Homepage URL (Store listing -> Additional fields) | the GitHub repository | the website |
| Chrome | Support URL (same place) | the issues page | keep |
| Chrome | Privacy policy (Privacy practices) | the privacy page | keep |
| Edge | Website URL (Properties) | the website | keep |
| Edge | Privacy policy URL (Properties) | empty | the privacy page |
| Firefox | Homepage (Edit Product Page) | not set | the website |
| Firefox | Support website (same page) | the issues page | keep |
| Firefox | Support e-mail (same page) | an address, shown publicly | clear it, unless wanted |
| Firefox | Summary (same page) | the "single purpose" text below, with a missing space | the summary below |
| all three | Description | links only the repository | add the two lines under "Description" |

Chrome and Edge take the short summary from the manifest's `description`;
Firefox's is typed into the listing.

## What's new in 1.9.6 (release notes field / notes for reviewers)

1.9.5 went to every store on 2026-11-12 (in review then); in case a store
still has 1.9.3, 1.9.5's and 1.9.4's notes are kept below it.

```
1.9.6
- The Download button also shows on a video playing inside an embedded
  player (a frame from another site, as many video sites load their
  players). The page script now runs in every frame; inside a frame it shows
  only on a video at least 400x225, so advert frames stay clean.
- The page's Download Media list sends an embedded player's video with the
  player's address, as its button does; video servers that check it no
  longer refuse the download.
- A player from Vimeo, YouTube and the other sites HyperFetch fetches with
  yt-dlp is never offered one piece of its video (Vimeo's loads it in pieces
  of a few MB), only its playlist.
- A video protected by DRM, which HyperFetch cannot save, gets no button:
  a DASH playlist that declares DRM, or an HLS stream HyperFetch 2.8.9 calls
  locked (FairPlay, PlayReady, Widevine), is left out.
- A quality clicked in the first second goes with the playlist it was picked
  from, and a video inside a player is named after the player's title, not
  a hidden caption.
1.9.5
- The popup checks the saved pairing with the HyperFetch app as it opens,
  and pairs again when the app no longer knows it. It used to say "paired"
  until a download was refused.
1.9.4
- A stream's video button also sends the playlist its quality was picked
  from, so HyperFetch 2.8.8 can save a stream whose sound is a separate
  playlist with its sound.
- A download from a signed link (GitHub release files, for one) also sends
  the link it started at, so the app can finish it after the signed link
  expires.
```

For a reviewer: the package is the source. Nothing is minified or built;
`background.js`, `content.js`, `popup.js` and `welcome.js` are as written.

For a reviewer (1.9.6): `content_scripts` gained `"all_frames": true` - no new
permission. The worker sends each frame only the streams that frame
requested (`tabs.sendMessage` with `frameId`), and a page-level toast
goes to the top frame only. For a stream the page's list sends on behalf
of a frame, the worker asks that frame for its address (`tabs.sendMessage`
with its `frameId`) and uses it as the Referer - still no new permission.

## Firefox (addons.mozilla.org): Edit Product Page

**Summary** (shown under the name; 250 characters at most):

```
Sends downloads and streaming videos to the HyperFetch desktop app, which fetches them over many connections at once. Fetch everything. Download faster.
```

**Additional Details**

| Field | Value |
| --- | --- |
| Tags | `download`, `video downloader`, `torrent`, `streaming` - chosen from Mozilla's fixed list (42 tags, read from its API on 2026-10-04) |
| Contributions URL | leave empty; it is for a donations page |
| Default Locale | English (US) |
| Homepage | `https://tanumay-deb.github.io/HyperFetch/` |

**Technical Details**

*Developer Comments* - shown to everyone on the listing:

```
HyperFetch needs its free desktop app for Windows, and the app has to be running:
https://github.com/tanumay-deb/HyperFetch/releases/latest

The first time, the app asks "Pair Firefox with HyperFetch?" and shows a four-digit code. Allow it if this add-on shows the same code. That needs app 2.6.0 or later; with an older app, paste the token from the app's Settings > Browser into the add-on's popup.

Problems and requests: https://github.com/tanumay-deb/HyperFetch/issues
```

*UUID* - `hyperfetch@tanumay-deb.github.io`. Never change it: a new id is a new
add-on, and everyone who installed this one stops getting updates.

*Whiteboard* - seen only by you and Mozilla's reviewers, for every version:

```
HyperFetch is the browser half of a desktop download manager (source and releases: https://github.com/tanumay-deb/HyperFetch, MIT). The add-on does nothing on its own: it hands downloads to the desktop app at http://127.0.0.1:21456 (older app versions: port 5000) and contacts no server of ours.

To test: install the Windows app from the GitHub releases page and start it. Open the add-on's popup: it asks the app to pair and shows a four-digit code; the app asks "Pair Firefox with HyperFetch?" with the same code - click Allow. (Needs app 2.6.0 or later. Otherwise paste the token from the app's Settings > Browser > Browser Pairing Token into the popup.) Then right-click any link > "Download with HyperFetch", or play a video and use the Download button on it.

No build step: the uploaded files are the source, unminified.

Permissions: downloads - capture downloads the user starts (only with capture switched on) and cancel Firefox's copy once the app has taken it; cookies - sent with that one download so logged-in downloads work, never stored; webRequest + <all_urls> - spot video playlists and media on the page for the quality picker and the video button; contextMenus; storage - pairing token, settings, and a one-hour queue of downloads clicked while the app was closed (without cookies).

Linter warnings: downloads.onDeterminingFilename is Chrome-only and feature-detected; Firefox uses downloads.onCreated. The innerHTML/insertAdjacentHTML warnings insert only fixed strings; page-derived text is set with textContent.

data_collection_permissions declares browsingActivity, websiteContent and websiteActivity because the add-on hands URLs, cookies and user-started downloads to the user's own desktop app, never to the developer.
```

---

## Store listing copy

**Name:** HyperFetch

**Summary (132 chars max):**
Send browser downloads and streaming videos to the HyperFetch
desktop app for fast multi-connection downloading.

**Category:** Productivity

**Description:**
HyperFetch speeds up your downloads by handing them to the companion
desktop app, which downloads each file over multiple connections at once. It can
also grab HLS streaming videos (`.m3u8`) and save them as a single playable file.

Features:
- Multi-connection downloading — large files finish much faster
- One-click "Download" badge on videos, plus a media panel for streams
- Saves files using the real video/page title
- Works with login-gated downloads by forwarding your session for that one request
- Pause / resume / queue, all managed in the desktop app

Requires the free HyperFetch desktop app for Windows:
https://github.com/tanumay-deb/HyperFetch/releases/latest
Website: https://tanumay-deb.github.io/HyperFetch/
On a phone, with nothing to install: https://hyperfetch-dl.duckdns.org/

Everything runs locally on your computer — no accounts, no servers, no tracking.

---

## Single purpose (required field)

> The extension's single purpose is to detect downloadable files and videos in
> the browser and forward them to the user's locally installed HyperFetch
> desktop application for accelerated downloading.

---

## Permission justifications (paste into the dashboard)

**`contextMenus`**
> Used to add a single right-click menu item, "Download with HyperFetch", on
> links, images, audio, and video. This is the primary user-initiated way to send
> a download to the desktop app. The extension creates only this one menu entry
> and reads nothing from the page; it acts only when the user clicks it.

**`downloads`**
> Used to detect when the browser starts a download and to cancel the browser's
> copy once the desktop app accepts it, so the file isn't downloaded twice.

**`storage`**
> Stores the user's local preferences: the capture on/off toggle and the pairing
> token used to authenticate with the local desktop app. No browsing data.

**`webRequest`**
> Used to observe response Content-Type/URL of media responses so the extension
> can offer to download streaming videos (HLS `.m3u8`/DASH manifests). It is
> observational only — the extension does not block, redirect, or modify any
> request.

**`cookies`**
> Read only to attach the user's existing session cookies to a download the user
> explicitly initiates, so that login-gated or paid downloads (e.g. files behind
> a sign-in) succeed. Cookies are sent only to the user's local app for that one
> download and are never stored or transmitted elsewhere.

**Host permission `<all_urls>`**
> A download manager must work on whatever site the user is on, so the content
> script (download badge) and the media detector need to run on all sites. The
> extension does not collect or transmit page content; it only acts on downloads
> the user starts. Connections are limited to `http://127.0.0.1:21456` (the local
> app; `:5000` for older versions of it) and the download's own URL.

**Host permissions `http://127.0.0.1:21456/*` and `http://127.0.0.1:5000/*`**
> The fixed local address of the companion desktop app the extension sends
> downloads to. The app listens on 21456; 5000 is where older versions of it
> listened, kept so those still connect.

---

## Data use disclosures (Privacy practices tab)

- **Does the item collect or use data?** Yes — only as needed to function.
- **Personally identifiable / authentication info:** session cookies are read to
  authorize a user-initiated download. **Not** stored, **not** sold, **not**
  transferred to third parties; sent only to the user's own local application.
- **Web history / activity:** not collected.
- **Analytics / telemetry:** none.
- Certify: data is **not** sold, **not** used for unrelated purposes, **not**
  used for creditworthiness/lending.
- **Privacy policy URL:** https://tanumay-deb.github.io/HyperFetch/privacy.html
  (the same text as `PRIVACY.md`). Required because the extension handles
  authentication cookies.

---

## Remote code (Code-readiness tab)

Answer: **No, I am not using remote code.** All executable JS is bundled; the
extension only fetches *data* (localhost JSON + HLS `.m3u8` text it parses, never
executes). If the automated scan force-flags it, paste this on the Privacy
practices tab:

> HyperFetch does not load or execute remote code. All JavaScript ships inside the
> package: popup.html references only the bundled popup.js, and there are no
> external <script> tags. The code contains no eval(), new Function(),
> importScripts(), or dynamic import(). Its network requests fetch DATA only — JSON
> to the user's local companion app at http://127.0.0.1:21456 to hand off a
> download, and HLS (.m3u8) playlist TEXT from the current media site, which is
> parsed with string/regex operations and never executed. DOM HTML is assigned
> only from static, in-package string literals. Nothing executable is downloaded,
> evaluated, or run from any remote origin.

## Data use disclosures — checkbox answers
- **Authentication information:** YES — reads session cookies, forwards them to
  the local app for one user-initiated download.
- **Website content:** YES (conservative) — reads the page to find the media URL +
  title and transmits the download hyperlink/filename to the local app.
- Everything else (PII, health, financial, personal communications, location,
  web history, user activity): **NO.**
- Certify all three disclosures: not sold/transferred to third parties (the local
  app is the user's own software, the single-purpose use case), not used for
  unrelated purposes, not used for creditworthiness.

---

## Reviewer notes / known friction
- The `cookies` + `<all_urls>` + `webRequest` combination triggers extra review.
  All three are core to the single purpose (forward authenticated downloads from
  any site); none is used for data collection. The justifications above map each
  permission to that purpose.
- **Lower-friction alternative if review pushes back:** ship the extension
  unlisted / self-hosted (developer mode "Load unpacked"), or move `cookies` and
  host access behind `optional_permissions` requested at runtime per-site. This
  reduces the up-front warning surface at the cost of an extra click per new site.
- The desktop app is required for the extension to do anything; without it the
  extension's requests simply fail and the browser keeps the download.

---

## The desktop app: winget

`winget install HyperFetch.HyperFetch`. A package is three YAML files for each
version, sent as a pull request to
[microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs). After a
release is published:

```
python tools/winget_manifest.py 2.8.0
winget validate --manifest manifests\h\HyperFetch\HyperFetch\2.8.0
```

The first reads the installer's address, SHA-256 and release date from GitHub
and writes the files; the second is Microsoft's own check. Then the folder goes
into a fork of winget-pkgs at the same path, and a pull request from there.
Microsoft's pipeline installs it on a clean machine with Defender on before
anyone merges it.

The name `HyperFetch.HyperFetch` was free on 2026-10-06. Send the first one for
a release built after that date: from then on the installer lists the program
as "HyperFetch" (it used to be "HyperFetch version 2.7.1"), which is the name
the package is matched by.

## The desktop app: a signed installer

Not done. It needs a certificate, and the free one is by application.
SignPath Foundation turned the 2026-10-06 application down in December 2026:
not enough downloads yet. The README's "Code signing policy" says so and no
longer carries their attribution line; put it back if they accept a new one.

[SignPath Foundation](https://signpath.org/) signs open-source projects for
nothing. Its terms, read 2026-10-06:

- an OSI-approved licence (MIT is one), and no commercial dual licence;
- binaries built from the public source in a way that can be checked (the
  GitHub release workflow is that), carrying a product name and version (they
  do now: `tools/version_resource.py`, and `VersionInfo*` in `installer.iss`);
- multi-factor sign-in on GitHub and on SignPath for everyone on the project;
- every release approved by hand in SignPath before it is signed;
- only this project's own binaries: HyperFetch.exe and the installer, not the
  bundled aria2c or ffmpeg;
- a section on the project's site headed "Code signing policy", saying "Free
  code signing provided by SignPath.io, certificate by SignPath Foundation",
  who commits and who approves, and linking the privacy policy. It goes up
  when the application is made, not before: until then it would not be true.

The certificate's publisher name is "SignPath Foundation", not the project's.
Apply at https://signpath.org/apply. Once accepted, the release workflow gets
one more step (SignPath's GitHub action, with the organisation id, project and
an API token as repository secrets).

