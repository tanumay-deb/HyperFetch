"""Download task model + segment bookkeeping shared across GUI, queue and downloader."""
import os
import time
import uuid
import threading
import itertools
import urllib.parse
from enum import Enum
from typing import List, Optional
import utils

class Status(str, Enum):
    QUEUED = "Queued"
    SCHEDULED = "Scheduled"
    DOWNLOADING = "Downloading"
    PAUSED = "Paused"
    COMPLETED = "Completed"
    ERROR = "Error"
    CANCELLED = "Cancelled"

    def __str__(self):
        # without this, f"{status}" / str(status) yields "Status.DOWNLOADING"
        # (Enum.__str__) instead of the value "Downloading". JSON persistence is
        # unaffected — the encoder uses the underlying str data, not __str__.
        return self.value

QUEUED = Status.QUEUED
SCHEDULED = Status.SCHEDULED
DOWNLOADING = Status.DOWNLOADING
PAUSED = Status.PAUSED
COMPLETED = Status.COMPLETED
ERROR = Status.ERROR
CANCELLED = Status.CANCELLED

def _migrate_event(e):
    """Normalise one persisted timeline entry to the current dict shape.

    Events used to be stored as ``[timestamp, message]``. Any task saved before
    the level/source fields were added still holds those lists, so a restored
    task would otherwise mix lists and dicts and every ``ev["message"]`` reader
    would raise. Returns None for anything unrecognisable, so junk is dropped
    rather than crashing the restore.
    """
    if isinstance(e, dict):
        return e if "message" in e else None
    if isinstance(e, (list, tuple)) and len(e) == 2:
        return {"time": e[0], "level": "INFO", "source": "System",
                "message": str(e[1])}
    return None


_id_counter = itertools.count(1)
_seq_counter = itertools.count(1)   # monotonic insertion order for FIFO tie-breaks


def number_key(task):
    """A download's place by number - the "#" on its card: when it was added
    (persisted), then the order it was made in. The queue starts waiting
    downloads in this order (queue_manager._push)."""
    return (getattr(task, "added", 0) or 0, getattr(task, "seq", 0))


class Segment:
    """One byte-range of a multi-segment download, written at its own offset
    in the download's pre-allocated ``.hfdownload`` temp file."""

    def __init__(self, index, start, end):
        self.index = index
        self.start = start          # absolute byte offset in the final file
        self.end = end              # inclusive end offset
        self.downloaded = 0         # bytes already written to the part file
        # bytes of it known to be on disk (Downloader forces the file there):
        # what the download list saves. None: not tracked - a part no engine
        # run has held saves as it reads.
        self.saved = None

    @property
    def kept(self):
        """What a resume may count on: written, and forced to disk."""
        return self.downloaded if self.saved is None else min(self.saved, self.downloaded)

    @property
    def size(self):
        return self.end - self.start + 1

    @property
    def complete(self):
        return self.downloaded >= self.size


