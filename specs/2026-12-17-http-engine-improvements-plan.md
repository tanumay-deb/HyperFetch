# HTTP engine improvements - implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** the five approved changes to `downloader.py`, in order A-E.

**Architecture:** all inside `Downloader` (`_transfer`'s monitor loop, `_worker`, `_probe_at`) plus `T.Segment` / `to_dict` / `from_dict`, the card's sub-line, and the privacy pages.

**Tech Stack:** Python 3.11+, requests/urllib3, `xml.etree`, pytest with a local threaded HTTP server.

**Spec:** `specs/2026-12-17-http-engine-improvements-design.md`

## Global Constraints

- `FLUSH_EVERY = 3.0` s; `NET_WAIT = 30 * 60` s, waits 2..60 s; `MIN_SPLIT = 1 MiB`, `MIN_SPLIT_SECONDS = 2.0`; host limits kept 30 days in `host_limits.json`; metalink body cap 1 MB, at most 10 mirrors.
- Every new long wait polls pause/cancel in 0.2 s slices (CLAUDE.md concurrency model).
- Tests are hermetic: local servers only (conftest `media_server` or one of the test's own), app data and temp isolated by conftest.
- No "Co-Authored-By" line in commits.

## Review Focus

1. Pause, then resume, in the middle of a split (C): the saved list must still cover the whole file (test in C).
2. A power-cut-style resume: the saved part sizes never exceed what was forced to disk (test in A).
3. Pause/cancel during the internet wait must take effect within a second (test in B).
4. A host whose limit was learned, then raised by the server: the next run is not held at the old number (test in D).
5. A metalink whose size differs from the file's, or that is not XML: ignored, the download goes on as today (test in E).

---

### Task A: progress saved only as far as the disk has it

**Files:** `task.py` (Segment.saved; to_dict/from_dict), `downloader.py` (`_transfer` loop, `FLUSH_EVERY`). Test: `tests/test_durable_progress.py`.

- [ ] Tests: `to_dict` writes each part's `saved`, not `downloaded`, and the task's `downloaded` as their sum; `from_dict` gives `downloaded == saved`; a run against a local server with `os.fsync` wrapped: every saved value a snapshot taken before an fsync that followed it (record (snapshot, fsync time) pairs); after a pause every part's `saved == downloaded`.
- [ ] Run, expect failure. Implement. Run `tests/test_durable_progress.py tests/test_downloader*.py tests/test_task*.py`. Commit "feat: progress is saved only as far as the disk has it".

### Task B: waiting for the internet

**Files:** `downloader.py` (`_worker` except branch, `_net_down(e) -> bool`, `NET_WAIT`), `task.py` (`net_wait` transient), `gui2/download_card.py` (sub-line). Test: `tests/test_net_wait.py`.

- [ ] Tests: `_net_down` True for NameResolutionError, ConnectTimeout, WinError 10051/10065/10050 wrapped as urllib3 NewConnectionError; False for 10061 refused, ReadTimeout, HTTP 503. A download whose host lookups fail for the first ~3 s (patched `socket.getaddrinfo`) completes, was never ERROR, had `net_wait` set meanwhile, and its retries left `MAX_RETRIES` untouched; with `NET_WAIT` patched to 1 s it ends ERROR "No internet for"; pause during the wait returns within 1 s; the card reads "Waiting for the internet…" while `net_wait` is set.
- [ ] Run, expect failure. Implement. Run the new test + `tests/test_conn_limits.py tests/test_server_habits.py`. Commit "feat: a download waits for the internet instead of failing".

### Task C: the slowest part is split when a connection is free

**Files:** `downloader.py` (thread body loops `_worker` then `_steal()`; monitor keeps part speeds; `MIN_SPLIT`, `MIN_SPLIT_SECONDS`). Test: `tests/test_split_slow_part.py`.

- [ ] Tests: `_steal` picks the streaming part with the most time left; none under 2 MiB or 2 s left; the new part is in `t.segments` before the old end moves (patch `list.append` order check by snapshotting coverage inside a wrapped append); the cut is >= 1 MiB past the part's position. End to end: 8 MiB, 4 parts, server caps each connection at 1 MiB/s and one connection at 1/8 of that: finishes under 0.6 x the time the old code needs (measured on the old code in the test's docstring), bytes identical; pause mid-run then resume: complete and identical.
- [ ] Run, expect failure. Implement. Run the new test + `tests/test_conn_limits.py tests/test_mirrors*.py tests/test_lines*.py`. Commit "feat: a free connection takes half of the slowest part".

### Task D: a server's connection limit is remembered - NOT BUILT (measured, no gain; see the design)

**Files:** `downloader.py` (`_learned_limit(host)`, `_remember_limit(host, n, refused)`, `first` in `_transfer`), privacy pages + `tests/test_store_privacy.py` CHANGES if their text moves. Test: `tests/test_host_limits.py`.

- [ ] Tests: two downloads from a `media_server` with `limit = 2`: the first is refused at least once and leaves `{"127.0.0.1": {"conns": 2}}`; the second starts at 2 and is refused 0 times; a run on the same host that streams 3 with no refusal removes it; a host rule with segments ignores it; an entry 31 days old is ignored.
- [ ] Run, expect failure. Implement. Commit "feat: a server's connection limit is remembered".

### Task E: mirror lists and their checksum

**Files:** `downloader.py` (`_probe_at` HEAD Accept, `_metalink(url) -> dict|None`, `_verify_hash` uses `task.sha256`), `task.py` (`sha256` saved), privacy pages. Test: `tests/test_metalink.py`.

- [ ] Tests: a local server that answers a metalink Accept on HEAD with `application/metalink4+xml` and on GET with a metalink naming a second local server and the file's sha-256: both servers serve parts, the file is verified (log line), `task.sha256` set; a wrong sha-256 ends ERROR "SHA-256 mismatch"; size mismatch / broken XML / 2 MB body: ignored, the download completes from the first server alone; a server that ignores the Accept: no extra GET (request log).
- [ ] Run, expect failure. Implement. Commit "feat: mirrors and a checksum from a server's metalink".

### After E

Full suite twice; push; CI green. CLAUDE.md notes. Review of each commit for the user.
