# HyperFetch in the Microsoft Store (MSIX) - design

Asked 2026-12-15: "go for A", "use the same for TS-Converter app".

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
   - Identity Name from Partner Center once "HyperFetch" is reserved
     (TS-Converter's is `Tanumaydeb.TS-Converter`, so likely
     `Tanumaydeb.HyperFetch` - to be read, not guessed);
     Publisher `CN=BEE0E579-5392-4092-82C6-66339F2DB8BA`, PublisherDisplayName
     `tanumay_deb`, DisplayName `HyperFetch`; version `$VERSION$`.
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
   asked once. When True: no automatic or manual update check, no "Update to
   X" button, the Settings switch for update checks hidden, About says updates
   come from the Microsoft Store. Nothing else in the app changes.
5. **Data** - nothing to write. A user moving from the GitHub install keeps
   their list, settings and pairing token: with no private copy yet, Windows
   opens the real files; later writes go to the private copy. The two copies
   cannot run at once: the single-instance mutex is a kernel object, which a
   full-trust package does not isolate (to be checked in step 8).
6. **Listing** - a "Microsoft Store (desktop app)" section in
   `STORE_LISTING.md` in TS-Converter's format: name, category (Utilities &
   tools), short description, description, features, search terms, three
   1366x768 screenshots rendered off screen like `docs/screenshot.png`
   (1280x780, too small), a 300x300 logo, the privacy policy URL, and notes
   for certification (why runFullTrust, the 127.0.0.1 server the browser
   extension uses, bundled aria2c and FFmpeg with their GPL source at the
   GitHub release of the same version, how to try it).
7. **Privacy policy** - one line: the Store copy does not ask GitHub for
   updates.
8. **First package** - from release 2.8.14 (the Store package of version N is
   the files of GitHub release N, whose gpl-source zip covers it). Before
   uploading, the unpacked package is registered on this PC (Developer Mode is
   on): starts; extension pairs; a `.torrent` file, several at once and a
   magnet link open in it; a torrent downloads with no firewall pop-up; no
   update button; the GitHub copy's list is there; a second start hands over
   to the first. It reads the real download list, so it runs only with the
   user's word and their own copy closed.

## Lost in the Store copy

Desktop shortcut (Start menu only; MSIX makes none), the survey after
uninstalling (a package runs nothing at uninstall), and "Start with Windows"
moves from the installer's checkbox to Windows' Startup apps.

## Risks

- Store review may object to downloading from YouTube (policy 11: content
  "used as permitted by the rights holder"), or to yt-dlp-ejs running
  YouTube's player script in the user's own Deno (10.2.2, dynamic code). We
  learn it at certification. TS-Converter does neither.
- Steps 5 and 8 are read from documentation, not seen on this app yet.

## Left to the builder

Test names, exact manifest XML within the above, listing wording.
