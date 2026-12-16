# HyperFetch in the Microsoft Store (MSIX) - design

Asked 2026-12-15: "go for A", "use the same for TS-Converter app".
Then "keep the product same dont mention YT in listing" (with the Product
identity values, item 1). Changed 2026-12-16 at the user's word, checked
against Store Policies v7.20:
no service names or logos in the title / screenshots / search terms, Deno
disclosed at the start of the description, and a Store privacy page without
the update check and the uninstall survey. "Get past provider blocks" was
to be off in the Store copy; the user then chose "keep it like the GitHub
copy" (2026-12-16): it stays, as on GitHub, and is not advertised.

## Why

Releases are unsigned. SmartScreen warns "unknown publisher", Defender once
quarantined a release on a machine-learning guess (2.7.1), and SignPath
Foundation declined the project for too few downloads. A Store package is
signed by Microsoft for free, installs with no warning, and is found by
people searching the Store. TS-Converter (same Partner Center account, Store
ID 9P46DT0NLVWV) went this way and is live.

## Goals

- A `HyperFetch-<version>.msix` built from the same PyInstaller folder as the
  installer, accepted by Store certification.
- Everything the installer sets up works in the Store copy: `.torrent` files
  and `magnet:` links open in HyperFetch (many files at once too), "Start with
  Windows" is offered, and aria2c can take incoming peers with no firewall
  pop-up.
- The Store copy never updates itself; the Store does.
- A listing ready to paste into Partner Center.

## Non-goals

- Dropping the GitHub installer, the portable zip or winget: they stay as
  they are.
- An in-app "Start with Windows" switch (the installer has none either).
- Automating the Partner Center submission.

## Anti-goals

- A Store copy that downloads and runs an installer from GitHub: against the
  Store's update model, and unsigned.
- Opting out of AppData virtualization (`unvirtualizedResources`, a
  restricted capability reviewers question). Clean uninstall is a Store rule
  (10.2.7) and virtualization gives it.
- Attaching the unsigned `.msix` to the public GitHub release: nobody can
  install it, so it would only confuse.

## Constraints (Microsoft Learn, read 2026-12-15)

- MSIX submissions are re-signed by the Store; no certificate needed. An
  EXE/MSI submission needs the installer and every PE file signed by a CA in
  the Trusted Root Program (store policy 10.2.9), which we do not have.
