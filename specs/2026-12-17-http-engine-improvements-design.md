# HTTP engine improvements - design

Asked 2026-12-17: "brainstorm new ideas to make it better" for the download
engine (not torrents), then "do 1-4", "10", "5 6", and "go ahead with these
approaches and order". All of it is `downloader.py` (the segmented HTTP
engine, also used for a video's file by `run_media`).

## Measured first (scratchpad `engine_bench/`)

- Top speed (idea 4): 512 MiB from a server on this PC, 744 MiB/s on 8
  connections, 698 on 16; the server alone (bytes read and dropped) 909.
  About six times a gigabit line: chunk size and per-chunk flush are no
  limit. **Idea 4 needs no change.**
- The slow part (ideas 1, 2): 32 MiB, 8 connections at 1 MiB/s each: 4.2 s.
  The same with one connection at a quarter of that: 16.2 s - seven
  connections finish and wait for the eighth. Splitting would make it ~4.5 s.
- Mirror lists (idea 10): of openSUSE, LibreOffice, Fedora, GNU, VideoLAN,
  SourceForge, kernel.org, Google, Blender and GitHub, none sends mirrors or a
  checksum in a header (`Link: rel=duplicate`, `Digest`). openSUSE
  (MirrorCache: 11 mirrors, md5/sha-1/sha-256/sha-512, piece hashes) and
  LibreOffice (MirrorBrain: 9 mirrors) answer a metalink to
  `Accept: */*, application/metalink4+xml, application/metalink+xml` - aria2's
  default - on HEAD too. LibreOffice was slow to send the body.

## Goals

Faster when a server's connections differ in speed; no failed downloads from a
short internet drop; no silent corruption after a power cut; fewer refusals
from servers that cap connections; mirrors and a checksum for free where the
server offers them.

## Non-goals

Torrents, HLS, yt-dlp's own downloader. HTTP/2. A Windows "am I online" check
or a probe of a known website (rejected for 5). Piece hashes from a metalink.

## Anti-goals

More connections than the server allows (bans). A file reported Completed
that is not what the server sent. Any new outside contact the privacy policy
does not already cover (mirrors a server lists are its own redirects' kin and
go in the policy's "sites you download from" line).

## Order and parts (each its own commit and test)

### A. Progress saved only as far as the disk has it (idea 6)

Today each chunk is `f.flush()`ed to Windows but never forced to disk, while
the download list is (`utils.write_durably` fsyncs). After a power cut the list
can claim bytes Windows never wrote; the temp file is sparse, so those read as
zeros and the download finishes "Completed" with holes.

- `T.Segment` gains `saved`: bytes of this part known to be on disk. It is what
  `to_dict` writes as the part's `downloaded` (and the task's `downloaded` is
  their sum while segments exist); `from_dict` reads it back as both.
- `_transfer`'s monitor loop (it already wakes every 0.25 s) every
  `FLUSH_EVERY` (3 s): reads each part's `downloaded`, forces the temp file to
  disk (`os.fsync` on a handle of its own - Windows and Linux flush the file's
  cached data whichever handle wrote it), then sets each part's `saved` to what
  it read. Once more as the run ends (pause, cancel excepted, error, finish).
