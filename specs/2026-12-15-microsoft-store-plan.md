# Microsoft Store package - implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** an unsigned `HyperFetch-<v>.msix` for Partner Center, built in CI from the release's own files, and a Store copy that never updates itself.

**Architecture:** TS-Converter's packaging (`packaging/AppxManifest.xml` with `$VERSION$`, `packaging/msix.ps1` copying `dist\HyperFetch` into a layout and running `makeappx`), plus HyperFetch's manifest extensions. One runtime check, `utils.store_package()`, switches the updater off.

**Tech Stack:** MSIX manifest schema (foundation, uap, uap3, desktop, desktop2, rescap), PowerShell, Windows SDK `makeappx.exe` (on GitHub's Windows runners), PySide6 for the logos, pytest.

**Spec:** `specs/2026-12-15-microsoft-store-design.md` (items 1-5; 6-7 are done).

## Global Constraints

- Identity Name `Tanumaydeb.HyperFetch`, Publisher `CN=BEE0E579-5392-4092-82C6-66339F2DB8BA`, PublisherDisplayName `Tanumay_deb`, DisplayName `HyperFetch` (case matters).
- MSIX version = `utils.APP_VERSION` + `.0`.
- Capability `runFullTrust` only. No `unvirtualizedResources`.
- Firewall rule for `_internal\bin\aria2c.exe` only: inbound TCP and UDP, all ports, Profile `all`.
- "Get past provider blocks" is NOT changed in the Store copy.
- The `.msix` is a workflow artifact `store-package-<v>`, never attached to the GitHub release.
- No "Co-Authored-By" line in commits.

## Review Focus

1. A Store user whose settings came from a GitHub install has `auto_update_check: true`: no check may run (Task 1 test).
2. Several `.torrent` files opened at once: the packaged app gets them all on one command line and must add every one (Task 2 test).
3. A magnet link full of `&` and spaces arrives through the protocol handler: the manifest quotes `%1` so it is one argument (Task 3 test).
4. The firewall rule must name where PyInstaller really puts aria2c (`_internal\bin`): a spec that moved the contents folder would leave aria2c without a rule (Task 3 test).
5. `makeappx.exe` missing on a CI runner must fail the job, not skip the package quietly (Task 4 test).

---

### Task 1: The Store copy does not update itself

**Files:** Modify `utils.py` (new function near `app_data_dir`), `gui2/app_update.py:48` (`_update_due`), `gui2/dialogs/settings_pages.py:201-205` (auto-update row) and `:768-777` (About). Test: `tests/test_store_copy.py`.

**Interfaces:** Produces `utils.store_package() -> bool`: True when `kernel32.GetCurrentPackageFullName(byref(c_uint32(0)), None)` returns anything but 15700 (`APPMODEL_ERROR_NO_PACKAGE`); False off Windows or on any ctypes error; the answer kept in module global `utils._STORE` (None = not asked yet), which tests set.

- [ ] Step 1: tests (monkeypatch `utils._STORE`):
  - `test_store_package_is_false_from_source`: `_STORE = None` -> `store_package() is False` (the suite does not run packaged).
  - `test_store_copy_never_looks_for_an_update`: `_STORE = True`, extras `{"auto_update_check": True}`, `_update_started` an hour back -> `UpdateMixin._update_due(fake, now) is False`; with `_STORE = False` the same fake -> True.
  - `test_store_copy_settings_have_no_update_controls`: `_STORE = True`, `SettingsDialogV2(None, extras={"settings_show_all": True}, ...)` (as `tests/test_about_page.py:85`) -> no row labelled "Check for updates automatically", no button "Check for Updates", a label containing "Microsoft Store"; with `_STORE = False` both controls are there.
- [ ] Step 2: run, expect the three new store tests to fail (no `store_package`).
- [ ] Step 3: implement. `_update_due` returns False first when `utils.store_package()`. In Settings the row and the About buttons are not built in the Store copy; About shows "Updates come from the Microsoft Store." where the button was. Code that reads `self.auto_update` / `self.upd_lbl` must cope with them missing (`settings.py` collects `auto_update_check`: keep the extras value as it was).
- [ ] Step 4: `pytest tests/test_store_copy.py tests/test_about_page.py tests/test_update_flow.py -o addopts= -q` passes.
- [ ] Step 5: commit "feat: the Microsoft Store copy does not update itself".

### Task 2: Every file Windows opens us with is added

**Files:** Modify `main.py:13-21` and `:154-191`, `gui2/app.py:2023` (`run_v2`) and its `_open_at_start` call. Test: `tests/test_open_many.py` (add).

**Interfaces:** `main._open_targets(argv) -> list[str]` replaces `_open_target` (same filter: not starting with "-", a `magnet:` or a `.torrent`). `run_v2(open_targets=())`. The handoff and the hand-over-soon paths go through each target.

- [ ] Step 1: tests: `_open_targets(["x", "-v", "a.torrent", "magnet:?xt=urn:btih:1", "b.TORRENT", "c.txt"]) == ["a.torrent", "magnet:?xt=urn:btih:1", "b.TORRENT"]`; `run_v2`'s start-up hands every target to `_open_at_start` (fake window, as the file's other tests do).
- [ ] Step 2: run, expect failure (`_open_targets` missing).
- [ ] Step 3: implement; a running instance gets each target by `_handoff` / `_hand_over_soon` in turn.
- [ ] Step 4: `pytest tests/test_open_many.py -o addopts= -q` passes.
- [ ] Step 5: commit "fix: every .torrent or magnet the app is opened with is added".

