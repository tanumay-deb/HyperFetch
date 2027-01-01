# Several links in New Download Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** New Download's link box takes up to 10 links, whose settings apply to each.

**Architecture:** One shared link finder in `utils` (moved out of the window's text drop). The dialog's link box becomes a growing plain-text box that reads as several links when it holds two or more; `values()` hands them over as `links`. The window adds each link the way a link added with the dialog off goes (`ask=False`), with the dialog's answers, sharing the loop and toast `_add_many` already has.

**Tech Stack:** Python 3.11+, PySide6, pytest.

**Spec:** `specs/2027-01-01-several-links-design.md`

## Global Constraints

- At most **10** links: `MAX_LINKS = 10` in `gui2/dialogs/new_download.py`.
- Words, exactly: `"3 links"`; `"Only 10 links at a time - 13 pasted"`; name box placeholder `"Named from each link"`; hint `"Each is saved in the folder for its type."`; toast `("info", "Added", "3 downloads")`.
- One link, or text with no link, behaves exactly as today.
- A text drop on the window keeps adding every link, with no limit.
- No extension files change. Commits carry no Co-Authored-By line.
- Every test isolates as `tests/conftest.py` does (nothing extra needed for these).

## Review Focus

1. Tab in the link box moves to the next control, not a tab character (keyboard users) - Task 2 test.
2. A copied `.torrent` path with a space in it still pre-fills whole - Task 1 test.
3. The same link pasted twice counts once, so 10 links plus a repeat is not refused - Task 1 test.
4. 13 links left on the URL tab do not block a download from the Magnet tab - Task 2 test.
5. A file link beside a video-site link is not sent to yt-dlp - Task 3 test.

---

### Task 1: One link finder for drop, clipboard and dialog

**Files:**
- Modify: `utils.py` (beside `same_link`)
- Modify: `gui2/app.py` (`_unwrapped` removed, `_looks_like_url`, `_new_download`, `dropEvent`)
- Test: `tests/test_several_links.py` (new)

**Interfaces:**
- Produces: `utils.looks_like_link(s: str) -> bool` (today's `_looks_like_url` body); `utils.links_in(text: str) -> list[str]` (the words of `text`, unwrapped as `_unwrapped` does, that `looks_like_link`; once each, in order); `utils.links_text(text: str) -> str` (what of copied text goes in the link box: an existing `.torrent` file path as it is - a path may hold spaces - else `"\n".join(links_in(text))`, `""` for none).
- `DownloadAppV2._looks_like_url = staticmethod(utils.looks_like_link)` (tests call it).

- [ ] **Step 1: Write the failing tests** in `tests/test_several_links.py`:
  - `test_links_in_takes_lines_spaces_and_sentences`: `"see https://a.test/1.zip, and (https://a.test/2.zip).\nmagnet:?xt=urn:btih:" + "a"*40` -> the two links and the magnet, in that order.
  - `test_links_in_keeps_a_bracket_the_link_opened`: `"(https://w.test/wiki/Foo_(bar))"` -> `["https://w.test/wiki/Foo_(bar)"]`.
  - `test_links_in_counts_a_repeat_once`: the same link twice -> one.
  - `test_links_in_takes_a_torrent_only_as_a_file`: `"ubuntu.torrent"` -> `[]`; an existing `tmp_path/"a.torrent"` -> `[its path]`.
  - `test_links_text`: several links in a sentence -> joined one a line; `"nothing here"` -> `""`; an existing `tmp_path/"my files"/"a b.torrent"` -> that path unchanged.
  - `test_new_download_prefills_every_copied_link`: clipboard `"get https://a.test/1.zip and https://a.test/2.zip"`, `DownloadAppV2._new_download(win)` on a `SimpleNamespace` whose `_add_download` records -> prefill `"https://a.test/1.zip\nhttps://a.test/2.zip"`; clipboard `"hello"` -> `""`.

- [ ] **Step 2: Run them** - `pytest tests/test_several_links.py -q` - Expected: FAIL (`utils` has no `links_in`).

- [ ] **Step 3: Implement** the three `utils` functions (move `_unwrapped` there as `_unwrapped`); in `gui2/app.py` delete `_unwrapped`, make `_looks_like_url` the staticmethod above, `_new_download`'s prefill `utils.links_text(clip)`, and `dropEvent`'s text branch `urls = utils.links_in(md.text())`.

- [ ] **Step 4: Run** `pytest tests/test_several_links.py tests/test_open_many.py tests/test_new_download.py -q` - Expected: PASS.

- [ ] **Step 5: Commit** `feat: one link finder for drops, the clipboard and New Download`.

### Task 2: The dialog takes several links

**Files:**
- Modify: `gui2/dialogs/new_download.py`
- Modify: `gui2/palette.py` (the input rules take `QPlainTextEdit#linkBox`)
- Test: `tests/test_several_links.py`

**Interfaces:**
- Consumes: `utils.links_in`, `utils.links_text`.
- Produces: `NewDownloadDialog.links() -> list[str]` (`utils.links_in` of the box); `values()["links"]`: the links when the URL tab holds two or more, else `[]`; `self.url_edit` keeps `text()` / `setText()`; `self.links_note` (QLabel); `self.dl` (the Download button).

- [ ] **Step 1: Write the failing tests** (use a `_dlg` helper like `tests/test_new_download.py`'s):
  - `test_one_link_is_as_before`: `_dlg(url="https://x/a.zip")` -> `links() == ["https://x/a.zip"]`, `name_edit.isEnabled()`, `links_note.isHidden()`, `values()["links"] == []`.
  - `test_several_links_are_counted_and_share_the_settings`: three links set in the box -> `links_note.text() == "3 links"`, not hidden; `name_edit` and `use_ytdlp` disabled, placeholder `"Named from each link"`; `values()["links"]` the three; `dl.isEnabled()`.
  - `test_more_than_ten_is_refused_in_words`: 13 links -> `"Only 10 links at a time - 13 pasted"`, `not dl.isEnabled()`; 10 -> enabled.
  - `test_the_magnet_tab_is_not_blocked_by_links_left_on_the_url_tab`: 13 links, then `tabs.setCurrentIndex(MAGNET_TAB)` -> `dl.isEnabled()`, `values()["links"] == []`.
  - `test_several_links_ask_no_server_for_a_name`: after setting two links, `gen = d._probe_gen; d._start_name_probe()` -> `d._probe_gen == gen`.
  - `test_several_links_open_on_the_url_tab`: `_dlg(url=MAGNET + "\nhttps://x/a.zip")` -> `tabs.currentIndex() == URL_TAB`, both in `links()`.
  - `test_the_link_box_grows_and_tab_moves_on`: height with 4 lines > with 1; 20 lines no taller than 6 lines; `url_edit.tabChangesFocus()`.
  - `test_paste_brings_every_link`: clipboard `"see https://a/1 and https://a/2"` -> `d._paste()` -> box text `"https://a/1\nhttps://a/2"`; clipboard `"plain words"` -> box `"plain words"` (as today).
  - `test_the_hint_for_several_links`: two links, category Auto, categorize on -> `dest_hint` `"Each is saved in the folder for its type."`; category `"Video"` -> `"Saved to:  " + os.path.join(base, "Video")`.

- [ ] **Step 2: Run them** - Expected: FAIL.

- [ ] **Step 3: Implement.** A small `QPlainTextEdit` subclass for the box: `objectName "linkBox"`, `setTabChangesFocus(True)`, no wrap, no horizontal scroll bar, `text()`/`setText()` as aliases, accessible name `"Links, up to 10, one a line"`, fixed height for `min(lines, 5)` lines (re-fit on `textChanged`). Then: `links_note` under the box (muted; error colour over the limit); `_sync_links()` on the box's `textChanged` and `tabs.currentChanged` sets the note, greys the name box and the yt-dlp tick with 2+ links, and `dl.setEnabled(tab != URL_TAB or n <= MAX_LINKS)`; `_start_name_probe` returns with 2+ links; the constructor picks the Magnet/Torrent tab only for a single link; the yt-dlp auto-tick reads `self.url_edit.text()` (QPlainTextEdit's `textChanged` carries no text); `_update_dest_hint` handles 2+ links first; `_paste` sets `utils.links_text(clip) or clip.strip()`; `values()` adds `links`. Palette: add `QPlainTextEdit#linkBox` to the three input rules.

- [ ] **Step 4: Run** `pytest tests/test_several_links.py tests/test_new_download.py tests/test_typed_video_names.py tests/test_connections_per_download.py tests/test_web_add_unattended.py tests/test_update_download.py -q` - Expected: PASS.

- [ ] **Step 5: Commit** `feat: New Download takes up to 10 links`.

### Task 3: The window adds each link

**Files:**
- Modify: `gui2/app.py` (`_on_new_download_finished`, `_add_many`, new `_add_each`)
- Test: `tests/test_several_links.py`

**Interfaces:**
- Consumes: `values()["links"]` from Task 2.
- Produces: `DownloadAppV2._add_each(self, pairs: list[tuple[str, dict]])` - `_continue_add_download(self, v, url, "", False)` for each, then the one toast `_add_many` shows today (`_display_name` for one, `"%d downloads"` counted from what was added). Called as `DownloadAppV2._add_each(self, ...)` (tests drive `_add_many` on stand-in windows).

- [ ] **Step 1: Write the failing tests**, on `test_torrent_duplicates.window` (the window's real add path with a recording queue) and a stand-in dialog in `window._add_dialogs` finished with `QDialog.Accepted`:
  - `test_several_links_are_each_added_with_the_dialogs_answers`: links `https://a.test/1.zip`, `https://a.test/2.iso`, `https://www.youtube.com/watch?v=abc`; dialog values: save_dir `tmp_path`, queue `"Main"`, connections 4, yt_format `"b[height<=720]"`, Referer header -> three tasks; names `1.zip`, `2.iso`; only the YouTube one `use_ytdlp`; each saved under `tmp_path`; each has the Referer; toasts end with `("info", "Added", "3 downloads")`.
  - `test_a_link_already_listed_is_not_added_again`: one of them added first -> two more tasks, an `"Already in the list"` toast, and `("Added", "2 downloads")`.
  - `test_one_link_still_goes_the_old_way`: `links == []` -> one task, and no `"Added"` toast from the several-links path.

- [ ] **Step 2: Run them** - Expected: FAIL.

- [ ] **Step 3: Implement.** In `_on_new_download_finished`, after the `skip_dialog` handling: with 2+ `links`, `DownloadAppV2._add_each(self, [(u, dict(v, url=u, filename="", suggested="", headers=dict(v["headers"]), use_ytdlp=is_ytdlp_url(u))) for u in links])` and return. `_add_many` keeps its one-file rule and `_many_at`, then calls `_add_each` with `_quick_values` pairs.

- [ ] **Step 4: Run** `pytest tests/test_several_links.py tests/test_open_many.py tests/test_torrent_duplicates.py tests/test_new_download.py -q` - Expected: PASS.

- [ ] **Step 5: Commit** `feat: each link of New Download is added with its answers`.

Then: the full suite twice, push, check CI; a real look at the dialog off screen with real fonts (one link, three, thirteen).