- A packaged full-trust app: writes inside the package are refused; new files
  under `AppData` go to a private per-package folder, and a file that has no
  private copy is opened from the real `AppData` ("no virtualization for that
  file occurs"). Uninstalling removes the private folder.
- MSIX versions have four parts; the Store wants the last one `0`.
- `windows.firewallRules` (desktop2) needs `runFullTrust`; `Executable` is a
  path inside the package.
- `uap3:FileTypeAssociation` / `uap3:Verb` take `MultiSelectModel`
  (`Player` = one start with all the files as arguments).
- Store Policies v7.20 (effective 2026-10-22): 11.8, no functionality that
  "encourages, facilitates or glamorizes illegal activity"; 10.1.1, metadata
  must not mislead about the product's "relationship to other products";
  10.1.3, search terms must not use other products' titles; 11.2, content and
  metadata must be used as permitted by the rights holder; 10.2.4, a
  dependency on non-integrated software is disclosed "at the beginning of the
  description".

## Approaches

- **A. MSIX package (picked).** Free signing, no SmartScreen warning,
  Store-managed updates, clean uninstall. Costs: the updater must be switched
  off in the Store copy, the installer's registry work moves into the
  manifest, and the Store copy's settings live in a private folder.
- **B. Submit the Inno Setup installer.** No app changes, but needs a paid
  certificate (none: SignPath declined) and the Store would not update it.
- **C. Wait for a certificate, then B.** Nothing ships meanwhile.

## Design (TS-Converter's way, with HyperFetch's extras)

1. **`packaging/AppxManifest.xml`** - TS-Converter's manifest plus:
   - From Partner Center's Product identity page (2026-12-16, case
     matters): Identity Name `Tanumaydeb.HyperFetch`, Publisher
     `CN=BEE0E579-5392-4092-82C6-66339F2DB8BA`, PublisherDisplayName
     `Tanumay_deb`; DisplayName `HyperFetch` (the reserved name); version
     `$VERSION$`. Package family name `Tanumaydeb.HyperFetch_59v06et4kdrhc`,
     Store ID `9N29FKJ3SP6S`.
   - `Application Id="HyperFetch" Executable="HyperFetch.exe"`,
     `Windows.FullTrustApplication`.
   - `.torrent`: `uap3:FileTypeAssociation` with an Open verb,
     `MultiSelectModel="Player"`, `Parameters="&quot;%1&quot;"` (what
     `installer.iss` registers today).
   - `magnet:`: `uap:Protocol Name="magnet"` with `Parameters="&quot;%1&quot;"`.
   - `desktop:StartupTask` `Enabled="false"`: listed in Windows' Startup apps,
     off until the user turns it on (the installer's task is unchecked too).
   - `desktop2:FirewallRules Executable="_internal\bin\aria2c.exe"`: inbound
     TCP and UDP, all ports, Profile `all` (the peer port is a setting, and
     Windows 11 calls most home Wi-Fi "Public"). HyperFetch.exe gets no rule:
     it listens on 127.0.0.1 unless the user turns on network access, and then
     Windows asks, as now.
   - `runFullTrust` only.
2. **`packaging/msix.ps1`** - TS-Converter's script: copies `dist\HyperFetch`
   to `dist\msix`, writes `Assets\` (StoreLogo 50, Square44x44 + unplated
   16/24/32/48/256, Square150x150), puts `<APP_VERSION>.0` in the manifest and
   packs with the Windows SDK's `makeappx.exe` when it is there. The logos are
   rendered from `assets/brand/logo.svg` with Qt's SVG renderer, the way
   `tests/test_brand_logo.py` makes every other copy (HyperFetch has no PIL).
3. **CI** - `ci.yml`'s Windows build job runs `msix.ps1` after PyInstaller, so
   a broken manifest fails `makeappx` on every push. `release.yml` builds it
   from the tag and keeps `HyperFetch-<v>.msix` as a workflow artifact
   `store-package-<v>`, which is what gets uploaded to Partner Center.
4. **App** - `utils.store_package()`: `GetCurrentPackageFullName` returns
   anything but 15700 (`APPMODEL_ERROR_NO_PACKAGE`); False off Windows;
   asked once. When True:
   - No automatic or manual update check, no "Update to X" button, the
     Settings switch for update checks hidden, About says updates come from
     the Microsoft Store.
   Nothing else in the app changes: "Get past provider blocks" stays on by
   default, as on GitHub (the user's choice; see Risks). Tests: each of
   these with `store_package()` True and False.
5. **Data** - nothing to write. A user moving from the GitHub install keeps
   their list, settings and pairing token: with no private copy yet, Windows
   opens the real files; later writes go to the private copy. The two copies
   cannot run at once: the single-instance mutex is a kernel object, which a
   full-trust package does not isolate (to be checked in step 8).
6. **Listing** - `store/listing.md` in TS-Converter's format (its own file,
   not a section of `STORE_LISTING.md`, so the extension listings' YouTube
   lines are never near it): name, category (Utilities & tools), short
   description, description, features, search terms, three 1920x1080
   screenshots made by `store/make_screenshots.py` (the real window off
   screen, a made-up list, own app-data and temp folders, no server;
   `docs/screenshot.png` is 1280x780, too small), a 300x300 logo
   (`store/logo-300x300.png`, in `tests/test_brand_logo.py`), the privacy policy URL, and notes
   for certification (why runFullTrust, the 127.0.0.1 server the browser
   extension uses, bundled aria2c and FFmpeg with their GPL source at the
   GitHub release of the same version, how to try it). Written new, not
   copied from the extension sections above it, which name YouTube.
   - YouTube is not named anywhere in the listing or the notes for
     certification (the user, 2026-12-16), and no other service's name or
     logo is in the title, the screenshots (demo downloads with plain file
     names, no site icons) or the search terms (10.1.1, 10.1.3, 11.2).
   - The description starts with the dependency (10.2.4), naming no site,
     in words like: "Some video sites need Deno, a free program you install
     yourself; HyperFetch tells you when one does."
   - "Get past provider blocks" is not described in the listing (it stays in
     the app).
7. **Privacy policy** - the Store copy gets its own page,
   `docs/privacy-store.html`, used as the listing's privacy URL. It is
   `docs/privacy.html` with these differences (`tests/test_store_privacy.py`
   holds them and rebuilds the page):
   - the GitHub update-check paragraph becomes one line: the Microsoft Store
     copy does not ask GitHub for updates; the Store updates it;
   - the "Send feedback" paragraph keeps the in-app link and drops "after a
     normal uninstall, the uninstaller open..." (`privacy.html:252-254`): the
     Store copy has no uninstall survey;
   - where its data is kept: Windows keeps the Store copy's in a folder of
     its own and removes it on uninstall;
   - the subtitle names the Microsoft Store copy and its own date.
   (The Cloudflare sentence about "Get past provider blocks" stays: the Store
   copy does that too.)
   A test keeps the two pages the same apart from those places, so a
   later change to one cannot miss the other.
8. **First package** - from release 2.8.14 (the Store package of version N is
   the files of GitHub release N, whose gpl-source zip covers it). Before
   uploading, the unpacked package is registered on this PC (Developer Mode is
   on): starts; extension pairs; a `.torrent` file, several at once and a
   magnet link open in it; a torrent downloads with no firewall pop-up; no
   update button; the GitHub copy's list is there; a second start hands over
   to the first. It reads the real download list, so it runs only with the
   user's word and their own copy closed.

## Each later release

1. As now: `utils.APP_VERSION`, `notes/<v>.md`, the site's version line, tag,
   draft release with `--notes-file`; the workflow builds, scans, publishes.
2. The same run keeps `store-package-<v>` (`HyperFetch-<v>.msix`, unsigned).
   `gh run download` puts it in a folder the user can open.
3. The user, in Partner Center: HyperFetch -> Update -> Packages: upload the
   `.msix`; Store listing: paste `notes/<v>.md` into "What's new in this
   version"; Submit. Certification takes up to about three working days.
4. Once it is live the Store updates Store users by itself; the What's new
   window shows the notes as for GitHub users. A Store version number must be
   higher than the last one sent, so a withdrawn release (like 2.8.2) still
   uses up its number.
5. As now, at the user's word: the winget pull request (it stays on the
   GitHub installer) and HyperFetch-Server's pin, rebuild and deploy.
   CLAUDE.md's after-release reminder gains the Store upload.

Not designed: sending the package from the workflow (Microsoft's Store
Developer CLI can, with Partner Center API credentials as repository
secrets). Worth it only if step 3 by hand becomes a chore.

## Lost in the Store copy

Desktop shortcut (Start menu only; MSIX makes none), the survey after
uninstalling (a package runs nothing at uninstall), and "Start with
Windows" moves from the installer's checkbox to Windows' Startup apps.

## Risks

- Store review may object to downloading from YouTube (policy 11: content
  "used as permitted by the rights holder"), or to yt-dlp-ejs running
  YouTube's player script in the user's own Deno (10.2.2, dynamic code). We
  learn it at certification. TS-Converter does neither.
- "Get past provider blocks" gets around providers' site blocks, which are
  often court or government orders; a reviewer may fail it under 11.8. Kept
  at the user's word (2026-12-16). If certification fails on it, the fix is
  the one first designed: in the Store copy `doh.set_auto` always False
  (a carried-over `dns_auto: true` ignored) and its Settings row hidden.
- Steps 5 and 8 are read from documentation, not seen on this app yet.

## Left to the builder

Test names, exact manifest XML within the above, listing wording.