### Task 3: Manifest, logos and the packing script

**Files:** Create `packaging/AppxManifest.xml`, `packaging/msix_assets.py`, `packaging/msix.ps1`. Test: `tests/test_store_package.py`.

**Interfaces:** `packaging/msix_assets.py` `write(folder) -> list[str]` draws `assets/brand/logo.svg` (as `tests/test_brand_logo.py` `_drawn`) into `StoreLogo.png` 50, `Square44x44Logo.png` 44, `Square150x150Logo.png` 150 and `Square44x44Logo.targetsize-{16,24,32,48,256}_altform-unplated.png`; `python packaging/msix_assets.py <folder>` runs it. `packaging/msix.ps1 [-Version x.y.z]`: TS-Converter's script with HyperFetch names, version from `utils.py` `APP_VERSION` when none given, logos from `msix_assets.py`, `makeappx pack /o /d dist\msix /p dist\HyperFetch-<v>.msix`; no makeappx: a warning, or a thrown error when `$env:CI` is set.

- [ ] Step 1: tests (manifest read with `xml.etree`):
  - identity, publisher display name, display name and `Version="$VERSION$"` as in Global Constraints;
  - one Application, `Executable="HyperFetch.exe"`, `EntryPoint="Windows.FullTrustApplication"`;
  - `.torrent` file type association with `MultiSelectModel="Player"` and `Parameters="&quot;%1&quot;"` (parsed: `"%1"`); a `magnet` protocol with `Parameters` `"%1"`;
  - a startup task, `Enabled="false"`;
  - firewall rules on `_internal\bin\aria2c.exe`: `in` + `TCP` and `in` + `UDP`, Profile `all`, no port bounds; and `HyperFetch.spec` sets no `contents_directory` (PyInstaller's default is `_internal`) while it bundles `bin/aria2c.exe` into `bin`;
  - capabilities: exactly `runFullTrust`;
  - `msix_assets.write(tmp)` writes the eight files at their sizes, each matching `_drawn` within `test_brand_logo`'s bounds;
  - `msix.ps1` throws when `$env:CI` is set and makeappx is missing (text check: `$env:CI` and `throw` in the no-makeappx branch).
- [ ] Step 2: run, expect failure (files missing).
- [ ] Step 3: write the three files. Manifest namespaces: foundation, `uap`, `uap3`, `desktop` (startup task), `desktop2` (firewall), `rescap`; `TargetDeviceFamily Windows.Desktop MinVersion 10.0.17763.0 MaxVersionTested 10.0.26100.0`; VisualElements as TS-Converter's with HyperFetch's description line.
- [ ] Step 4: `pytest tests/test_store_package.py -o addopts= -q` passes.
- [ ] Step 5: commit "build: the Microsoft Store (MSIX) package".

### Task 4: CI builds it

**Files:** Modify `.github/workflows/ci.yml` (package job, after the smoke test) and `.github/workflows/release.yml` (after "Package a portable zip"). Test: `tests/test_store_package.py` (add).

- [ ] Step 1: tests: `ci.yml` runs `.\packaging\msix.ps1` in the package job; `release.yml` runs `.\packaging\msix.ps1 -Version ${{ steps.ver.outputs.version }}` and uploads `dist/HyperFetch-*.msix` with `actions/upload-artifact` named `store-package-${{ steps.ver.outputs.version }}`; the release's `files:` list has no `.msix`.
- [ ] Step 2: run, expect failure.
- [ ] Step 3: add the steps.
- [ ] Step 4: tests pass; the YAML parses (`yaml.safe_load`).
- [ ] Step 5: commit "ci: build the Microsoft Store package"; full suite twice; push; the CI run's package job packs the `.msix` (makeappx checks the manifest against the schema - the first real check of Task 3).

## After the plan

Design item 8 (register the unpacked package on this PC) waits for release 2.8.14 and the user's word. CLAUDE.md's after-release reminder gains the Store upload.
