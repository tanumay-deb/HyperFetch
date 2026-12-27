# Play while downloading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A plain video download can be fetched from its start in order, with an MP4's end index fetched early, and "Play now" opens the unfinished file in VLC.

**Architecture:** The HTTP engine (`downloader.py`) gets run-time part ownership: a run starts one thread per connection, and parts no thread holds wait to be taken. With `task.in_order` on, a free thread takes the next block from the front, or the front's tail if the front is slow. The window (`gui2/play.py`, card menu, `refresh()`) decides when the start is there and launches VLC on the temp file.

**Tech Stack:** Python 3.11+, PySide6, requests; pytest with the `media_server` fixture (`tests/conftest.py`).

**Spec:** `specs/2026-12-27-play-while-downloading-design.md`

## Global Constraints

- In-order off: a normal download behaves as now (the existing suite stays green).
- `BLOCK` = `total / 256`, clamped to 4-32 MiB. Ready = whole from the start for at least `max(8 MiB, 1% of the file)` (or the whole file if smaller), plus the MP4 index when one is needed.
- MP4 index only for `.mp4 .m4v .mov`; boxes read from the first 64 KiB.
- VLC only: App Paths `vlc.exe`, then `HKLM\SOFTWARE\VideoLAN\VLC` `InstallDir`, then `%ProgramFiles%\VideoLAN\VLC\vlc.exe` and `%ProgramFiles(x86)%\...`.
- Not for torrents, HLS (`hls.is_hls`) or yt-dlp downloads (`yt_dl.is_ytdlp_task`).
- Repo rules: no extension files touched; harnesses isolate APPDATA/TEMP/TMP; commit only when the test command exits 0 (`pytest ... && git commit`); no Co-Authored-By line.

## Review Focus

- A file smaller than (connections + 1) blocks with in-order on: it downloads as a normal one, no empty or negative parts (Task 3 test).
- An MP4 whose `mdat` has a 64-bit size (`size == 1`): the index is still found (Task 2 test).
- Play now on a download with no temp file yet (just queued): not ready, nothing launched (Task 5 test).
- The frozen app launches VLC with PyInstaller's `QT_PLUGIN_PATH` set (PySide6's runtime hook): VLC 3 would load Qt 6 plugins. `launch` drops it (Task 5 test).
- Paused or removed while waiting to play: the wait ends, nothing opens later (Task 5 test).

---

### Task 1: The whole part from the start

**Files:**
- Modify: `task.py` (`DownloadTask.__init__` transient fields; new methods)
- Test: `tests/test_play_while_downloading.py` (new)

**Interfaces:**
- Produces: `DownloadTask.front() -> int`, `DownloadTask.has_bytes(start: int, end: int) -> bool` (inclusive end), transient `DownloadTask.play_index` = `None` (not read yet) | `False` (none needed) | `(start, end)`. Not saved.

- [ ] **Step 1: Write the failing tests**

```python
def _task(parts, total):
    t = T.DownloadTask("http://x.test/v.mp4", "v.mp4", total_size=total)
    t.segments = []
    for i, (a, b, done) in enumerate(parts):
        s = T.Segment(i, a, b); s.downloaded = done; t.segments.append(s)
    return t

def test_front_walks_the_parts_from_byte_zero():
    # listed out of order, as _steal appends them
    t = _task([(10, 19, 10), (0, 9, 10), (20, 29, 4), (30, 39, 10)], 40)
    assert t.front() == 24

def test_front_stops_at_a_gap_and_is_zero_without_byte_zero():
    assert _task([(0, 9, 5), (10, 19, 10)], 20).front() == 5
    assert _task([(10, 19, 10)], 20).front() == 0

def test_has_bytes_needs_every_byte_of_the_range():
    t = _task([(0, 9, 10), (10, 19, 3), (20, 29, 10)], 30)
    assert t.has_bytes(20, 29) and t.has_bytes(0, 12)
    assert not t.has_bytes(12, 21)

def test_play_index_is_not_saved():
    t = _task([(0, 9, 0)], 10); t.play_index = (5, 9)
    assert "play_index" not in t.to_dict()
    assert T.DownloadTask.from_dict(t.to_dict()).play_index is None
```

