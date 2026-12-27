# Play while downloading (plain downloads)

Asked 2026-12-26 ("8"); approach A picked 2026-12-27 ("8 -A").

## Why

A video that is downloading cannot be watched until it finishes, because
the engine splits the file into 8-32 parts fetched side by side. The start
of the file is complete only when part 1 is, about 1/8 of the way through.
The user wants to start watching a video while it comes.

Torrents already have this (`task.in_order`, the drawer's "Download in
order" switch, the card menu's "Play preview"). Plain HTTP downloads have
nothing like it.

## Goals

- A plain download can be fetched **in order**: the bytes from the start
  of the file are whole first, and that whole part grows at the download's
  full speed.
- An MP4/MOV/M4V whose index (the `moov` box) is at the END of the file gets
  that index early, so the player can open it.
- **Play now** in the card menu opens the unfinished file in VLC. If the
  start is not there yet, it switches the download to in-order and opens VLC
  by itself once enough of the start is on disk.
- A download that finishes while VLC plays it finishes normally.

## Non-goals

- Skipping ahead past what is downloaded (approach B, not picked). VLC plays
  zeros or stops there.
- Other players. VLC reads the `.hfdownload` file by its content; Windows'
  own players go by the name and cannot open it.
- Streams (HLS), videos through yt-dlp, torrents (they keep their own
  Play preview).
- A pieces strip for plain downloads (the torrent drawer's `PiecesBar`).
  Could come later.

## Anti-goals

- A normal download (in-order off) must not get slower or behave differently.
- In-order must not cost more than a few percent of speed.
- Never lose or double bytes when the switch flips mid-run, on pause, on
  resume.

## Measured before writing (2026-12-27, VLC 3.x on this PC)

Scratchpad `play_probe2.py`, a 20 s H.264 clip, VLC driven through its rc
port with no window or sound:

- VLC plays `y.hfdownload`: it goes by the content, not the name.
- `os.replace` of the file while VLC plays it works, and VLC plays on after
  it (5 s -> 9 s). So the same-drive finish (a rename) is not blocked by a
  player. The unfinished file is kept on the destination's drive by default
  (`utils.temp_download_path`), so this is the usual case.
- VLC is in App Paths (`HKLM\...\App Paths\vlc.exe`) and in
  `HKLM\SOFTWARE\VideoLAN\VLC` (`InstallDir`).

Not measured: removing the source after a copy to another drive while VLC
holds it (expected to work, since the rename above needs the same sharing).

## Approaches

- **A. Download in order, open the partial file in VLC** (picked). Small:
  the engine takes blocks in order, the window launches VLC. Cannot skip
  past what is downloaded.
- **B. Serve the file from HyperFetch's local server** with range support,
  moving the download to where the player seeks. Skipping works; the engine
  must re-prioritise on every seek, and the server must wait for bytes.
  Several times the work.
- **C. Make every video download in order, always.** No switch, but every
  video would pay the small per-block cost, and the drawer's torrent switch
  shows the user already decides this per download.

## Design

### Engine (`downloader.py`)

`task.in_order` (saved since the torrent work) means the same for a plain
download. Read at every block boundary, so it can change while running.

- **Blocks.** In-order, a thread that ends its part takes the **next
  block**: the first `BLOCK` bytes of the lowest-starting part that no thread
  owns. `BLOCK` = `total / 256`, clamped to 1-32 MiB (at most ~256 saved
  parts, and each costs one request). As built (2026-12-27): a run's first
  blocks are 1 MiB and each one taken after is twice the last, up to that
  size. With 4 MiB first blocks, the real VLC check (4 connections at
  256 KiB/s) got the start in one 16 MiB lump after 16.3 s; now 8.3 s.
- **Threads = connections.** A run starts `min(parts, connection cap)`
  threads, on the lowest-starting unfinished parts. Any other unfinished
  part waits, unowned, and is taken in start order. (Today a run starts one
  thread per part and the extra ones wait at the connection gate; a resumed
  in-order download can have ~256 parts.) This applies in both modes. A
  normal download builds no more parts than connections, so it changes
  nothing there.
- **The front keeps moving.** If the lowest unfinished part (the "front")
  is owned by a connection slow enough that its rest would take longer than
  a new block at this thread's speed, the idle thread takes the front's tail
  instead (`_steal`'s cut, aimed at the front, not the part with most time
  left).
- **Switched on mid-run.** The monitor loop in `_transfer` sees `in_order`
  change and, once, cuts each live part `BLOCK` past where it has got to. The
  cut-off rest becomes an unowned part (added to the list before the cut, as
  `_steal` does). The threads finish their short pieces and then take blocks
  from the front.
- **Switched off.** Unowned parts are taken whole, in start order, then
  `_steal` as now.
- **The MP4 index.** When the first part has its first 64 KiB, the top-level
  boxes are read (size 32-bit, `size==1` 64-bit, `size==0` = to the end). If
  `mdat` comes before `moov`, the range from the end of `mdat` to the end of
  the file goes to the front of the queue (cut out of whichever part holds
  it). `moov` first, fragmented MP4, or no `moov` found: nothing extra. Only
  for `.mp4 .m4v .mov`.

### Window

- **Play now** (card menu, beside Open Folder) for a plain download, still
  running or paused, whose name has a video or audio extension. It is not
  shown for torrents, streams or yt-dlp downloads.
- **Ready** = the whole part from the start is at least `max(8 MiB, 1% of
  the file)`, and the MP4 index is on disk if one was needed. If ready, VLC
  opens the temp file at once (`subprocess`, the Windows path,
  `utils.temp_download_path(t)`). If not, `in_order` is switched on, a toast
  says "Opens in VLC when the start is here", and `refresh()` opens it once
  ready. A paused download that is not ready is resumed (in order), since
  Play now asked for it (my call). The wait ends if the download is then
  paused, fails or is removed.
- **"The whole part from the start"** = walk the parts by start from byte
  0, adding each part's downloaded bytes while it starts where the last
  ended. Downloaded bytes, not forced-to-disk ones: VLC reads through
  Windows' cache as we do.
- **No ranges** (the server sends one stream): the file already comes in
  order. Play now works the same, but an MP4 with its index at the end cannot
  get it early. Then the toast says it will play once finished, and VLC is
  not opened.
- **Finished before ready**: the finished file is opened in VLC instead.
- **VLC not found** (App Paths, then `HKLM\SOFTWARE\VideoLAN\VLC`
  InstallDir, then Program Files): toast "Install VLC to watch a download
  before it finishes".
- **The drawer's "Download in order" switch** is shown for these downloads
  too (today it is torrents only), with a tooltip that fits a plain download.
  Overview gets one line while in-order or waiting to play: "Ready to watch:
  340 MB from the start".

## Tests (each fails on the code before)

- In order, from a local server, 8 connections: when half the file is in,
  the whole part from the start is at least half minus 8 blocks. (Today it
  is about 1/8.)
- MP4 with `moov` after `mdat`: the `moov` bytes are on disk while the front
  is still under 25%.
- Switched on mid-run: the front then fills.
- Pause and resume in order: the file is byte-identical to the source, and
  no part is fetched twice beyond the existing split overlap.
- Normal mode: the existing suite. Plus a run that starts with more parts
  than connections starts only cap threads.
- Window: Play now when ready launches the (fake) VLC with the temp path;
  when not ready, it switches in-order on and launches on a later
  `refresh()`; no VLC gives the toast; no ranges plus an end index gives the
  toast and no launch.
- Real check, not in CI (scratchpad): real VLC plays an in-order download
  from a local server throttled to ~2x the clip's bitrate, an MP4 with the
  index at the end. Its time advances before the download finishes, and the
  download then completes while VLC still plays.

## Left to the builder

The constants (`BLOCK` limits, the ready threshold), the exact toast and
tooltip words, where the box reader lives (a small function in
`downloader.py` is enough), and how the window remembers a pending play (a
set of task ids is enough).