class DownloadTask:
    """Holds all mutable state for a single download.

    The GUI reads these fields on a timer; the downloader thread writes them.
    Simple attribute reads/writes under the GIL are fine for display purposes.
    """

    _NO_TIMESTAMP = object()

    def __init__(self, url, save_path, filename="", total_size=0,
                 segments=None, downloaded=0, supports_range=True,
                 status=QUEUED, error="", task_id=None, speed_limit=0,
                 headers=None, priority=0, added=_NO_TIMESTAMP,
                 seg_total=0, seg_done=0, queue_name="Main", yt_format=""):
        self.id = task_id or uuid.uuid4().hex
        self.queue_name = queue_name
        # Brand-new tasks stamp `added=time.time()`; from_dict passes the saved
        # value (or 0 for legacy state with no field). 0 means "unknown" and
        # humanize_age renders it as empty — NOT as "just now".
        if added is DownloadTask._NO_TIMESTAMP:
            self.added = time.time()
        else:
            self.added = added or 0
        self.url = url
        self.save_path = save_path
        # the link's last path part, never its query: one with a token in it
        # was a name, and so went to the log (2026-11-10)
        self.filename = filename or (urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
                                     or "download")
        # extra request headers (Cookie/Referer/User-Agent from the browser)
        # needed for auth-gated downloads like Google Drive
        self.headers = headers or {}
        self.total_size = total_size
        self.downloaded = downloaded
        self.supports_range = supports_range
        self.segments: List[Segment] = segments or []
        # status-transition timeline shown in the drawer's Logs tab:
        # [[unix_ts, "Downloading"], ...] capped at EVENTS_MAX. The initial
        # status is set directly (no event) — the timeline starts at the first
        # real transition; "Added" is derived from `added` by the GUI.
        self.events = []
        self._status = status
        # straight to the backing field: constructing a task is not an error
        # happening, and from_dict comes through here on every restore — going
        # via the property would re-log every saved failure at each launch.
        self._error = error or ""
        # computed SHA-256 of the finished file (set by hash verification /
        # Force Recheck); "" until known
        self.sha256 = ""
        # what the server answered (drawer Headers tab). Transient diagnostics,
        # not persisted: they describe one connection, not the download.
        self.response_headers = {}
        self.response_status = 0
        self.remote_address = ""
        # per-file torrent progress, refreshed from aria2.getFiles by the RPC
        # engine: [{index, path, length, completed, selected}, ...], and when it
        # was read. Saved with the file list; the drawer falls back to the
        # static .torrent listing when it is empty.
        self.file_progress = []
        self.files_at = 0.0

        # queue ordering: lower priority value runs first; seq breaks ties FIFO
        self.priority = priority
        self.seq = next(_seq_counter)

        # HLS segment progress (0 when not an HLS download). Persisted across
        # restarts so HlsDownloader can resume past already-fetched segments
        # instead of restarting from segment 0.
        self.seg_total = seg_total
        self.seg_done = seg_done

        # yt-dlp format selector ("" = best/auto); chosen in New Download, used
        # by YtDlpDownloader and persisted so a paused media download resumes
        # at the same quality.
        self.yt_format = yt_format
        # The URL is a page for yt-dlp, not a file. Persisted: a page whose
        # video the engine was fetching in ranges has segments, and without
        # this a restored task would fetch the page itself into them.
        self.use_ytdlp = False
        # yt-dlp has been asked what this is called: the name is the video's
        # title, not a guess from the link - or the link has no one name to
        # give (a playlist). Set by the download as it starts, and while it
        # waits by yt_dl.NameScout. Persisted, or every start would read the
        # page of every waiting video again.
        self.yt_named = False
        # The name the user gave this download - typed in New Download, or
        # by Rename - without its extension (yt_dl.stem): "" when it has none
        # but a guess from the link or the video's title. A video's file is
        # called this rather than by its title, and yt-dlp still chooses the
        # extension, which is only known once it has read the page. Persisted.
        self.name_chosen = ""
        # Connections chosen for this download in New Download; 0 = the
        # setting's, read as it starts. Persisted.
        self.connections = 0
        # The ETag and Last-Modified of the file on the server, so a resume
        # continues only the same file (If-Range on plain downloads, B8;
        # compared on fresh links for video pages). Persisted.
        self.etag = ""
        self.last_modified = ""
        # The master playlist a stream's quality was picked from in the
        # browser: what tells the HLS engine that the stream's sound is a
        # playlist of its own (hls.py). Persisted.
        self.hls_master = ""
        # The quality a stream was picked with, kept when hls._to_ytdlp makes
        # its link the master: another quality of that master is another
        # download (item 7), and yt-dlp joins the sound to it (item 30;
        # yt_dl._choosing_opts). Persisted.
        self.hls_variant = ""

        # connections streaming now, set by the HTTP engine (transient): a big
        # file has 32 unfinished parts and starts on one connection
        self.http_conns = 0
        # where an MP4 keeps its index, read by the HTTP engine from the first
        # bytes (transient): None = not read yet, False = none to fetch first,
        # (start, end) = the range after its media (downloader.mp4_index_range)
        self.play_index = None
        # the same per internet connection, when it runs on several (transient)
        self.line_conns = {}

        # live torrent swarm stats (transient; set by TorrentDownloader's reader)
        self.tor_conns = 0          # connected peers
        self.tor_seeds = 0          # seeders
        # stall-yield bookkeeping (transient): a torrent whose swarm has gone
        # quiet hands its queue slot back rather than blocking the ones behind
        # it, and waits out a growing delay before trying again.
        self.stall_count = 0
        self.retry_after = 0.0
        # when an HTTP download began waiting for the internet (0: not
        # waiting) - the card says so. Not saved, like retry_after.
        self.net_wait = 0.0
        # Why a torrent last gave its slot back ("no peers" / "no seeders") and
        # when - read by the window to say so. Not saved, like retry_after.
        self.yield_reason = ""
        self.yielded_at = 0.0
        # How many times in a row the torrent engine let this one down and it
        # was queued again by itself (torrent.ENGINE_RETRY). Not saved.
        self.engine_retries = 0
        # Swarm health (swarm.py): what the torrent saw while running, and what
        # its trackers said while it waited. Saved, so the order survives restarts.
        self.last_seeds = None
        self.last_seeds_at = 0.0
        self.swarm_seeds = None
        self.swarm_peers = None
        self.swarm_at = 0.0
        self._stall_yield = False
        # one-shot Force Recheck request; the engine consumes it on the next run
        self.force_recheck = False
        # one-shot: the magnet's trackers changed after aria2 was given the
        # torrent. aria2 fixes a download's tracker list when it is added, so
        # the engine adds the torrent again - at once if it is downloading,
        # else on its next start. Not saved: a restart is a fresh add anyway.
        self.trackers_changed = False
        # still sharing a finished torrent (transient): aria2 keeps a seeding
        # torrent "active", so without this a seeding task would sit at 100%
        # looking like it had hung
        self.seeding = False
        # an HLS download rewriting what it fetched as an ordinary MP4
        # (hls.remux): at 100% with no speed, and for a big file for a while,
        # so the card says so. Transient.
        self.finishing = False
        # "Move to…" copying its files to another folder (transient): the card
        # shows how far, and Resume waits for it
        self.moving = False
        self.move_done = 0
        self.move_total = 0
        # Metadata prefetch (magnets only). Transient: a fetch is cheap to
        # repeat and a stale 'failed' must not outlive the session.
        self.meta_fetching = False
        self.meta_failed = False
        self.meta_retry_after = 0.0
        self.tor_upload = 0
        self.tor_uploaded = 0      # total bytes sent for this torrent
        self.tor_pieces = (0, 0)   # (how many, how long) its pieces are
        self.tor_bitfield = ""     # aria2's hex bitfield: the pieces it has
        self.in_order = False      # fetch the main file from its start (torrent.IN_ORDER_*)
        # how fast aria2 says this torrent is coming down, bytes a second
        # (transient): the queue shares the download speed limit out by it
        self.tor_download = 0
        # Which site account queued this. "" means the machine's owner — the
        # desktop app, the extension, and every download that existed before
        # accounts did. Empty is the safe default: a task whose owner cannot be
        # determined belongs to admin, never to whoever asked for it.
        self.owner = ""
        # When it first ran, and when it finished (the site's 30-day
        # retention reads that); stamped by the status setter, 0 until then.
        self.started_at = 0.0
        self.completed_at = 0.0
        # hash-check in progress (transient). A recheck reads the whole payload
        # off disk, so without this the UI shows nothing moving for minutes.
        self.verifying = False
        self.verified_pct = 0
        self.verified_bytes = 0
        self.verified_of = 0          # what the check reads: the whole torrent
        # Torrent infohash, once known. Persisted: it is how a .torrent task
        # finds our archived copy after the user's original file has moved or
        # been deleted.
        self.infohash = ""
        # Trackers added to a torrent added from a .torrent (a magnet keeps
        # its own in its tr=): the engine puts them first in the .torrent it
        # gives aria2 (torrent.add_trackers). Persisted.
        self.extra_trackers = []
        # A torrent's files as [[relative path, size]], last read from its
        # metadata (torrent.remember_files). Persisted: the Files tab falls back
        # to it when the metadata file cannot be found after a restart.
        self.files = []
        # The unfinished-downloads folder (utils.INCOMPLETE_DIR) a torrent is
        # being downloaded in, "" when it is downloaded in its own folder. Set
        # at its first start, cleared once it is moved home. Persisted: a
        # paused one goes on where its bytes are, whatever the setting says.
        self.unfinished_in = ""
        self.temp_path = ""         # where its .hfdownload is (utils.temp_download_path)
        self.mirrors = []           # more links to the same file (downloader.check_mirror)
        # the file's SHA-256 as its server's metalink gave it: what the finished
        # file must be. Not sha256, the digest of what it is - one field for
        # both let a bad file pass a check made against itself
        self.sha256_expected = ""
        # Which files of a torrent to fetch, as aria2's 1-based select-file
        # list ("1,3,5"); "" means all. Persisted, so unticking survives a
        # pause, a restart, and the drawer being closed.
        self.selected_files = ""
        # Who chose the folder. A path: the app sorts this download into the
        # category folders under it (a torrent once its metadata says what it
        # is, anything else again when its real name is known). "": the user
        # picked the place, so it is never moved. None: a download from before
        # this existed, filed the way it used to be. Persisted.
        self.sort_base = None
        # SHA-256 verification result (transient): "", "ok", "fail", "nohash"
        self.hash_status = ""

        self.speed_limit = speed_limit
        self._limiter = utils.RateLimiter()
        self._limiter.set_limit(self.speed_limit)

        # control flags consumed by the downloader threads
        self._pause = threading.Event()
        self._cancel = threading.Event()
        self.lock = threading.Lock()

    EVENTS_MAX = 50

    # ---- status: plain attribute semantics + a transition timeline ----------
    @property
    def status(self):
        return self._status

    @status.setter
    def status(self, value):
        changed = self._status != value
        self._status = value
        if changed:
            # Stamped here rather than derived from the events timeline, which
            # is capped and would forget the moment on a long-lived task. The
            # site's retention clock reads this, so it has to survive restarts.
            if value == DOWNLOADING and not self.started_at:
                self.started_at = time.time()
            if value == COMPLETED and not self.completed_at:
                self.completed_at = time.time()
            self.log_event(str(value))

    def log_event(self, text, level="INFO", source="System"):
        """Append a timeline entry (worker threads call this; list.append is
        GIL-atomic and the GUI only ever reads a snapshot)."""
        self.events.append({"time": time.time(), "level": level, "source": source, "message": str(text)})
        if len(self.events) > self.EVENTS_MAX:
            del self.events[:-self.EVENTS_MAX]

    @property
    def error(self):
        return self._error

    @error.setter
    def error(self, msg):
        """Setting the error IS recording it.

        The engines assign this from about a dozen places each, and only
        torrent.py ever called log_event — so an HTTP, HLS or yt-dlp failure
        set a message the card could show but left the drawer's Logs tab
        completely empty, which is the one place a user looks to find out what
        went wrong. Doing it here covers every engine, including any added
        later, without each one having to remember.

        Only a new, non-empty message is recorded: clearing the error at the
        start of a run is not an event, and a segment loop that sets the same
        failure once per segment should appear once, not eight times.
        """
        msg = msg or ""
        if msg and msg != self._error:
            self.log_event(msg, level="ERROR", source="Engine")
        self._error = msg

    def reset_progress(self):
        """Wipe all download progress so the task restarts from byte 0
        (Restart action). Only call on a non-running task."""
        self._pause.clear()
        self._cancel.clear()
        self.segments = []
        self.downloaded = 0
        self.seg_total = self.seg_done = 0
        self.error = ""
        self.hash_status = ""
        self.sha256 = ""
        self.sha256_expected = ""   # a Restart reads the server's list again
        self.etag = ""
        self.last_modified = ""
        # stamped again when it finishes again: a Restart of one finished days
        # ago read "3 days ago" the moment it was done (2026-11-11)
        self.completed_at = 0.0
        utils.remove_temp(utils.temp_download_path(self))
        self.temp_path = ""
        if self.status != COMPLETED:
            # a half-done video's partial is yt-dlp's own (.part, .ytdl,
            # fragments): left there, the "restart" went on from it
            import yt_dl
            yt_dl.discard_left(self, tries=1)
        self.log_event("Restarted")

    # ---- priority queue ordering: lower priority value first, then FIFO ----
    def __lt__(self, other):
        return (self.priority, self.seq) < (
            getattr(other, "priority", 0), getattr(other, "seq", 0))

    # ---- control API used by the GUI buttons ----
    def request_pause(self):
        self._pause.set()

    def clear_pause(self):
        self._pause.clear()

    def request_cancel(self):
        self._cancel.set()
        self._pause.set()  # also break any sleeping/streaming loops

    @property
    def pause_requested(self):
        return self._pause.is_set()

    @property
    def cancel_requested(self):
        return self._cancel.is_set()

    @property
    def percent(self):
        # HLS: total bytes unknown up front, drive % from segment count
        if self.seg_total > 0:
            return min(100, int(self.seg_done * 100 / self.seg_total))
        if self.total_size <= 0:
            return 0
        return min(100, int(self.downloaded * 100 / self.total_size))

    def _regions(self):
        """(start, end) of what each part has written, by start."""
        return sorted((s.start, s.start + s.downloaded - 1)
                      for s in self.segments if s.downloaded > 0)

    def front(self):
        """Bytes whole from the file's start: what a player can read in
        order (parts are listed as they were made, not by place)."""
        pos = 0
        for a, b in self._regions():
            if a > pos:
                break
            pos = max(pos, b + 1)
        return pos

    def has_bytes(self, start, end):
        """Whether every byte from start to end (inclusive) is written."""
        pos = start
        for a, b in self._regions():
            if a > pos:
                break
            pos = max(pos, b + 1)
            if pos > end:
                return True
        return pos > end

    def recompute_downloaded(self):
        """Sum segment progress -> total downloaded (used after resume)."""
        if self.segments:
            self.downloaded = sum(s.downloaded for s in self.segments)

    def set_speed_limit(self, bps):
        self.speed_limit = bps
        self._limiter.set_limit(bps)

    # ---- persistence -------------------------------------------------
    def to_dict(self):
        with self.lock:
            downloaded, seg_done, seg_total = self.downloaded, self.seg_done, self.seg_total
        segs = list(self.segments)
        return {
            "id": self.id,
            "url": self.url,
            "save_path": self.save_path,
            "filename": self.filename,
            "total_size": self.total_size,
            # a part only as far as the disk has it: after a power cut the list
            # claimed bytes Windows never wrote, and they read back as zeros
            "downloaded": sum(s.kept for s in segs) if segs else downloaded,
            "supports_range": self.supports_range,
            "segments": [{"index": s.index, "start": s.start, "end": s.end,
                          "downloaded": s.kept} for s in segs],
            "status": self.status,
            "error": self.error,
            "speed_limit": self.speed_limit,
            "priority": self.priority,
            "added": self.added,
            "seg_total": seg_total,
            "seg_done": seg_done,
            "queue_name": self.queue_name,
            "yt_format": self.yt_format,
            "use_ytdlp": bool(self.use_ytdlp),
            "yt_named": bool(self.yt_named),
            "name_chosen": self.name_chosen,
            "connections": self.connections,
            "etag": self.etag,
            "last_modified": self.last_modified,
            "hls_master": self.hls_master,
            "hls_variant": self.hls_variant,
            "events": self.events[-self.EVENTS_MAX:],
            "sha256": self.sha256,
            "infohash": self.infohash,
            "extra_trackers": list(self.extra_trackers or []),
            "files": self.files or [],
            # the last per-file numbers read, kept with the file list (so under
            # its cap): the Files tab shows them after a restart (2026-10-29)
            "file_progress": (self.file_progress or []) if self.files else [],
            "files_at": self.files_at,
            "tor_bitfield": self.tor_bitfield or "",
            "tor_pieces": list(self.tor_pieces),
            "in_order": bool(self.in_order),
            "unfinished_in": self.unfinished_in or "",
            "temp_path": self.temp_path or "",
            "mirrors": list(self.mirrors or []),
            "sha256_expected": self.sha256_expected or "",
            "selected_files": self.selected_files,
            "sort_base": self.sort_base,
            "is_scheduled": getattr(self, "is_scheduled", False),
            "owner": self.owner,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "last_seeds": self.last_seeds,
            "last_seeds_at": self.last_seeds_at,
            "swarm_seeds": self.swarm_seeds,
            "swarm_peers": self.swarm_peers,
            "swarm_at": self.swarm_at,
            # never write cookies/auth to disk; keep only safe headers (Referer/UA)
            "headers": utils.strip_sensitive(self.headers)
        }

    @classmethod
    def from_dict(cls, d):
        segs = []
        for sd in d.get("segments", []):
            seg = Segment(sd["index"], sd["start"], sd["end"])
            seg.downloaded = seg.saved = sd.get("downloaded", 0)
            segs.append(seg)
        # anything that was in flight when the app closed/crashed must come
        # back as Paused, but flagged so the app automatically resumes it.
        status = d.get("status", QUEUED)
        forced_requeue = status == DOWNLOADING
        if forced_requeue:
            status = PAUSED
        t = cls(
            url=d["url"], save_path=d["save_path"],
            filename=d.get("filename", ""), total_size=d.get("total_size", 0),
            segments=segs, downloaded=d.get("downloaded", 0),
            supports_range=d.get("supports_range", True),
            status=status, error=d.get("error", ""),
            task_id=d.get("id"), speed_limit=d.get("speed_limit", 0),
            headers=d.get("headers") or {}, priority=d.get("priority", 0),
            added=d.get("added"),
            seg_total=d.get("seg_total", 0),
            seg_done=d.get("seg_done", 0),
            queue_name=d.get("queue_name", "Main"),
            yt_format=d.get("yt_format", "")
        )
        t.is_scheduled = d.get("is_scheduled", False)
        t.use_ytdlp = bool(d.get("use_ytdlp", False))
        t.yt_named = bool(d.get("yt_named", False))
        t.name_chosen = d.get("name_chosen", "") or ""
        t.connections = int(d.get("connections", 0) or 0)
        t.etag = d.get("etag", "") or ""
        t.last_modified = d.get("last_modified", "") or ""
        t.hls_master = str(d.get("hls_master") or "")
        t.hls_variant = str(d.get("hls_variant") or "")
        # Missing on every task written before accounts existed, which is why
        # it defaults to "" rather than raising — those belong to admin.
        t.owner = d.get("owner", "") or ""
        t.started_at = float(d.get("started_at", 0) or 0)
        t.completed_at = float(d.get("completed_at", 0) or 0)
        t.last_seeds = d.get("last_seeds")
        t.last_seeds_at = float(d.get("last_seeds_at", 0) or 0)
        t.swarm_seeds = d.get("swarm_seeds")
        t.swarm_peers = d.get("swarm_peers")
        t.swarm_at = float(d.get("swarm_at", 0) or 0)
        t.sha256 = d.get("sha256", "")
        t.infohash = d.get("infohash", "")
        t.extra_trackers = [str(x) for x in (d.get("extra_trackers") or [])
                            if isinstance(x, str) and x.strip()]
        t.unfinished_in = str(d.get("unfinished_in") or "")
        t.temp_path = str(d.get("temp_path") or "")
        t.mirrors = [str(m) for m in d.get("mirrors") or [] if isinstance(m, str)]
        t.sha256_expected = str(d.get("sha256_expected") or "")
        t.files = []
        for f in d.get("files") or []:         # a damaged entry is dropped, not fatal
            try:
                t.files.append([str(f[0]), int(f[1])])
            except (TypeError, ValueError, IndexError, KeyError):
                pass
        t.file_progress = []
        for f in d.get("file_progress") or []:  # a damaged entry is dropped, not fatal
            try:
                t.file_progress.append({
                    "index": int(f["index"]), "path": str(f["path"]), "length": int(f["length"]),
                    "completed": int(f["completed"]), "selected": bool(f["selected"])})
            except (TypeError, ValueError, KeyError):
                pass
        t.files_at = float(d.get("files_at", 0) or 0)
        t.tor_bitfield = str(d.get("tor_bitfield") or "")
        try:
            got = tuple(int(x) for x in d.get("tor_pieces") or ())
            t.tor_pieces = got if len(got) == 2 else (0, 0)
        except (TypeError, ValueError):
            t.tor_pieces = (0, 0)
        t.in_order = bool(d.get("in_order", False))
        t.selected_files = d.get("selected_files", "")
        t.sort_base = d.get("sort_base")
        t.events =[e for e in map(_migrate_event, d.get("events") or []) if e]
        if forced_requeue:
            t._auto_resume = True
            t.log_event("Restored for auto-resume", level="INFO")
        return t