- [ ] **Step 2:** Run `python -m pytest -q tests/test_play_while_downloading.py` — FAIL (`front` missing).
- [ ] **Step 3:** Implement in `task.py`. `front`: `pos = 0`; over the parts sorted by start, while a part's `start <= pos`, `pos = max(pos, start + downloaded)`; stop at the first part that starts after `pos`. `has_bytes`: the same sweep from `start` over the regions `(start, start + downloaded - 1)`, true when it passes `end`. `self.play_index = None` beside `self.http_conns`.
- [ ] **Step 4:** Run the test file — PASS.
- [ ] **Step 5:** `python -m pytest -q tests/test_play_while_downloading.py && git add task.py tests/test_play_while_downloading.py && git commit -m "feat: a download knows how much of it is whole from its start"`

### Task 2: Where an MP4 keeps its index

**Files:**
- Modify: `downloader.py` (module-level function near `parts_for`)
- Test: `tests/test_play_while_downloading.py`

**Interfaces:**
- Produces: `downloader.mp4_index_range(head: bytes, total: int) -> tuple[int, int] | None` = the range from the end of `mdat` to `total - 1` when `mdat` comes before `moov`; `None` otherwise. `downloader.INDEX_HEAD = 64 * 1024`, `downloader.MP4_EXTS = {".mp4", ".m4v", ".mov"}`.

- [ ] **Step 1: Write the failing tests**

```python
def box(kind, body=b"", size=None):
    return struct.pack(">I", size if size is not None else 8 + len(body)) + kind + body

def test_an_index_after_the_media_is_found():
    head = box(b"ftyp", b"isom" + b"\0" * 12) + box(b"mdat", size=8 + 1000)
    assert downloader.mp4_index_range(head, 24 + 1008 + 500) == (24 + 1008, 24 + 1008 + 499)

def test_a_64_bit_media_size_is_read():
    mdat = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + 5000)
    head = box(b"ftyp", b"isom" + b"\0" * 12) + mdat
    assert downloader.mp4_index_range(head, 24 + 5016 + 300) == (24 + 5016, 24 + 5016 + 299)

@pytest.mark.parametrize("head", [
    box(b"ftyp", b"isom" + b"\0" * 12) + box(b"moov", b"\0" * 40) + box(b"mdat", size=9000),
    box(b"ftyp", b"isom" + b"\0" * 12) + box(b"moov", b"\0" * 8) + box(b"moof", b"\0" * 8),
    box(b"ftyp", b"isom" + b"\0" * 12) + box(b"mdat", size=0),          # to the end
    b"\x1aE\xdf\xa3 not an mp4",
    box(b"ftyp", b"isom" + b"\0" * 12) + box(b"free", size=10 ** 6),     # mdat past the head
])
def test_no_index_to_fetch(head):
    assert downloader.mp4_index_range(head, 10 ** 7) is None

def test_an_index_reaching_past_the_file_is_none():
    head = box(b"ftyp", b"isom" + b"\0" * 12) + box(b"mdat", size=8 + 1000)
    assert downloader.mp4_index_range(head, 24 + 1008) is None
```

- [ ] **Step 2:** Run — FAIL (no `mp4_index_range`).
- [ ] **Step 3:** Implement: walk boxes from offset 0 while a whole 8-byte header (16 with `size == 1`) fits in `head`; a box size under 8 (other than 0/1) ends the walk with `None`.
- [ ] **Step 4:** Run — PASS.
- [ ] **Step 5:** test command `&& git add downloader.py tests/test_play_while_downloading.py && git commit -m "feat: find an MP4's index from its first bytes"`

### Task 3: Threads per connection, and blocks in order

