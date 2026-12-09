<p align="center">
  <img src="docs/logo.png" width="104" alt="">
</p>

<h1 align="center">HyperFetch</h1>

<p align="center"><b>Fetch everything. Download faster.</b></p>

<p align="center">
  A fast, multi-connection download manager for Windows. It splits each file across
  many connections, grabs streaming video and torrents, and pairs with a browser
  extension that sends your downloads straight to the app.
</p>

<p align="center">
  <a href="https://github.com/tanumay-deb/HyperFetch/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/tanumay-deb/HyperFetch?label=release&color=7c5cff"></a>
  <a href="#install"><img alt="winget" src="https://img.shields.io/winget/v/HyperFetch.HyperFetch?label=winget&color=7c5cff"></a>
  <a href="https://github.com/tanumay-deb/HyperFetch/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/tanumay-deb/HyperFetch/total?color=7c5cff"></a>
  <a href="https://github.com/tanumay-deb/HyperFetch/actions/workflows/ci.yml"><img alt="Tests" src="https://github.com/tanumay-deb/HyperFetch/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/github/license/tanumay-deb/HyperFetch?color=7c5cff"></a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="https://tanumay-deb.github.io/HyperFetch/"><b>Website</b></a> ·
  <a href="#browser-extension"><b>Browser extension</b></a> ·
  <a href="https://hyperfetch-dl.duckdns.org/"><b>Use it on the web</b></a>
</p>

**Install on Windows 10/11** — one line, nothing else needed first:

```powershell
winget install HyperFetch.HyperFetch
```