- A non-ranged download (one stream, restarts anyway) is left as it is.
- My calls: 3 s; the fsync on the monitor thread (a slow disk delays only
  that download's progress numbers, not its writing); a fsync that takes over
  1 s is logged.

### B. Waiting for the internet (idea 5)

Today a part gives up after `MAX_RETRIES` (5) with waits 2/4/8/16/30 s, and the
task is ERROR "Connection lost": an outage over about a minute fails every
running download.

- An error on making a connection that means the network is not there -
  the name not found (`NameResolutionError` / getaddrinfo), a connect timeout,
  network or host unreachable/down (WinError 10050, 10051, 10065; ENETUNREACH,
  EHOSTUNREACH, ENETDOWN) - is not a retry. The part waits 2, 4, 8 ... 60 s
  and tries again, for as long as `NET_WAIT` (30 min) since the download last
  streamed; past it, ERROR "No internet for 30 minutes - Resume to retry".
  A refused connection (WinError 10061) is a server's answer: retried as now.
- `task.net_wait` (transient, not saved): when it started waiting. The card
  says "Waiting for the internet…" in place of its progress line; the
  drawer's log gets one line when it starts and one when it is back. Cleared
  when a stream is accepted.
- Such errors do not halve the connection gate (it is not the server's limit).
- Only while Windows does not say the PC reaches the internet
  (`lines.online()`: GetNetworkConnectivityHint, Windows' own check; nothing
  is sent). Online, a name that will not resolve or a server that will not
  answer is the site's, and is retried and fails as before (review finding 2,
  fixed after the first cut waited 30 minutes for it).
- My calls: 30 min and 60 s as said. The web client says "Waiting for the
  internet…" too (`netWait`; review finding 3 - the first cut left it out).

### C. The slowest part is split when a connection is free (ideas 1 + 2)

Today `_build_segments` cuts the file into fixed parts and each thread
(`_worker`) streams its own to the end, then the thread ends.

- A thread that finishes its part takes another: the part with the most time
  left (bytes left / its speed; a part with no speed yet counts as not
  started and is not split) among those streaming now, and takes its second
  half as a new part. A crawling connection's part has the most time left, so
  it is split first and over again: idea 2 needs no code of its own.
- No split when the part has under `MIN_SPLIT` x 2 (2 MiB) left or under
  `MIN_SPLIT_SECONDS` (2 s) of time left. The cut is at least `MIN_SPLIT`
  (1 MiB, many chunks) past where the part has got to, so a chunk being
  written can never cross it (`_worker` already reads `seg.end` at every chunk
  and stops at it).
- Order: the new part is appended to `t.segments` BEFORE the old part's end
  moves, so a list saved in between covers the file (a range in two parts is
  fetched twice, never lost).
- Part speeds: the monitor loop keeps one per streaming part (transient).
- The number of threads stays what it was; ranged downloads only; extra links
  and lines take new parts as they take any (`_source_for`, `_take_line`).
- My calls: 1 MiB / 2 s; half of what is left (repeated splits rebalance).
  Changed while building (2026-12-17): MIN_SPLIT 512 KiB (each side keeps
  at least that; a part under 1 MiB left is not split) and the cut is weighted
  by speed - the thread offers what its last part ran at, and the cut is where
  both would finish together (half when unknown). With 1 MiB and halves, a
  part at a quarter speed got under 2 MiB left after one split and could not
  be split again: 16 MiB took 10.1 s against the old 16 (best ~5); now 6.7.
  On the 32 MiB / 8 connections case: 16.2 s before, 6.7 s now; all equal,
  4.2 then, 4.4 now. Top speed 744 -> ~620 MiB/s: part A's forced write of
  the whole file at the end.

### D. A server's connection limit is remembered (idea 3) - NOT BUILT

Built and measured 2026-12-17, then taken out: no gain. A server capped at 2
connections, 16 MiB at 2 MiB/s a connection, 8 parts: nothing remembered
5.11 s / 16 refusals; starting at the remembered 2 (as designed) 4.86 s / 16;
also never going above it 5.11 s / 12. The refusals come as each part ends -
the server counts a connection a moment past its last byte, which
`_pushed_back` already meets - not from the starting gate. The code and its
test are in scratchpad `engine_bench/part-d-host-limits.patch` if it is ever
wanted. What follows is the design as it was.

Today every download starts at 4 connections and meets a capped server's limit
again by being refused (`_pushed_back`).

- When a run was pushed back, the most connections the server streamed at once
  is kept for its host (the final host after redirects), in
  `host_limits.json` in the app's data folder: `{host: {"conns": n, "at": t}}`.
  A later run that streams more than that, with no refusal, removes it.
- A new download starts its gate at the kept number instead of 4 (never above
  the cap the settings give). The gate still grows on accepted streams, so an
  old number costs nothing. A host rule with a connection count wins, as now.
- Entries older than 30 days are ignored. One lock in `downloader` for the
  file (downloads finish together).
- The privacy page lists it with what is stored ("how many connections each
  site allowed"); both pages (`privacy.html`, `privacy-store.html`) and
  PRIVACY.md.

### E. Mirror lists and their checksum (idea 10)

- The probe's HEAD carries aria2's Accept (`*/*, application/metalink4+xml,
  application/metalink+xml`). If its Content-Type is a metalink, the list is
  fetched with a GET of the same Accept (1 MB cap, `CONNECT_TIMEOUT`) and read
  with `xml.etree` (the expat Python ships refuses entity expansion attacks).
  The rest of the probe goes on WITHOUT that Accept, as today, so the file and
  its type come from the normal answer. Any failure: no mirrors, as today.
- From the list: the size (must equal the probe's, else the list is ignored),
  http(s) URLs not the download's own (up to 10, by priority), and the
  sha-256. URLs go into `task.mirrors` (the extra-link machinery: no browser
  headers, every answer checked, a bad one dropped). The sha-256 is kept on
  the task (`task.sha256_expected`, saved; `task.sha256` stays the
  digest of the file as read - one field for both let a bad file pass, review
  finding of 2026-12-17) and checked when it finishes, whatever the
  checksum setting - a mismatch is ERROR as today's.
- Servers that do not offer one answer HEAD as before: no extra request.
- The privacy page's "sites you download from" line names mirrors a server
  lists.

## Lost / risks

- A, the fsync: on a slow disk a fsync every 3 s per download costs some
  throughput. Not measured on a hard disk.
- B: a site whose name stops resolving for good (gone) waits 30 min before it
  fails.
- C: more parts in the saved list (bounded: one per MiB at most).
- E: a server that misreads the metalink Accept could answer oddly; aria2 has
  sent it by default for years.

## Left to the builder

Names of tests, exact log wording, where in the card the waiting text goes.