**Files:**
- Modify: `downloader.py` (`Downloader.__init__` fields near `_live_parts`; `_build_segments`; `_transfer` thread start; `_parts`; `_steal`)
- Modify: `tests/test_split_slow_part.py` (`_engine` helper: `d._owned = set(range(len(parts)))` - in the old model every part had a thread)
- Test: `tests/test_play_while_downloading.py`

**Interfaces:**
- Consumes: `DownloadTask.front()` (Task 1).
- Produces: `downloader.block_size(total: int) -> int` (`BLOCK_MIN = 4 * MiB`, `BLOCK_MAX = 32 * MiB`, `BLOCK_PARTS = 256`); `Downloader._owned: set[int]` (indices a thread holds, under `_split_lock`); `Downloader._take_waiting() -> Segment | None`; `Downloader._next_part(speed: float) -> Segment | None`; `Downloader._steal(speed=0, part=None)`; `Downloader._first: set[int]` (parts to take before any other; filled in Task 4, read here).

- [ ] **Step 1: Write the failing tests**

```python
def test_block_size():
    assert downloader.block_size(100 * MiB) == 4 * MiB
    assert downloader.block_size(2048 * MiB) == 8 * MiB
    assert downloader.block_size(64 * 1024 * MiB) == 32 * MiB

def test_a_waiting_part_is_taken_from_its_start_one_block_at_a_time(monkeypatch):
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    t, d = _engine([(0, MiB - 1, 0), (MiB, 40 * MiB - 1, 0)], owned={0}, total=40 * MiB)
    t.in_order = True
    seg = d._take_waiting()
    assert (seg.start, seg.end) == (MiB, 2 * MiB - 1) and seg.index in d._owned
    assert (t.segments[-1].start, t.segments[-1].end) == (2 * MiB, 40 * MiB - 1)
    assert t.segments[-1].index not in d._owned

def test_without_in_order_a_waiting_part_is_taken_whole():
    t, d = _engine([(0, MiB - 1, 0), (MiB, 40 * MiB - 1, 0)], owned={0}, total=40 * MiB)
    assert (d._take_waiting().end, len(t.segments)) == (40 * MiB - 1, 2)

def test_more_parts_than_connections_start_only_that_many_threads(media_server, make_payload, tmp_path, monkeypatch):
    # 20 saved parts of 1 MiB, 4 connections: the old code started 20 threads
    ...  # count concurrent entries of Downloader._parts (wrap it); assert max == 4, file whole

def test_in_order_the_start_is_whole_first(media_server, make_payload, tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    data = media_server.put("v.mp4", make_payload(32 * MiB)); media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4")); t.in_order = True
    # run on a thread; at the first sample with t.downloaded >= 16 MiB: t.front() >= 12 MiB
    # (the old code: about 4 MiB); then COMPLETED and bytes == data

def test_a_slow_front_is_helped(media_server, make_payload, tmp_path, monkeypatch):
    # in order, 4 connections, the first answer at 1/8 speed (media_server.rates = {0: ...}):
    # a part starting inside the first block is made (the front was split), and the run
    # finishes within 1.5x the time with no slow answer

def test_a_small_file_in_order_downloads_as_a_normal_one(media_server, make_payload, tmp_path):
    # 6 MiB, in order, 8 connections (6 MiB < 9 blocks of 4 MiB): COMPLETED, bytes equal,
    # every part has size >= 1

def test_in_order_pauses_and_resumes_whole(media_server, make_payload, tmp_path, monkeypatch):
    # as test_a_split_download_pauses_and_resumes_whole, with in_order and BLOCK_MIN = 1 MiB
```

(`_engine` here = the helper of `tests/test_split_slow_part.py` plus an `owned` argument, copied into this file.)

