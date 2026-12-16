# Microsoft Store listing (desktop app)

Ready to paste into Partner Center: HyperFetch, Store ID 9N29FKJ3SP6S. The
limits in brackets are Partner Center's. Rules for this text
(specs/2026-12-15-microsoft-store-design.md, item 6; `tests/test_store_listing.py`):
no site or service is named anywhere in it, no other product's name in the
title or search terms, the Deno dependency comes first in the description
(policy 10.2.4), and "Get past provider blocks" is not described.

## Product name

HyperFetch (reserved). The package's DisplayName must stay the same.

## Category

Utilities & tools

## Short description [best under 270 characters]

A fast download manager for Windows: splits each file across many connections, resumes after a restart, and handles torrents, magnet links and streaming video in one list. No ads, no account, no upload.

## Description

Some video sites need Deno, a free program you install yourself; HyperFetch tells you when a download needs it.

HyperFetch downloads big files faster by splitting each one across many connections at once, and it never loses progress: pause any download and it picks up from the bytes already on your disk, even after a restart.

Torrents and magnet links are built in, with no second app: choose which files to fetch, see how far each one has got, and let a stalled torrent try again by itself. Streaming video saves as one playable file, with a choice of quality.

With the free HyperFetch extension for Chrome, Edge or Firefox, right-click a link or click the button on a video to send it to HyperFetch, or let it take over the browser's downloads by file type.

Organise downloads into queues with their own limits, set a speed limit or a schedule, and have the PC sleep or shut down when everything is done. Every finished download is kept in a history with totals.

Everything runs on your PC. HyperFetch sends no telemetry, shows no ads and needs no account.

Open source (MIT): https://github.com/tanumay-deb/HyperFetch

## What's new in this version [1500 characters]

First release in the Microsoft Store. The Store keeps HyperFetch up to date.

## Product features [up to 20, 200 characters each; Partner Center adds the bullets]

Splits each file across up to 16 connections at once, and falls back to one when a server allows only that
Pause and resume any time, even after a restart, from the bytes already on disk
Torrents and magnet links built in: pick files, see each file's progress, seeds and peers
A stalled torrent tries again by itself, and the same torrent is never added twice
Saves streaming video as one playable file, with a choice of quality
Browser extension for Chrome, Edge and Firefox: right-click a link, or click the button on a video
Optional capture of the browser's own downloads, by file type
Named queues, each with its own number of downloads at once
Speed limits, and a schedule for when downloads run
Files each download in a folder by its type: videos, music, documents and more
Keep unfinished downloads in a folder of your choice
Sleep or shut down the PC when the list is done
Can check each download against the SHA-256 checksum its site publishes
Proxy support and encrypted DNS lookups (DNS over HTTPS)
A history of every finished download, with totals
A web page to add and watch downloads from your phone on the same network, behind a password
Light and dark theme, and every control works from the keyboard
No ads, no account, no telemetry
Open source (MIT)

## Search terms [7 at most, 40 characters each; no other product's name, no price words]

download manager
download accelerator
torrent client
magnet links
video downloader
resume downloads
stream downloader

## Screenshots [PNG, 1366 x 768 or larger] and captions [200 characters each]

Made by `python store/make_screenshots.py` (the real window, a made-up list).

1. `screenshots/1-downloads.png`: Download many files at once, each split across several connections, with live speeds and time left.
2. `screenshots/2-details.png`: See any download in detail: speed over time, connections and where it is saved.
3. `screenshots/3-light.png`: Light or dark, to match Windows.

## Store logo

`logo-300x300.png` (1:1 app tile icon), drawn from `assets/brand/logo.svg`.

## Privacy policy URL

https://tanumay-deb.github.io/HyperFetch/privacy-store.html

## Website

https://tanumay-deb.github.io/HyperFetch/

## Support contact

https://github.com/tanumay-deb/HyperFetch/issues

## Copyright and trademark info [200 characters]

© 2026 Tanumay Goswami. HyperFetch is open source under the MIT License.

## Additional system requirements

Windows 10 version 1809 or later, 64-bit.

## Notes for certification

HyperFetch is a download manager: a desktop (Win32) app packaged as MSIX, hence
runFullTrust. It needs no account and no sign-in.

To try it:
1. Start HyperFetch, press "New Download", paste
   https://github.com/tanumay-deb/HyperFetch/releases/download/v2.8.13/HyperFetch-2.8.13-portable.zip
   and press Download. It fetches the file over several connections; pause and
   resume it from its card.
2. For a torrent, download any .torrent file from
   https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/ and open it with
   HyperFetch (double-click it, drop it on the window, or press "Open
   Torrent" on the first screen).

What it runs and where it listens:
- It bundles two helper programs and starts them itself: aria2c (torrents)
  and FFmpeg (joining a video's picture and sound). Both are GPL; the source
  of the exact builds is attached to the GitHub release of the same version:
  https://github.com/tanumay-deb/HyperFetch/releases
- It listens on 127.0.0.1:21456 for its optional browser extension (Chrome,
  Edge, Firefox), which needs a pairing token. Other computers can reach it
  only if the user turns on the web page in Settings and sets a password.
- The package declares a firewall rule for aria2c so other torrent users can
  connect to it.
- Some video sites need Deno, which the user installs; without it those
  downloads say so.

## runFullTrust justification

HyperFetch is a classic desktop (Win32) application built with Python and Qt.
It writes downloads to the folders the user picks, runs its bundled aria2c and
FFmpeg helper programs, and serves its browser extension on 127.0.0.1. It needs
the full-trust desktop model to do so; it does not elevate and installs no
drivers or services.