**Nothing to install:** [HyperFetch on the web](https://hyperfetch-dl.duckdns.org/) takes a link, a magnet or a torrent from any browser, a phone's included.

<p align="center">
  <img src="docs/screenshot.png" width="900"
       alt="HyperFetch's window: two downloads running at 210 and 70 Mb/s with their progress and time left, one waiting, one paused and two finished, grouped by state, with categories in the sidebar.">
</p>

## Features

- **Download large files much faster** — splits each file across up to 16 connections at once (auto-detects support; falls back to a single stream otherwise).
- **Never lose progress** — pause and resume anytime, even across restarts; resume picks up from the bytes already on disk. Keep unfinished downloads in a folder of your choice; each moves to its own folder when it finishes. Organize downloads into named queues with their own limits; they start in the order of their number.
- **Save streaming video** — capture HLS (`.m3u8`) streams as one playable file (optionally rewritten as an ordinary MP4, so players can skip around in it), and download from YouTube, Vimeo, Twitch and more with a quality picker.
- **Torrents & magnets** — built in, no separate app needed. Pick which files to fetch, a whole folder or a selection at a time, and see how far each has got and how much of the torrent each peer has. A torrent that stalls is tried again by itself, the same torrent is never added twice (as a magnet, a `.torrent` file or a link), and the list sorts by seeds or peers.
- **Grab downloads from your browser** — right-click a link, click the badge on a video, or auto-capture downloads by file type. The extension for Chrome, Edge and Firefox hands them to the app.
- **Updates itself** — checks GitHub once a day, downloads the new version, checks it against the SHA-256 GitHub lists, and asks before installing.
- **Track everything** — every completed download is logged with lifetime totals and stats, and the status bar shows what this session has downloaded and uploaded.
- **Privacy & control** — speed limits, a global proxy, encrypted DNS lookups (DNS-over-HTTPS), a local relay that gets past a provider's site block, UPnP, optional SHA-256 checks, and keeping the PC awake while downloading.
- **Send feedback** — the "Send feedback" link in the status bar (or Settings → About) opens a short, anonymous Google Form in your browser, with the app version and Windows version filled in. Nothing is sent unless you submit the form, and no sign-in is needed.

## Install

You need nothing else first: no Python, no extra tools. Pick one:

**1. winget (easiest)** — Windows 10 and 11 already have it. Open PowerShell or
Command Prompt and run:

```powershell
winget install HyperFetch.HyperFetch
```

Later, `winget upgrade HyperFetch.HyperFetch` updates it (the app also updates
itself: **Update to …** in the sidebar).

**2. The installer** — download **`HyperFetch-<version>-setup.exe`** from the
[latest release](https://github.com/tanumay-deb/HyperFetch/releases/latest) and
run it. It is not signed yet, so Windows SmartScreen may say *"Windows protected
your PC"* the first time → **More info → Run anyway**.

**3. Portable (no install)** — download **`HyperFetch-<version>-portable.zip`**
from the same page, extract it, and run `HyperFetch.exe` inside the folder.

All three bring everything HyperFetch uses (its own Python runtime, `aria2c` for
torrents and `ffmpeg` for video), so they work on a clean PC.

### For developers (needs Python 3.11+ installed first)

`pip` and `pipx` are Python's tools: they exist only once Python is installed, and
they do not bring `aria2c` or `ffmpeg` (torrents and some video downloads need
those on your `PATH`). If `pip` or `pipx` is *"not recognized"*, use winget above
instead — or install Python 3.11+ from [python.org](https://www.python.org/downloads/)
first, ticking **Add python.exe to PATH**.

```powershell
pipx install git+https://github.com/tanumay-deb/HyperFetch.git
hyperfetch
```

(Python without `pipx`: `pip install git+https://github.com/tanumay-deb/HyperFetch.git`, then run `hyperfetch`.)

The window opens and a local server starts at `http://127.0.0.1:21456`.

### From source

```powershell
pip install -r requirements.txt
python main.py          # or double-click HyperFetch.bat
python api_server.py    # headless: queue downloads with no window
```

## Browser extension

1. **Install it** for your browser:
   [Chrome Web Store](https://chromewebstore.google.com/detail/hyperfetch/finojjembpabfbincabngboedegokdlm) (also Brave),
   [Firefox Add-ons](https://addons.mozilla.org/addon/hyperfetch/) or
   [Edge Add-ons](https://microsoftedge.microsoft.com/addons/detail/ebgbghogfnompbkhihmaohhdehkdkcjj).
2. Start the app. Chrome and Edge pair with it on their own; Firefox asks once in the app, showing a code to match. If neither happens, open **Settings → Browser Integration**, copy the pairing token, and paste it into the extension popup.
3. Keep the app running. Right-click a link → **Download with HyperFetch**, or turn on capture to route browser downloads automatically (pick which file types in Settings).

<details><summary>Run the unpacked extension from source (development)</summary>

1. Open `chrome://extensions` (or `edge://extensions`) and enable **Developer mode**.
2. **Load unpacked** → select the `chrome_ext/` folder.

</details>

## Users site

There is a separate build, **HyperFetch Server**, that serves a multi-user
site: accounts, per-user storage quotas, retention, an invite code and an
audit trail. It is not part of this repository and not part of the desktop
app — a download manager is not a hosting service, and keeping them apart is
how you avoid publishing a machine you did not mean to.

The desktop app has a **web client** instead: one page, your own network,
one password, off by default — see [Web client](#web-client).

## Web client

Use the app from another browser or your phone (**Settings → Web Client**):

1. Turn on **Enable web client** and set a username and password.
2. On this PC, open `http://127.0.0.1:21456/ui/`. For your phone, also turn on
   **Allow access from my network** (it then needs a password of at least 8
   characters) and open the same page at this PC's address.

It shares nothing with the browser extension: the extension pairs with a token,
the web client signs in with its own password.

## How it works

| Part | Role |
|------|------|
| `downloader.py` | segmented HTTP downloader (ranges, retry/backoff, merge) |
| `torrent.py` / `hls.py` / `yt_dl.py` | torrent, HLS, and media-page engines |
| `queue_manager.py` | priority queue, concurrency, scheduler |
| `history.py` | completed-download log + stats |
| `api_server.py` | local Flask server the extension talks to |
| `gui2/` | the desktop GUI |
| `web/` | the web client's page |
| `chrome_ext/` · `edge_ext/` · `firefox_ext/` | the browser extension (kept in sync) |

The GUI and the server share **one** queue, so browser-sent and manually-added
downloads land in the same list. Everything runs on your machine — no accounts,
no tracking. Settings and state live in `%APPDATA%\HyperFetch\`.

## Tests

```powershell
pip install -r requirements-dev.txt
pytest                                  # Python suite (offline; the real-engine tests need aria2c and ffmpeg)
cd chrome_ext/test && npm install && npm test   # extension tests
```

## Build (Windows)

```powershell
.\build.ps1             # -> dist\HyperFetch\ (portable app)
.\build.ps1 -Installer  # also builds the setup.exe (needs Inno Setup 6)
```

## License

MIT — see [LICENSE](LICENSE). Privacy policy: [PRIVACY.md](PRIVACY.md). Please
download only content you have the right to.

The builds carry two GPL programs, `aria2c` (torrents) and `ffmpeg` (video). Their
source is attached to every release as `HyperFetch-<version>-gpl-source.zip`; for
2.0.1 to 2.8.7 it is in the [GPL sources release](https://github.com/tanumay-deb/HyperFetch/releases/tag/gpl-sources).

## Code signing policy

HyperFetch's releases are not signed yet, so Windows SmartScreen may say
"unknown publisher" the first time the installer runs.

SignPath Foundation, which signs open-source projects for free, turned down the
application made on 6 October 2026: the project does not have enough downloads
yet. It can apply again later. The first signed release will say so in its
notes.

- **What will be signed:** `HyperFetch.exe` and the installer, built by GitHub
  Actions from the tagged source in this repository
  ([`.github/workflows/release.yml`](.github/workflows/release.yml)). The
  bundled `aria2c` and `ffmpeg` are other projects' binaries and are not.
- **Committers and reviewers:** [Tanumay Goswami](https://github.com/tanumay-deb)
- **Approvers:** [Tanumay Goswami](https://github.com/tanumay-deb)
- **Privacy policy:** https://tanumay-deb.github.io/HyperFetch/privacy.html