- [ ] **Step 2:** Run — FAIL.
- [ ] **Step 3:** Implement:
  - `_build_segments`: with `t.in_order`, ranges and `num_segments != 1`: `c = parts_for(total, num_segments) * max(1, len(self._lines))`, `b = block_size(total)`; if `total >= (c + 1) * b`, the parts are `c` blocks from byte 0 plus one part for the rest; else the normal split.
  - `_transfer`: with ranges, threads start on the first `self._conn_cap` unfinished parts by start (owned); without ranges, on every part as now.
  - `_parts`: holds its part in `_owned` and lets it go on every way out; after a part, `seg = self._next_part(speed)` in place of `self._steal(speed)`.
  - `_take_waiting`: under `_split_lock`, the unowned unfinished part in `_first` with the lowest start, else the one with the lowest start; with `t.in_order` and more than `block + MIN_SPLIT` left, cut it at `pos + block` (new part appended before the end is moved, as `_steal`); mark it owned.
  - `_next_part`: with `t.in_order`, if the lowest unfinished part is owned, streaming, `speed > 0`, and its time left exceeds `max(MIN_SPLIT_SECONDS, block / speed)`, return `self._steal(speed, part=that)`; else `self._take_waiting() or self._steal(speed)`.
  - `_steal`: "waits to start" = owned and not streaming (unowned parts are `_take_waiting`'s); with `part`, cut that one (same size rules); a new part is owned.
- [ ] **Step 4:** Run `python -m pytest -q tests/test_play_while_downloading.py tests/test_split_slow_part.py tests/test_conn_limits.py tests/test_downloader.py tests/test_server_habits.py` — PASS.
- [ ] **Step 5:** that command `&& git add -A downloader.py tests && git commit -m "feat: download in order for plain downloads"`

### Task 4: Switched on mid-run, and the MP4 index first

**Files:**
- Modify: `downloader.py` (`_transfer` monitor loop; new `_recut_for_order`, `_check_index`, `_prioritise`)
- Test: `tests/test_play_while_downloading.py`

**Interfaces:**
- Consumes: `mp4_index_range`, `INDEX_HEAD`, `MP4_EXTS` (Task 2); `_owned`, `_first`, `block_size` (Task 3).
- Produces: `t.play_index` set by every run of a plain download (`False` for a name not in `MP4_EXTS`).

- [ ] **Step 1: Write the failing tests**

```python
def test_switched_on_mid_run_the_front_fills(media_server, make_payload, tmp_path, monkeypatch):
    # 32 MiB, 4 connections, 2 MiB/s each, BLOCK_MIN = 1 MiB; in_order set once
    # t.downloaded >= 4 MiB; at the first sample with t.downloaded >= 20 MiB:
    # t.front() >= 10 MiB (the old code: about 5 MiB); COMPLETED, bytes equal

def test_an_mp4_index_at_the_end_comes_early(media_server, tmp_path, monkeypatch):
    # bytes: ftyp(24) + mdat covering up to total - 1 MiB + moov(1 MiB); 32 MiB; in order
    # at the first sample where t.has_bytes(moov_start, total - 1): t.front() < 8 MiB
    # t.play_index == (moov_start, total - 1); COMPLETED, bytes equal

def test_an_mp4_from_a_server_without_ranges_says_where_its_index_is(media_server, tmp_path):
    # the same bytes under media_server.no_range: t.play_index == (moov_start, total - 1)
    # (read while it runs: sample until it is set), COMPLETED

def test_a_name_that_is_not_mp4_needs_no_index(media_server, make_payload, tmp_path):
    # .mkv: t.play_index is False once 64 KiB are in
```

- [ ] **Step 2:** Run — FAIL.
- [ ] **Step 3:** Implement, all from the 0.25 s monitor loop in `_transfer`:
  - `_recut_for_order()`: when `t.in_order` is on and `self._ordered` is False: under `_split_lock` cut every owned streaming part with more than `block + MIN_SPLIT` left at `pos + block` (the rest an unowned part); then `self._ordered = True`. In-order off sets `self._ordered = False`. Starts False each run (a resumed in-order download may hold big parts).
  - `_check_index()`: once per run, when `t.front() >= min(INDEX_HEAD, total)` (or `downloaded` for a run without ranges): read that many bytes of the temp file; `t.play_index = mp4_index_range(head, total) or False` for `MP4_EXTS` names, else `False`.
  - `_prioritise(start, end)`: once, when `t.in_order`, ranges, and `t.play_index` is a range: for each part whose unfetched bytes overlap it, cut at `max(start, pos)` (a streaming one at no less than `pos + MIN_SPLIT`); the cut-off end is an unowned part added to `_first`.
- [ ] **Step 4:** Run the Task 3 command — PASS.
- [ ] **Step 5:** that command `&& git add downloader.py tests/test_play_while_downloading.py && git commit -m "feat: in order from the moment it is switched on; an MP4's end index first"`

### Task 5: Play now

**Files:**
- Create: `gui2/play.py`
- Modify: `gui2/app_actions.py` (card menu after the torrent "Play preview" branch; `_play_now`, `_plays_due`)
- Modify: `gui2/app.py` (`self._play_waiting = set()` before `self._restore_window()`, line ~204; `self._plays_due()` in `refresh()` after `self._finish_moves()`)
- Test: `tests/test_play_now.py` (new)

**Interfaces:**
- Consumes: `front`, `has_bytes`, `play_index` (Task 1, Task 4).
- Produces: `gui2.play.MEDIA_EXTS: set[str]`, `can_play(t) -> bool`, `ready(t) -> bool`, `needs_whole(t) -> bool` (no ranges and an index range not on disk), `vlc_path() -> str` ("" when none), `launch(path: str) -> None`; `ActionsMixin._play_now(t)`, `ActionsMixin._plays_due()`.

- [ ] **Step 1: Write the failing tests** (a `SimpleNamespace` window with `_toasts.show` recording, `queue.get_task`/`resume_task`, `_play_waiting`, `_save_state`; `play.vlc_path`/`play.launch` monkeypatched)

```python
def test_can_play():
    # http .mp4 / .mkv / .mp3 True; magnet, .torrent, .m3u8, a youtube.com/watch link, .zip False

def test_ready_needs_the_start_and_the_index(tmp_path):
    # temp file present (t.temp_path), total 1000 MiB: front 9 MiB -> False, 10 MiB -> True;
    # play_index (990 MiB, end) not on disk -> False; play_index None for .mp4 -> False;
    # a 5 MiB file whole -> True; no temp file -> False

def test_play_now_when_ready_opens_vlc_on_the_temp_file(...)
def test_play_now_before_the_start_switches_in_order_on_and_opens_later(...)
    # not ready: t.in_order True, t.id in _play_waiting, no launch; made ready, _plays_due() -> one launch, set empty
def test_play_now_resumes_a_paused_download_that_is_not_ready(...)
def test_a_wait_ends_when_paused_or_removed(...)
def test_finished_while_waiting_opens_the_finished_file(...)
def test_no_vlc_says_so(...)        # toast title "VLC not found", no launch, not waiting
def test_no_ranges_and_an_end_index_says_it_plays_once_finished(...)   # toast "Plays once finished"
def test_launch_hands_vlc_no_qt_paths(monkeypatch):
    # QT_PLUGIN_PATH, QML2_IMPORT_PATH set, frozen with sys._MEIPASS on PATH: the Popen env has
    # neither key and no _MEIPASS entry on PATH; the argument is the Windows path
def test_refresh_runs_the_waiting_plays():
    # "self._plays_due()" in inspect.getsource(DownloadAppV2.refresh)
```

- [ ] **Step 2:** Run `python -m pytest -q tests/test_play_now.py` — FAIL.
- [ ] **Step 3:** Implement:
  - `gui2/play.py`: `MEDIA_EXTS` = `ActionsMixin._VIDEO_EXTS` (move it here and use it there) plus `.mp3 .m4a .aac .flac .ogg .opus .wav`. `ready(t)`: `utils.existing_temp_path(t)` exists, `t.front() >= min(max(8 MiB, total // 100), total)` (total 0: 8 MiB), and `play_index` is `False`, or a range `t.has_bytes(*range)`; `None` counts as ready only for names outside `MP4_EXTS`. `launch`: `subprocess.Popen([vlc, os.path.normpath(path)], env=...)` without `QT_PLUGIN_PATH`, `QML2_IMPORT_PATH`, and without `sys._MEIPASS` on PATH when frozen.
  - Card menu: `elif t.status in (T.DOWNLOADING, T.PAUSED) and play.can_play(t):` "Play now" (icon `video`) and Open Folder.
  - `_play_now(t)`: no VLC -> toast ("error", "VLC not found", "Install VLC to watch a download before it finishes."). `needs_whole(t)` -> toast ("info", "Plays once finished", "This server sends the video in one piece, and its index is at the end."). Ready -> `launch`. Else `t.in_order = True`, log line, add to `_play_waiting`, resume it if PAUSED, `_save_state()`, toast ("info", "Getting the start first", "Opens in VLC when enough of it is here.").
  - `_plays_due()`: for each waiting id: gone, PAUSED, ERROR or CANCELLED -> drop; COMPLETED -> launch `t.save_path`, drop; `ready` -> launch the temp file, drop.
- [ ] **Step 4:** Run `python -m pytest -q tests/test_play_now.py tests/test_start_with_saved_state.py tests/test_list_controls.py` — PASS.
- [ ] **Step 5:** that command `&& git add gui2 tests/test_play_now.py && git commit -m "feat: Play now opens an unfinished video in VLC"`

### Task 6: The drawer

**Files:**
- Modify: `gui2/details_drawer.py` (`_show_pieces`: switch visibility and tooltip; Network section: `self.ov_watch = net.add_kv("Ready to watch")`; its text where `ov_conns` is set)
- Test: `tests/test_play_now.py`

**Interfaces:**
- Consumes: `play.can_play`, `DownloadTask.front()`, `gui.theme.human_size`.

- [ ] **Step 1: Write the failing test** `test_the_drawer_offers_in_order_for_a_plain_video`: the real drawer (as the existing drawer tests build it) on a DOWNLOADING http `.mp4`: `in_order` visible, its tooltip names VLC; with `in_order` on and 340 MiB whole from the start, `ov_watch` reads "340 MB from the start" (in `human_size`'s words) and is visible; a `.zip` download: switch hidden, row hidden.
- [ ] **Step 2:** Run — FAIL.
- [ ] **Step 3:** Implement. Torrents keep their tooltip; a plain one: "Fetch the video from its start, a block at a time, so it can play in VLC before it finishes (Play now in the card's menu)." The row shows while `in_order` is on or the task waits to play, for `can_play` tasks.
- [ ] **Step 4:** Run `python -m pytest -q tests/test_play_now.py tests/test_files_tab_keys.py tests/test_file_progress.py` — PASS.
- [ ] **Step 5:** that command `&& git add gui2/details_drawer.py tests/test_play_now.py && git commit -m "feat: the drawer offers Download in order for a plain video"`

### Task 7: Real check, notes, release to main

- [ ] **Step 1:** Scratchpad `play_e2e.py` (isolated APPDATA/TEMP/TMP, `tempfile.tempdir` set first, no app window, no port 21456): a local range server sends an MP4 with its index at the end (made with `bin/ffmpeg.exe`, `-movflags` off, ~60 s at a known bitrate) at about 2x its bitrate; the real `Downloader` in order; `gui2.play.ready` polled; then `gui2.play.launch` (real VLC, `--intf rc` not available through `launch`, so a second VLC started by the script with rc and the same path); VLC's time advances before the download finishes, and the download then completes while VLC still plays. Kill only the VLC it started.
- [ ] **Step 2:** CLAUDE.md (gitignored) note: what was built, the measured facts, what was not checked.
- [ ] **Step 3:** `python -m pytest` twice, each exit 0; `cd chrome_ext/test; npm test` not needed (no extension change).
- [ ] **Step 4:** `git push`, then watch the CI run to the end (`gh run watch <id> --exit-status`).
