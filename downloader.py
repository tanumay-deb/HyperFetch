"""Segmented HTTP downloader with pause / resume / cancel and resume-from-disk.

A ``Downloader`` is bound to one :class:`task.DownloadTask` and run synchronously
inside a worker thread by the queue. It updates the task's fields in place so the
GUI (polling on a timer) reflects live progress.
"""
import errno
import json
import os
import re
import time
import shutil
import logging
import collections
import ipaddress
import socket
import tempfile
import struct
import threading
import urllib.parse

log = logging.getLogger("hyperfetch.downloader")

import requests
import urllib3
from requests.adapters import HTTPAdapter

import lines
import utils
import task as T

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class _BoundAdapter(HTTPAdapter):
    """Connections from one local address: one internet connection ("line")
    of several. Windows sends a connection bound to an adapter's address out
    of that adapter when it has its own default gateway."""

    def __init__(self, source, **kw):
        self._source = source
        super().__init__(**kw)

    def init_poolmanager(self, *a, **kw):
        kw["source_address"] = (self._source, 0)
        super().init_poolmanager(*a, **kw)


class Session(requests.Session):
    """Keeps the browser's Cookie header on a redirect to the same host
    (every request made with a site's cookies: this engine, HLS, a web
    .torrent link).
    requests drops it on every redirect, the same site's too: a signed-in
    link that redirected met the site's sign-in page, went to yt-dlp, and a
    PDF finished as "report.unknown_video" (2026-11-17). Another host gets
    no cookies, as before, nor does https going down to http (they would
    cross the network in the clear). Cookies the redirect set are kept too."""

    def rebuild_auth(self, prepared, response):
        super().rebuild_auth(prepared, response)
        sent = response.request.headers.get("Cookie")
        to, came = urllib.parse.urlsplit(prepared.url), urllib.parse.urlsplit(response.request.url)
        if not sent or to.hostname != came.hostname or (came.scheme, to.scheme) == ("https", "http"):
            return
        pairs = {}                                  # by name; the redirect's own win
        for part in f"{sent};{prepared.headers.get('Cookie', '')}".split(";"):
            name, eq, value = part.strip().partition("=")
            if name and eq:
                pairs[name] = value
        prepared.headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in pairs.items())


def disposition_name(value):
    """The file name a Content-Disposition header gives, "" when none.
    filename*= (RFC 5987, any charset) before filename=, wherever it stands
    (RFC 6266); the standard library takes whichever comes first."""
    if not value:
        return ""
    m = re.search(r"filename\*\s*=\s*([\w!#$%&+^`{}~.-]+)'[^']*'([^;\s]+)", value, re.I)
    if m:
        try:
            return urllib.parse.unquote(m.group(2), encoding=m.group(1), errors="strict")
        except (LookupError, UnicodeDecodeError):
            pass
    from email.message import Message
    msg = Message()
    msg["Content-Disposition"] = value
    try:
        return msg.get_filename() or ""
    except Exception:
        return ""


def _content_length(r):
    """Content-Length as a number, 0 when there is none. A proxy that repeats
    the header gives "123, 123", and int() of that raised (2026-11-17)."""
    v = (r.headers.get("Content-Length") or "").split(",")[0].strip()
    return int(v) if v.isdigit() else 0


def _is_attachment(r):
    """The server says "save this": a file, whatever Content-Type says - a
    PHP download script that sets no type sends text/html."""
    return (r.headers.get("Content-Disposition") or "").strip().lower().startswith("attachment")


def server_filename(url, resp):
    """Filename advertised by a server response: Content-Disposition first,
    else where a redirect led when it names a file and is not HTML (B7)."""
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    disp = disposition_name(resp.headers.get("Content-Disposition"))
    name = utils.typed_filename(os.path.basename(disp.replace("\\", "/"))) if disp else ""
    final = resp.url or ""
    led = urllib.parse.unquote(os.path.basename(urllib.parse.urlsplit(final).path))
    if (not name and final and final != url
            and "." in led.strip(".")
            and not ctype.startswith("text/html")):
        name = utils.filename_from_url(final)
    return name


def _make_session(pool, source=None):
    """A keep-alive session whose connection pool is sized to the segment count.
    Reusing one session across a download's segments and retries avoids a fresh
    TCP+TLS handshake per request — the biggest single throughput win on HTTPS
    and high-latency links. urllib3's pools are thread-safe for our per-thread
    GETs; sizing the pool to the segment count avoids 'pool is full' churn that
    would silently discard (and not reuse) connections."""
    s = Session()
    kw = dict(pool_connections=pool, pool_maxsize=pool, max_retries=0)
    ad = _BoundAdapter(source, **kw) if source else HTTPAdapter(**kw)
    s.mount("http://", ad)
    s.mount("https://", ad)
    return s

# Read size. Pause and cancel are checked between reads, and a read waits for
# all of its bytes. Measured at 128 KB/s per connection (an 8-way share of an
# 8 Mbit/s line): with 1 MiB reads a pause took 6.1 s, with 64 KiB 0.1-0.3 s.
# Over loopback, server in the same process, the smaller reads still moved
# 2.7 Gbit/s (1 MiB: 4.8).
CHUNK = 65536
MiB = 1024 * 1024
DEFAULT_SEGMENTS = 8   # parallel connections when the server supports ranges
# the file as it is stored: requests asks for gzip by default, and a server
# with a ready-compressed copy (nginx gzip_static) then serves ranges of THAT,
# which cannot be unpacked a part at a time - "Connection lost" (2026-11-17)
HEADERS = {**utils.DEFAULT_HEADERS, "Accept-Encoding": "identity"}
CONNECT_TIMEOUT = 15
MAX_RETRIES = 5        # per-segment attempts before the task errors
SIDECAR_MAX = 8192     # bytes of a .sha256 answer read: the line, never a file
# A server pushing back on one connection too many (see _pushed_back): the
# refused range waits this long, then for a free slot at the gate; a refusal
# this soon after one of ours ended is taken as push-back too; and a
# connection of ours that ended this soon before a request went out may still
# count against it at the server. PUSHBACK_LAG stays under PUSHBACK_WAIT, so a
# range asking again after its wait is judged afresh.
PUSHBACK_WAIT = 0.25
PUSHBACK_WINDOW = 1.0
PUSHBACK_LAG = 0.1
# how a server refuses one connection too many (None = a reset); 503 is
# nginx limit_conn's default - as an ordinary error it spent the range's
# retries and failed the download ("Connection lost", 2026-11-17)
REFUSED = (403, 429, 503, None)
# an extra link (task.mirrors) that hands back this many parts without having
# served a byte is dropped: it refuses us or is down, not merely busy
HANDED_BACK_MAX = 3
STAGGER = 0.01         # delay between segment thread starts (rate-limit friendly)
# how often a running download's file is forced to disk, and its parts'
# saved progress moved up to what that covered (Downloader._flush_to_disk)
FLUSH_EVERY = 3.0
# no internet (Downloader._net_down): how long a download waits for it to
# come back, and the longest wait between tries (2 s, doubling up to this)
NET_WAIT = 30 * 60
NET_RETRY_MAX = 60.0
# a thread whose part is done takes a share of the part with the most time
# left (Downloader._steal) - not of one with under MIN_SPLIT_SECONDS left; each
# side keeps at least MIN_SPLIT, so the cut is never closer than that to where
# the part has got (eight 64 KB chunks)
MIN_SPLIT = 512 * 1024
MIN_SPLIT_SECONDS = 2.0
# how much of a finished file each read of its SHA-256 check takes
# (Downloader._verify_hash): 4 MiB into one buffer hashed 1 GiB in 0.67 s,
# 1 MiB reads in 0.91 s (this PC, 2026-12-17)
HASH_CHUNK = 4 * 1024 * 1024
# a metalink (RFC 5854): the mirror list MirrorBrain / MirrorCache answer
# aria2's Accept with (openSUSE, LibreOffice) - asked for on the probe's HEAD
METALINK_ACCEPT = "*/*, application/metalink4+xml, application/metalink+xml"
METALINK_MAX = MiB
METALINK_MIRRORS = 10
_METALINK_NS = "{urn:ietf:params:xml:ns:metalink}"
_NET_DOWN_ERRNOS = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN,
                    10050, 10051, 10065}     # WSAENETDOWN / ENETUNREACH / EHOSTUNREACH

# Process-wide cap on concurrent segment connections across ALL downloads.
# Without it, N concurrent tasks each open `segments` sockets (N×8), and those
# 30-50 connections starve each other on one uplink — total throughput collapses
# to roughly a single connection's worth. Bounding the total keeps each live
# connection fed. 16 saturates a fast link without thrashing.
GLOBAL_MAX_CONNS = 64
# The same at every start: Settings used to set it to Concurrent x Segments
# when saved, until the next start (2026-11-01).
_GLOBAL_CONNS = threading.Semaphore(GLOBAL_MAX_CONNS)


def probe_info(url, headers=None):
    """Lightweight probe for the file-info dialog: size + content type."""
    info = {"size": 0, "type": ""}
    base = {**HEADERS, **(headers or {})}
    s = Session()                      # the sign-in kept across a redirect
    try:
        r = s.head(url, headers=base, allow_redirects=True,
                   timeout=10, verify=utils.VERIFY_TLS, proxies=utils.PROXIES)
        info["size"] = _content_length(r)
        info["type"] = r.headers.get("Content-Type", "").split(";")[0].strip()
    except (requests.RequestException, ValueError):
        pass

    # Some servers refuse/ignore HEAD (or rate-limit it) — fall back to a
    # 1-byte ranged GET and read the size from Content-Range.
    if info["size"] == 0:
        try:
            with s.get(url, headers={**base, "Range": "bytes=0-0"},
                       stream=True, allow_redirects=True,
                       timeout=10, verify=utils.VERIFY_TLS, proxies=utils.PROXIES) as r:
                cr = r.headers.get("Content-Range", "")
                if "/" in cr:
                    total = cr.split("/")[-1]
                    if total.isdigit():
                        info["size"] = int(total)
                if info["size"] == 0 and r.status_code == 200:
                    info["size"] = _content_length(r)
                if not info["type"]:
                    info["type"] = r.headers.get("Content-Type", "").split(";")[0].strip()
        except (requests.RequestException, ValueError):
            pass
    s.close()
    return info


# An MP4 whose index (moov) comes after its media (mdat) cannot be played
# until the index is there: in order, that range is fetched first. Read from
# the first bytes; only these names are MP4s (a .mkv's cues are not needed).
INDEX_HEAD = 64 * 1024
MP4_EXTS = {".mp4", ".m4v", ".mov"}


def mp4_index_range(head, total):
    """(start, end) of what follows an MP4's media when its index comes
    after it, or None: index first, fragmented, media to the end, not an
    MP4, or the media's header not within `head`."""
    pos = 0
    while pos + 8 <= len(head):
        size, kind = struct.unpack(">I4s", head[pos:pos + 8])
        if size == 1:
            if pos + 16 > len(head):
                return None
            size = struct.unpack(">Q", head[pos + 8:pos + 16])[0]
        if kind in (b"moov", b"moof"):
            return None
        if kind == b"mdat":
            after = pos + size
            return (after, total - 1) if size >= 8 and after < total else None
        if size < 8:
            return None             # size 0 (to the end) or not a box
        pos += size
    return None


# "Download in order" (task.in_order): a free connection takes the next
# block from the front. A run's first blocks are BLOCK_MIN and each one
# taken after is twice the last, up to block_size(): with 4 MiB from the
# start, 4 connections at 256 KiB/s brought the start in one 16 MiB lump
# after 16 s (VLC, 2026-12-27). A file ends with about BLOCK_PARTS parts
# in its saved list.
BLOCK_MIN = 1 * MiB
BLOCK_MAX = 32 * MiB
BLOCK_PARTS = 256
# the front's tail is cut this far past where it has got to (MIN_SPLIT
# elsewhere): a crawling front kept half a MiB, and the start waited on it
FRONT_SPLIT = 2 * CHUNK


def block_size(total):
    return min(BLOCK_MAX, max(BLOCK_MIN, total // BLOCK_PARTS))


def parts_for(total, segments):
    """How many parts a file of `total` bytes is fetched in; `segments` 0 = by its size."""
    if segments == 0:
        mb = total / (1024 * 1024)
        if mb < 10: return 1
        elif mb < 100: return 4
        elif mb < 1000: return 8
        elif mb < 5000: return 16
        return 32
    return min(segments, max(1, total // (1024 * 1024) or 1))


def connections_for(url, segments):
    """The connections a download of `url` asked to run on `segments` gets
    (0 = Auto, by its size). One rule for the engine and for what the window
    says about it beforehand (_finish_mirror_checks)."""
    n = max(0, segments)
    # global ceiling from Settings -> Network -> Max Connections (0 = off).
    # Only clamps an explicit count; Auto mode (0) is left untouched.
    if utils.MAX_CONNECTIONS > 0 and n > 0:
        n = min(n, utils.MAX_CONNECTIONS)
    # per-host rule may force a segment count (some servers reject many
    # parallel connections) — still capped by the global Max Connections.
    rule = utils.host_rule(url).get("segments")
    if rule:
        n = int(rule)
        if utils.MAX_CONNECTIONS > 0:
            n = min(n, utils.MAX_CONNECTIONS)
        log.debug("host rule: %s -> %d segments", url, n)
    return n


class MirrorMismatch(Exception):
    """A second link answered with something other than this file's bytes."""


def check_mirror(t, url):
    """None when `url` can serve this download's file in parts, else why not.

    Asked before a link is added (one ranged GET of one byte): it must take
    ranges and say the same total size as the download. Same size is not proof
    of the same bytes; the engine checks every answer's size again, and a
    .sha256 check (Settings) catches the rest."""
    if not url.lower().startswith(("http://", "https://")):
        return "Only http:// and https:// links can be added."
    if url == t.url or url in (getattr(t, "mirrors", None) or []):
        return "That link is already used by this download."
    if not (t.total_size > 0 and t.supports_range):
        # not started yet, or a server that cannot send parts: ask the first link
        info = probe_info(t.url, getattr(t, "headers", None))
        size = info["size"]
        if not size:
            return "The download's own link does not say how big the file is."
    else:
        size = t.total_size
    try:
        with requests.get(url, headers={**HEADERS, "Range": "bytes=0-0"}, stream=True,
                          allow_redirects=True, timeout=CONNECT_TIMEOUT,
                          verify=utils.VERIFY_TLS, proxies=utils.PROXIES) as r:
            total = r.headers.get("Content-Range", "").rpartition("/")[2]
            if r.status_code != 206:
                return f"That server cannot send parts of the file (HTTP {r.status_code})."
    except requests.RequestException as e:
        return f"That link did not answer: {e.__class__.__name__}."
    if not total.isdigit() or int(total) != size:
        return "That link's file is not the same size as this one: not the same file."
    return None


# A checksum file's line: "<64 hex>  name" (sha256sum; "*name" in binary
# mode), the digest alone, or the digest after its label - BSD's "SHA256
# (name) = ...", OpenSSL's "SHA2-256(name)= ...", "sha256: ...", and what
# PowerShell's Get-FileHash prints ("Hash : ...", "SHA256  ...  path").
_SUM_LINE = re.compile(
    r"\s*(?:(?P<d1>[a-f0-9]{64})(?:\s+\*?(?P<n1>\S.*?))?"
    r"|(?:SHA(?:2-|-)?256|Hash)\s*(?:\((?P<n2>.*)\))?\s*[=:]?\s*(?P<d2>[a-f0-9]{64})"
    r"(?:\s+(?P<n3>\S.*?))?)\s*",
    re.I)


_HEX64 = re.compile(r"(?:sha-?256|sha2-256)?[:=]?\s*([a-f0-9]{64})", re.I)


def _sha256_in_json(data):
    """The SHA-256 a JSON answer gives: under a key that says so ("sha256",
    "SHA-256", "sha256sum"), or a "hash"/"checksum"/"digest" that says so
    itself ("sha256:<hex>") or beside an "algorithm" of SHA-256. Not a hash
    of another kind (BLAKE3 is 64 hex digits too), and "" when it names
    several: which file's is this one's?"""
    found = set()

    def plain(k):
        return re.sub(r"[^a-z0-9]", "", str(k).lower())

    def walk(o, under=""):
        if isinstance(o, list):
            for v in o:
                walk(v, under)
        if not isinstance(o, dict):
            return
        algo = plain(o.get("algorithm") or o.get("algo") or o.get("type") or "") or under
        for k, v in o.items():
            if not isinstance(v, str):
                walk(v, plain(k) if plain(k).startswith(("sha256", "sha2256")) else algo)
                continue
            m = _HEX64.fullmatch(v.strip())
            if not m:
                continue
            named = re.match(r"(?:sha-?256|sha2-256)", v.strip(), re.I) is not None
            if (plain(k).startswith(("sha256", "sha2256"))
                    or (plain(k) in ("hash", "checksum", "digest", "value", "hex")
                        and (named or algo.startswith(("sha256", "sha2256"))))):
                found.add(m.group(1).lower())

    walk(data)
    return found.pop() if len(found) == 1 else ""


def checksum_in(text, names=()):
    """The SHA-256 a checksum file gives, or "": the lines shaped like one,
    or what a JSON answer names (_sha256_in_json). Any 64 hex digits
    anywhere used to do, and a site that answers every address with a web
    page - its home page, a "not found" that says 200 - often has some on it
    (an asset's hash, a token): a good download read "hash mismatch"
    (2026-11-06). That stopped JSON being read at all (2026-11-11). Of a
    list of several files' sums, the one naming a file in `names`: the
    first line was taken, another file's, and read as a mismatch
    (2026-11-12)."""
    text = text.lstrip()
    if text[:1] == "<":
        return ""                           # a web page, an XML error
    if text[:1] in ("{", "["):
        try:
            return _sha256_in_json(json.loads(text))
        except (ValueError, RecursionError):
            return ""                       # cut short at SIDECAR_MAX, or not JSON
    found = []                              # (digest, the file it names, or "")
    for line in text.splitlines():
        m = _SUM_LINE.fullmatch(line)
        if m:
            found.append(((m.group("d1") or m.group("d2")).lower(),
                          m.group("n1") or m.group("n2") or m.group("n3") or ""))
    if len({d for d, _ in found}) <= 1:
        return found[0][0] if found else ""
    wanted = {n.lower() for n in names if n}
    mine = {d for d, n in found if n.replace("\\", "/").rsplit("/", 1)[-1].lower() in wanted}
    return mine.pop() if len(mine) == 1 else ""


def discard_partial(t):
    """Forget a task's partial download: its temp file and its segments."""
    utils.remove_temp(utils.temp_download_path(t))
    t.temp_path = ""
    t.segments = []
    t.downloaded = 0


class Downloader:
    def __init__(self, dtask: "T.DownloadTask", segments=DEFAULT_SEGMENTS,
                 url=None, headers=None, cookies=None):
        """``url``, ``headers`` and ``cookies`` are for a video page's file
        (see run_media): the link yt-dlp found, the headers it would send
        there, and its cookie jar. By default requests go to the task's own
        URL with its own headers."""
        self.t = dtask
        self.url = url or dtask.url
        self.num_segments = connections_for(self.url, segments)
        # browser-supplied headers (Cookie/Referer/UA) merged into every request
        if headers is None:
            headers = getattr(dtask, "headers", None) or {}
        self._base_headers = {**HEADERS, **headers}
        self._probe_ctype = ""
        self._probe_name = ""           # the server's name for the file (Content-Disposition)
        self._probe_final = ""          # where the link led, after redirects
        self._probe_resp = None         # (response, url) kept from _probe_at for part 0 (B6)
        self._attachment = False        # Content-Disposition: attachment - a file, whatever its type
        self._ended_whole = False       # a file sent whole (no ranges) was read to its end
        self._media = False             # set by run_media
        self._resumed = False           # set when resuming existing segments on disk (B8)
        # run_media's file is on disk whole. The task is not Completed on that:
        # yt-dlp still has the file (its post-processors), and the window acts
        # on Completed the moment it reads it - see run_media.
        self.media_done = False
        # adaptive connection gate: shrinks when the server answers 429.
        # Initialized to a safe non-zero placeholder; run() sets the real cap
        # from the ACTUAL segment count once segments exist — deriving it from
        # num_segments would be 0 in Auto mode and deadlock every worker.
        self._conn_cv = threading.Condition()
        self._active_conns = 0
        self._max_conns = max(1, self.num_segments)
        self._conn_cap = self._max_conns
        self._streaming = 0             # connections whose response was accepted
        self._link_streams = collections.Counter()  # the same, by link
        self._served = set()            # links that have streamed to us this run
        self._stream_ended = {}         # link -> when the last of its streams ended
        self._ends = collections.deque(maxlen=64)  # (link, when) of the latest ends
        self._link_ok = False           # the link has served us in this run
        self._dead = set()              # links dropped in this run
        self._to_own = set()            # segments an extra link was too busy for
        self._handed = collections.Counter()  # parts each extra link handed back
        # internet connections this download is spread over (_pick_lines):
        # (name, address) in Settings' order, a session bound to each, and
        # per line the requests running, the streams, failures in a row
        self._lines = []
        self._line_sessions = {}
        self._line_running = collections.Counter()
        self._line_streams = collections.Counter()
        self._line_fails = collections.Counter()
        self._line_dead = set()
        self._line_ended = {}           # line -> when the last of its streams ended
        self._net_since = None          # when the internet went (monotonic), while it is gone
        # parts streaming now (by index), their speeds, and the lock a split
        # is made under (_steal)
        self._live_parts = set()
        self._rates = {}
        self._rate_seen = {}
        self._split_lock = threading.Lock()
        # parts a thread holds (under _split_lock): a run starts a thread per
        # connection, and a part none holds waits to be taken (_take_waiting);
        # parts to take before any other (the MP4 index, _prioritise)
        self._owned = set()
        self._first = set()
        self._block = BLOCK_MIN         # the next block's size, in order (_take_waiting)
        self._metalink = None           # what the first link's metalink said (_read_metalink)
        # one keep-alive session for this download's probe + all segment threads.
        # Auto mode (num_segments==0) can fan out to 32 segments, so size for that.
        self._session = _make_session(max(8, self.num_segments or 32))
        if cookies is not None:
            # a jar, not a Cookie header: requests then sends each cookie only
            # to the hosts it belongs to, redirects included, as yt-dlp does
            self._session.cookies.update(cookies)

    # ------------------------------------------------------------ conn gate
    def _acquire_conn(self):
        # 1) per-task adaptive gate (shrinks to 1 on HTTP 429)
        with self._conn_cv:
            while self._active_conns >= self._max_conns:
                if self.t.pause_requested or self.t.cancel_requested:
                    return False
                self._conn_cv.wait(0.2)
            self._active_conns += 1
        # 2) process-wide gate across ALL downloads — prevents the N×segments
        #    socket pileup. Poll so pause/cancel stays responsive while waiting.
        while not _GLOBAL_CONNS.acquire(timeout=0.2):
            if self.t.pause_requested or self.t.cancel_requested:
                with self._conn_cv:                 # hand the per-task slot back
                    self._active_conns -= 1
                    self._conn_cv.notify_all()
                return False
        return True

    def _release_conn(self):
        _GLOBAL_CONNS.release()
        with self._conn_cv:
            self._active_conns -= 1
            self._conn_cv.notify_all()

    def _throttle_conns(self):
        """Server is pushing back (429 or connection resets): halve allowed
        parallel connections. _grow_conns() restores them on later successes."""
        with self._conn_cv:
            self._max_conns = max(1, self._max_conns // 2)

    def _grow_conns(self):
        """A stream connected successfully: allow one more parallel connection,
        up to the segment count (TCP-slow-start-style ramp; see run())."""
        with self._conn_cv:
            if self._max_conns < self._conn_cap:
                self._max_conns += 1
                self._conn_cv.notify_all()

    def _streams(self, n, src, line=None):
        with self._conn_cv:
            self._streaming += n
            self.t.http_conns = self._streaming     # what the window shows
            self._link_streams[src] += n
            if line is not None:
                self._line_streams[line] += n
                self.t.line_conns = {name: self._line_streams[name] for name, _ in self._lines}
                if n < 0:
                    self._line_ended[line] = time.monotonic()
            if n > 0:
                self._served.add(src)
                self._link_ok |= src == self.url
            else:
                self._stream_ended[src] = time.monotonic()
                self._ends.append((src, self._stream_ended[src]))

    def _pushed_back(self, sent, src):
        """A request was refused - 403, 429, 503 or a reset - before it got going.
        `sent`: when it went out (time.monotonic()).

        While another of this download's connections is streaming, that is the
        server's limit and not a dead link: it is serving us, just not on one
        more connection. So is a refusal just after one of ours ended: a server
        that accounts for a connection a moment longer than we use it -
        connection tracking does - refuses the next one then. The gate drops
        to the connections the server was counting as ours (halving
        undershoots): those streaming, and those that ended just before the
        request went out (PUSHBACK_LAG) or while it was on its way. It grows
        back as streams are accepted, as always; no lasting ceiling, since one
        learnt at such a moment would be one too low for the rest.

        It dropped to the ones streaming alone before, and that was one too
        low: the refused range then waited for the gate, its every slot in
        use, while the server had room - and the gate grows only when a
        stream is accepted, so not before one ended. At that end the next
        range got in and the one after was refused, on the account of the
        one that had just ended, and the gate was one short again: the rest
        of the download came down one connection at a time. On the stand-in
        in tests/test_conn_limits.py (two connections, 6 MB, one connection
        4.0 s) that took 3.3 s, not 2.6: in 1 run of 180, and in 67 of 120
        with a 15.6 ms clock, as on Windows. Now in none of 300.

        False when nothing is streaming or just ended: then it is the link's
        answer. Only `src`'s own streams say so: while an extra link (task.mirrors)
        streams, an expired first link must still read as expired.

        Measured on a stand-in CDN serving two connections, before this:
        refused with a reset, halving and backing off took twice as long as
        one connection; refused with 403, the download failed outright.
        """
        with self._conn_cv:
            now = time.monotonic()
            if (self._link_streams[src] <= 0
                    and now - self._stream_ended.get(src, float("-inf")) >= PUSHBACK_WINDOW):
                return False
            held = self._streaming
            if now - sent < PUSHBACK_WINDOW:    # a timeout tells nothing of that
                held += sum(1 for s, t in self._ends if s == src and t >= sent - PUSHBACK_LAG)
            self._max_conns = max(1, min(self._max_conns, held))
            return True

    # ------------------------------------------------------------ lines
    def _pick_lines(self):
        """The internet connections this download is spread over: [] unless
        two or more of those ticked in Settings are there now, and this is a
        file fetched in parts straight from its server. A proxy or the relay
        ("Get past provider blocks") is one place to connect to; videos,
        streams and torrents keep one line (specs/2026-11-13-multi-line-
        downloads-design.md)."""
        if (utils.LINES_OFF is None or self._media or not self.t.supports_range
                or self.t.total_size < 2 * MiB):
            return []
        if utils.PROXIES or (utils.PROXIES is None
                             and requests.utils.get_environ_proxies(self.url)):
            return []
        parts = urllib.parse.urlsplit(self.url)
        host = parts.hostname or ""
        dest = ""                       # the server's IPv4 address, when known
        try:
            if ipaddress.ip_address(host).version == 4:
                dest = host
        except ValueError:
            # a name the relay carries resolves to it, on loopback; a lookup
            # without a port is given the real address (doh._tcp_port)
            port = parts.port or (443 if parts.scheme == "https" else 80)
            try:
                found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError:
                found = []
            if any(ipaddress.ip_address(f[4][0]).is_loopback for f in found):
                return []
            dest = next((f[4][0] for f in found if f[0] == socket.AF_INET), "")
        found = lines.addresses(utils.LINES_OFF)
        if len(found) < 2:
            return []
        via = lines.route_address(dest)
        if via and via not in {ip for _, ip, _ in lines.available()}:
            # a VPN or tunnel adapter (no gateway: not a line) carries the
            # traffic to this server: connections bound to the lines would go
            # around it (2026-11-17). Asked about the server, not the default
            # route: a VPN may carry some addresses only. A line not ticked is
            # still a line - one Settings calls "same router as ...: adds no
            # speed" can be the one used
            if not ipaddress.ip_address(via).is_loopback:   # a server on this PC
                self.t.log_event("One internet connection: the way to this server is through "
                                 "another adapter (a VPN?), and splitting would go around it")
            return []
        return found

    def _take_line(self):
        """The line for the next request: the one with the fewest running,
        the first in Settings' order of equals. None once every line has
        been dropped: the request goes out unbound, as with one line."""
        with self._conn_cv:
            live = [name for name, _ in self._lines if name not in self._line_dead]
            if not live:
                return None
            name = min(live, key=lambda n: self._line_running[n])
            self._line_running[name] += 1
            return name

    def _leave_line(self, name):
        if name is not None:
            with self._conn_cv:
                self._line_running[name] -= 1

    def _line_serving(self, name, sent):
        """Line `name` reaches the server: a stream on it runs now, or ended
        as a request sent at `sent` went out (a server counts a connection a
        moment past its last byte - _pushed_back). A refusal on it is then the
        server's limit per address, not a fault of the line."""
        with self._conn_cv:
            return bool(self._line_streams[name]) or (
                self._line_ended.get(name, float("-inf")) >= sent - PUSHBACK_LAG)

    def _line_failed(self, name, why):
        """A request on line `name` failed before it streamed. Two in a row
        and the line is dropped for this run (unplugged, no route, or a link
        tied to another address). True while another line is live: the part
        just goes again, so a line never fails a download another can finish."""
        with self._conn_cv:
            self._line_fails[name] += 1
            dropped = self._line_fails[name] >= 2 and name not in self._line_dead
            if dropped:
                self._line_dead.add(name)
            others = any(n != name and n not in self._line_dead for n, _ in self._lines)
        if dropped:
            self.t.log_event(f"Stopped using {name}: {why}", level="WARNING")
            log.warning("line %s dropped for %s: %s", name, self.t.filename, why)
        return others

    def _close_probe_resp(self):
        if self._probe_resp is not None:
            r, _ = self._probe_resp
            self._probe_resp = None
            try:
                r.close()
            except Exception:
                pass

    def _close_sessions(self):
        self._close_probe_resp()
        for s in [self._session, *self._line_sessions.values()]:
            try:
                s.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ probe
    def _capture_response(self, r):
        """Record what the server actually answered, for the Headers tab.

        Only the first segment's response is kept — they are all the same
        request bar the Range header, so storing one per segment would just be
        noise. Set-Cookie is dropped: it is a credential, it is the one response
        header worth leaking, and this ends up on disk with the task.
        """
        if getattr(self.t, "response_headers", None):
            return
        try:
            hdrs = {k: v for k, v in r.headers.items()
                    if k.lower() not in ("set-cookie", "set-cookie2")}
            self.t.response_headers = hdrs
            self.t.response_status = r.status_code
            self.t.remote_address = ""
            raw = getattr(r, "raw", None)
            sock = getattr(getattr(raw, "_connection", None), "sock", None)
            if sock is not None:
                peer = sock.getpeername()
                self.t.remote_address = f"{peer[0]}:{peer[1]}"
        except Exception:
            pass                        # diagnostics must never break a download

    def _probe(self):
        """One request to learn total size + range support, following redirects.

        A first link refused (403/410) even the ranged look - a signed link
        that ran out while it waited its turn - is dropped for an extra link
        (task.mirrors) when there is one, which is asked instead: only the
        first was asked, and the download failed "URL expired" with a link
        that works beside it (2026-11-03)."""
        size, accept, refused = self._probe_at(self.url, self._base_headers)
        left = self._mirrors_left()
        if refused and left:
            self._drop_mirror(self.url, "HTTP %d" % refused)
            size, accept, _ = self._probe_at(left[0], HEADERS)
        self.t.total_size = size
        self.t.supports_range = accept != "none" and size > 0
        self._take_metalink()

    def _probe_at(self, url, headers):
        """(size, accept-ranges, refused) of one link: refused is the 403 or
        410 its ranged look was answered with, else 0."""
        refused = 0
        etag, last_mod = "", ""
        try:
            # the first link's HEAD also accepts a mirror list; a server with
            # none answers it as any HEAD (aria2 has sent this for years)
            r = self._session.head(url, headers=({**headers, "Accept": METALINK_ACCEPT}
                                                 if url == self.url else headers),
                              allow_redirects=True,
                              timeout=CONNECT_TIMEOUT, verify=utils.VERIFY_TLS, proxies=utils.PROXIES)
            if url == self.url and "metalink" in r.headers.get("Content-Type", "").lower():
                # the list, not the file: what follows asks for the file.
                # LibreOffice's MirrorBrain labels the GET's answer a metalink
                # and sends the file itself (measured 2026-12-17); its list is
                # at <link>.meta4, the convention MirrorBrain serves
                at = urllib.parse.urlsplit(r.url or url)
                self._metalink = (self._read_metalink(r.url or url, headers)
                                  or self._read_metalink(urllib.parse.urlunsplit(
                                      at._replace(path=at.path + ".meta4", query="",
                                                  fragment="")), headers))
                raise requests.RequestException("a metalink, not the file")
            size = _content_length(r)
            accept = r.headers.get("Accept-Ranges", "none").lower()
            self._probe_ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            self._probe_name = disposition_name(r.headers.get("Content-Disposition"))
            self._probe_final = r.url or ""
            self._attachment = _is_attachment(r)
            if 200 <= r.status_code < 300:
                etag = (r.headers.get("ETag") or "").strip()
                last_mod = (r.headers.get("Last-Modified") or "").strip()
        except requests.RequestException:
            size, accept = 0, "none"

        # Some servers lie on HEAD; confirm with a ranged GET - always:
        # one that promised ranges there and sent the whole file to a range
        # failed "no longer sends this file in parts", Restart the same
        # (2026-11-17). Asking bytes=0- lets part 0 stream straight from this
        # response (206 with known size, or 200 whole) so a link that counts
        # fetches does not lose one to a throwaway probe GET (B6).
        self._close_probe_resp()
        try:
            r = self._session.get(url,
                             headers={**headers, "Range": "bytes=0-"},
                             stream=True, allow_redirects=True,
                             timeout=CONNECT_TIMEOUT, verify=utils.VERIFY_TLS, proxies=utils.PROXIES)
            if r.status_code in (403, 410):
                refused = r.status_code
            if r.status_code == 200:
                accept = "none"
            if r.status_code == 206:
                accept = "bytes"
                cr = r.headers.get("Content-Range", "")
                if "/" in cr:
                    try:
                        size = int(cr.split("/")[-1])
                    except ValueError:
                        pass
            if size == 0 and r.status_code == 200:
                # a 206's length is not necessarily the file's: "bytes 0-N/*"
                # (total unknown) must not complete early on a partial slice
                size = _content_length(r)
            if r.status_code in (200, 206):
                etag = (r.headers.get("ETag") or "").strip() or etag
                last_mod = (r.headers.get("Last-Modified") or "").strip() or last_mod
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype:
                self._probe_ctype = ctype
            self._probe_name = (disposition_name(r.headers.get("Content-Disposition"))
                                or self._probe_name)
            self._probe_final = r.url or self._probe_final
            self._attachment = self._attachment or _is_attachment(r)
            if r.status_code == 200 or (r.status_code == 206 and size > 0):
                self._probe_resp = (r, url)
            else:
                r.close()
        except requests.RequestException:
            pass
        if url == self.url and not refused:
            if etag:
                self.t.etag = etag
            if last_mod:
                self.t.last_modified = last_mod
        return size, accept, refused

    def _read_metalink(self, url, headers):
        """{"size", "sha256", "urls"} of a metalink (RFC 5854, version 4),
        or None: not there, over METALINK_MAX, not one. The expat Python
        ships refuses entity-expansion attacks."""
        import xml.etree.ElementTree as ET
        try:
            with self._session.get(url, headers={**headers, "Accept": METALINK_ACCEPT},
                                   stream=True, allow_redirects=True,
                                   timeout=CONNECT_TIMEOUT, verify=utils.VERIFY_TLS,
                                   proxies=utils.PROXIES) as r:
                if r.status_code != 200:
                    return None
                # an answer that is the file itself (LibreOffice's) stops here,
                # not a megabyte in
                body = r.raw.read(512, decode_content=True) or b""
                if not body.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
                    return None
                body += r.raw.read(METALINK_MAX + 1 - len(body), decode_content=True) or b""
            if len(body) > METALINK_MAX:
                return None
            f = ET.fromstring(body).find(_METALINK_NS + "file")
            size = int(f.findtext(_METALINK_NS + "size") or -1)
        except (requests.RequestException, urllib3.exceptions.HTTPError, OSError,
                ET.ParseError, AttributeError, ValueError):
            return None
        sha = ""
        for h in f.findall(_METALINK_NS + "hash"):
            if h.get("type") == "sha-256" and re.fullmatch(r"[0-9a-fA-F]{64}", (h.text or "").strip()):
                sha = h.text.strip().lower()
        links = []
        for u in f.findall(_METALINK_NS + "url"):
            link = (u.text or "").strip()
            try:
                rank = int(u.get("priority") or 999999)
            except ValueError:
                rank = 999999
            if link.lower().startswith(("http://", "https://")):
                links.append((rank, link))
        return {"size": size, "sha256": sha, "urls": [u for _, u in sorted(links)]}

    def _take_metalink(self):
        """The metalink's mirrors become extra links (task.mirrors: no
        browser headers, every answer checked, a bad one dropped) and its
        SHA-256 is checked as the download finishes - only when it is the
        list of this file (its size)."""
        m, self._metalink = self._metalink, None
        if not m or m["size"] != self.t.total_size or self.t.total_size <= 0:
            return
        have = [self.url] + list(self.t.mirrors or [])
        new = [u for u in m["urls"] if not any(utils.same_link(u, h) for h in have)]
        new = new[:METALINK_MIRRORS]
        if new and self.t.supports_range:
            self.t.mirrors = list(self.t.mirrors or []) + new
            self.t.log_event("The server lists %d mirror%s; they serve parts too"
                             % (len(new), "s" * (len(new) != 1)))
        if m["sha256"]:
            self.t.sha256_expected = m["sha256"]

    def _take_server_name(self):
        """The name the server gives the file, when its name came from the
        link: not typed (name_chosen), not the browser's - the browser read
        this header itself. Else, as a browser does, the name of where the
        link led, when that names a type: download.mozilla.org/?product=...
        and go.microsoft.com/fwlink/?linkid=... were saved as download.bin.
        Only before anything of it is on disk. Filed by the new name where
        the app chose the folder (sort_base)."""
        name = utils.typed_filename(os.path.basename(self._probe_name.replace("\\", "/")))
        led = urllib.parse.unquote(os.path.basename(urllib.parse.urlsplit(self._probe_final).path))
        if (not name and self._probe_final and self._probe_final != self.url
                and "." in led.strip(".")
                and not self._probe_ctype.startswith("text/html")):    # a sign-in page is no name
            name = utils.filename_from_url(self._probe_final)
        if (not name or name == self.t.filename or getattr(self.t, "name_chosen", "")
                or self.t.filename != utils.filename_from_url(self.t.url)):
            return
        old = os.path.dirname(self.t.save_path)
        folder = (utils.place_download(self.t.sort_base, self.t.url, name)[0]
                  if self.t.sort_base else old or ".")
        self.t.save_path = utils.unique_path(folder, name)
        self.t.filename = os.path.basename(self.t.save_path)
        self.t.log_event(f"Named by the server: {self.t.filename}")
        if self.t.sort_base and os.path.normcase(old) != os.path.normcase(folder):
            try:
                os.rmdir(old)           # the category folder made for the link's name, if empty
            except OSError:
                pass                    # holds something: not ours to take

    def _web_page(self):
        """The server answered with a web page where a file was expected.

        yt-dlp gets one look first: a pasted video page from a site that
        yt_dl._SITES does not name lands here, and yt-dlp knows far more sites
        than that list. A video there hands the task to its engine, the same
        path a ticked "Use yt-dlp" takes; nothing there is the old error.

        Only a link that could be a video page is shown to yt-dlp: one whose
        name is a media name, or names no type at all (a page link is saved
        as "download.bin"). A name that says program, archive, document or
        picture asked for that file. A removed file often redirects to the
        vendor's home page, yt-dlp would find the promo clip on it, and
        "setup.exe" would finish as that clip - a wrong file, silently.
        """
        import yt_dl
        asked_for = utils.category_for(os.path.basename(self.t.save_path))
        found = False
        if asked_for in ("Video", "Music", "Other"):
            self.t.log_event("Got a web page, not the file — asking yt-dlp for a video on it")
            found = yt_dl.can_extract(self.t)
        if self.t.cancel_requested or self.t.pause_requested:
            self.t.status = T.CANCELLED if self.t.cancel_requested else T.PAUSED
            return
        if found:
            log.info("HTTP %s: web page with a video, handing to yt-dlp", self.t.filename)
            self.t.log_event("yt-dlp found a video on the page")
            self.t.use_ytdlp = True          # a resume goes straight to yt-dlp too
            self.t.total_size = 0            # the probe measured the page, not the video
            yt_dl.YtDlpDownloader(self.t, segments=self.num_segments).run()
            return
        self.t.status = T.ERROR
        self.t.error = ("Server sent a web page, not the file "
                        "(login/cookies required — use the browser extension)")

    # ------------------------------------------------------------- planning
    @staticmethod
    def _format_disk_error(exc, path):
        return utils.format_disk_error(exc, path)

    def _check_disk_space(self, path, needed):
        """Raise OSError if the target volume can't hold the file (+64 MiB slack)."""
        import shutil
        try:
            free = shutil.disk_usage(os.path.dirname(path) or ".").free
        except OSError:
            return  # can't tell — let the write try
        if free < needed + (64 << 20):
            raise OSError(
                f"not enough disk space: need {needed >> 20} MiB, "
                f"{free >> 20} MiB free")

    def _build_segments(self):
        """Create segments, pre-allocating the file if total size is known."""
        temp_path = utils.temp_download_path(self.t)

        if self.t.total_size > 0:
            self._check_disk_space(temp_path, self.t.total_size)
            if not os.path.exists(temp_path) or os.path.getsize(temp_path) != self.t.total_size:
                # full length, nothing written: see utils.allocate_file
                utils.allocate_file(temp_path, self.t.total_size)

        if not self.t.supports_range or self.num_segments == 1:
            seg = T.Segment(0, 0, max(0, self.t.total_size - 1))
            self.t.segments = [seg]
            return

        if getattr(self.t, "in_order", False):
            # a block per connection from byte 0, and the rest as one part
            # the threads take block by block (_take_waiting)
            b = BLOCK_MIN
            c = parts_for(self.t.total_size, self.num_segments) * max(1, len(self._lines))
            if self.t.total_size >= (c + 1) * b:
                segs = [T.Segment(i, i * b, (i + 1) * b - 1) for i in range(c)]
                segs.append(T.Segment(c, c * b, self.t.total_size - 1))
                self.t.segments = segs
                return

        n = parts_for(self.t.total_size, self.num_segments)
        if self._lines:
            # more parts than connections, so a line that finishes its parts
            # sooner takes the next ones: the faster line fetches more
            n = min(4 * n * len(self._lines), max(1, self.t.total_size // MiB))

        part = self.t.total_size // n
        segs = []
        for i in range(n):
            start = i * part
            end = self.t.total_size - 1 if i == n - 1 else start + part - 1
            seg = T.Segment(i, start, end)
            segs.append(seg)
        self.t.segments = segs

    # ------------------------------------------------------------- workers
    def _source_for(self, seg):
        """The link this segment is fetched from: the extra links the user
        added (task.mirrors) take segments in turn with the download's own
        one. Read at every request, so a link added while it runs is used for
        the next part asked for, and a dropped one is passed over."""
        if self._media or not self.t.supports_range:
            return self.url
        own = self.url not in self._dead
        if own and seg.index in self._to_own:
            return self.url
        live = [self.url] * own + self._mirrors_left()
        return live[seg.index % len(live)] if live else self.url

    def _mirrors_left(self, but=None):
        return [m for m in getattr(self.t, "mirrors", None) or []
                if m not in self._dead and m != but]

    def _the_range(self, r, start, seg):
        """Whether `r` carries the bytes asked for from `start`, of a file of
        this download's size. A whole-file 200 is that only for a part that
        is the whole file, asked for from its first byte."""
        if r.status_code == 200:
            return start == 0 and seg.start == 0 and seg.end >= self.t.total_size - 1
        cr = r.headers.get("Content-Range", "")
        return (r.status_code == 206 and cr.startswith(f"bytes {start}-")
                and cr.rpartition("/")[2] in (str(self.t.total_size), "*"))

    def _if_range(self):
        """RFC 9110 If-Range validator for the first link: Last-Modified first
        (mirrors keep the file's time while different servers format ETags
        differently), else a strong ETag; never a weak ETag (W/...) (B8)."""
        lm = (getattr(self.t, "last_modified", "") or "").strip()
        if lm:
            return lm
        etag = (getattr(self.t, "etag", "") or "").strip()
        if etag and not etag.startswith(("W/", "w/")):
            return etag
        return ""

    def _drop_mirror(self, url, why):
        if url not in self._dead:
            self._dead.add(url)
            host = urllib.parse.urlsplit(url).hostname or "?"
            self.t.log_event(f"Stopped using the link at {host}: {why}", level="WARNING")
            log.warning("mirror %s dropped for %s: %s", host, self.t.filename, why)

    def _worker(self, seg):
        """Stream one segment, writing directly to the pre-allocated .hfdownload file."""
        temp_path = utils.temp_download_path(self.t)
        attempts = 0
        refusals = 0                    # 403s after the link served us (below)
        net_tries = 0                   # waits for the internet in a row

        while not self.t.pause_requested and not self.t.cancel_requested:
            if self.t.supports_range:
                if seg.complete:
                    return
                start = seg.start + seg.downloaded
                headers = {**self._base_headers, "Range": f"bytes={start}-{seg.end}"}
                mode = "r+b"
            else:
                # no ranges: the whole file again, from its start
                headers = dict(self._base_headers)
                mode = "wb"
                seg.downloaded = 0

            reused = None
            if seg.index == 0 and self._probe_resp is not None:
                reused, self._probe_resp = self._probe_resp, None
            src = reused[1] if reused is not None else self._source_for(seg)
            if_range = ""
            if reused is None and src != self.url:
                # the browser's cookies and referer are for the first link's site
                headers = {**HEADERS, "Range": headers["Range"]}
            elif (reused is None and self._resumed and self.t.supports_range
                  and src == self.url and not self._media):
                if_range = self._if_range()
                if if_range:
                    headers["If-Range"] = if_range
            if not self._acquire_conn():
                if reused is not None:
                    try:
                        reused[0].close()
                    except Exception:
                        pass
                return  # paused while waiting for a connection slot
            line = None if reused is not None else (self._take_line() if self._lines else None)
            session = self._line_sessions.get(line, self._session)
            retry_exc = None
            wait_attempt = attempts
            wait_for = None
            accepted = False
            sent = time.monotonic()
            before = seg.downloaded
            try:
                # with-block guarantees the response/socket closes on every
                # path — incl. raise_for_status() failures and mid-stream errors
                ctx = (reused[0] if reused is not None else session.get(
                    src, headers=headers, stream=True,
                    allow_redirects=True, timeout=CONNECT_TIMEOUT,
                    verify=utils.VERIFY_TLS, proxies=utils.PROXIES))
                with ctx as r:
                    r.raise_for_status()
                    if self.t.supports_range and r.status_code == 200 and if_range:
                        if not self.t.cancel_requested:
                            self.t.status = T.ERROR
                            self.t.error = ("The file changed on the server "
                                            "— Restart to download it again")
                            log.warning("seg %d of %s: file changed on server "
                                        "(HTTP 200 to If-Range %r)",
                                        seg.index, self.t.filename, if_range)
                        return
                    if self.t.supports_range and not self._the_range(r, start, seg):
                        # not the bytes asked for: written at this part's place,
                        # a whole file (or an expired link's page) sent in reply
                        # to a range made a resumed download "Completed" and
                        # nearly twice its size (measured, 2026-11-01)
                        cr = r.headers.get("Content-Range", "")
                        if src != self.url:
                            raise MirrorMismatch(f"answered {r.status_code} {cr or 'without a range'}")
                        if not self._media and self._mirrors_left():
                            # as for an expired first link: the extra links go on
                            self._drop_mirror(self.url, f"answered {r.status_code} to a range")
                            continue
                        # an Error, not a pause: a video's run reads a pause as
                        # the user's and showed "Paused" with no reason. The
                        # other parts stop as they ask again, answered the same.
                        if not self.t.cancel_requested:
                            self.t.status = T.ERROR
                            self.t.error = ("The server no longer sends this file in parts "
                                            "— Restart to download it again")
                            log.warning("seg %d of %s: asked for a range, got %s %s",
                                        seg.index, self.t.filename, r.status_code, cr or "no range")
                        return
                    accepted = True
                    net_tries = 0
                    self._net_back()
                    if line is not None:
                        self._line_fails[line] = 0
                    self._streams(+1, src, line)
                    self._live_parts.add(seg.index)
                    try:
                        self._grow_conns()          # stream accepted -> ramp up one more slot
                        self._capture_response(r)   # for the drawer's Headers tab
                        with open(temp_path, mode) as f:
                            if mode == "r+b":
                                f.seek(seg.start + seg.downloaded)
                            for chunk in r.iter_content(CHUNK):
                                if (self.t.pause_requested or self.t.cancel_requested
                                        or self.t.status == T.ERROR):
                                    return
                                if chunk:
                                    if self.t.supports_range:
                                        need = seg.end - (seg.start + seg.downloaded) + 1
                                        if need <= 0:
                                            break
                                        if len(chunk) > need:
                                            chunk = chunk[:need]
                                    stop = lambda: self.t.pause_requested or self.t.cancel_requested
                                    utils.global_limiter.wait(len(chunk), stop)
                                    self.t._limiter.wait(len(chunk), stop)
                                    f.write(chunk)
                                    # Flush to the OS BEFORE advancing the counter so a
                                    # later abrupt exit (daemon threads killed mid-write)
                                    # can never leave a counted-but-unwritten gap that
                                    # resume would wrongly treat as already-downloaded.
                                    f.flush()
                                    seg.downloaded += len(chunk)
                                    if self.t.supports_range and seg.complete:
                                        break
                    finally:
                        self._live_parts.discard(seg.index)
                        self._streams(-1, src, line)
                if self.t.supports_range and not seg.complete:
                    # A server may answer a range with less than was asked:
                    # the rest is asked for. The part stopped there, and the
                    # download read "Paused" with no reason (2026-11-03).
                    if seg.downloaded == before:
                        attempts += 1           # nothing came: that is a retry
                        if attempts > MAX_RETRIES:
                            if not self.t.cancel_requested:
                                self.t.status = T.ERROR
                                self.t.error = "Connection lost — Resume to retry"
                                log.error("seg %d of %s: the server sent nothing "
                                          "for the range, %d times",
                                          seg.index, self.t.filename, attempts)
                            return
                    continue
                # one answer, read to its end: the whole file, even of no bytes
                self._ended_whole = not self.t.supports_range
                return
            except (requests.RequestException, MirrorMismatch) as e:
                resp = getattr(e, "response", None)
                code = resp.status_code if resp is not None else None
                # a refusal on a line that is serving us is the server's limit
                # per address, met below like any other (2026-11-17)
                if (line is not None and not accepted and not isinstance(e, MirrorMismatch)
                        and not self._line_serving(line, sent)
                        and self._line_failed(line, f"HTTP {code}" if code else "could not connect")):
                    continue            # another line takes the part, at once
                if src != self.url:
                    busy = not isinstance(e, MirrorMismatch) and code in REFUSED
                    if busy and not self._link_streams[src] and src not in self._served:
                        self._handed[src] += 1
                    if self._handed[src] >= HANDED_BACK_MAX:
                        busy = False        # it never works: refusing us, or down
                    if busy and self.url not in self._dead:
                        # most likely the extra link's own cap on connections:
                        # this part goes to the first link, the extra one keeps
                        # the others
                        self._to_own.add(seg.index)
                        log.debug("seg %d: extra link busy (%s), back to the first link",
                                  seg.index, code or "reset")
                        continue
                    if not busy or self._mirrors_left(but=src):
                        # an extra link that fails is dropped, never the download:
                        # its part goes on from the next link at once
                        self._drop_mirror(src, e)
                        continue
                    # the only link left: retried below like the first one
                if not accepted and code in REFUSED and self._pushed_back(sent, src):
                    # the server's limit, not the link's (see _pushed_back):
                    # the range waits a moment, then for a slot at the gate,
                    # and that is not one of its retries
                    log.debug("seg %d refused (%s) while others stream — gate now %d",
                              seg.index, code or "reset", self._max_conns)
                    retry_exc, wait_attempt = e, None
                elif code == 403 and self._link_ok and refusals < 2:
                    # The link served us moments ago, nothing of ours is
                    # streaming now: a server counting a connection until it
                    # closes refuses the next one as ours ends. Two short
                    # waits (2 s, 4 s) tell that from a link that has expired.
                    refusals += 1
                    retry_exc, wait_attempt = e, refusals
                # client errors won't succeed on retry — fail fast with an
                # actionable message (no wasted retry/backoff on a 404/410/403).
                elif code is not None and 400 <= code < 500 and code not in (408, 429):
                    if (src == self.url and code in (403, 410) and not self._media
                            and self.t.supports_range and self._mirrors_left()):
                        # the first link expired: the extra links serve the rest
                        self._drop_mirror(self.url, f"HTTP {code}")
                        continue
                    if not self.t.cancel_requested:
                        self.t.status = T.ERROR
                        if code in (403, 410) and self._media:
                            # a video page's link: a resume extracts a new one
                            self.t.error = (f"The video's link expired (HTTP {code}) "
                                            "— Resume fetches a new one")
                        elif code in (403, 410):
                            self.t.error = f"URL expired (HTTP {code}) — right-click → Refresh Address"
                        elif code in (401, 407):
                            self.t.error = f"Login required (HTTP {code}) — use the browser extension"
                        elif code == 404:
                            self.t.error = "Not found (HTTP 404) — the file may have moved"
                        else:
                            self.t.error = f"HTTP {code} — the server refused the download"
                        log.warning("HTTP %s seg %d: %s", code, seg.index, self.t.filename)
                    return
                elif (not accepted and code is None and self._net_down(e)
                      and not lines.online()):
                    # no internet: not a retry, and not the server's limit -
                    # it waits for the internet (the card says so) and goes on.
                    # While Windows says the PC is online, a name that will not
                    # resolve or a server that will not answer is the site's:
                    # it waited 30 minutes for an internet that was there.
                    if not self._wait_for_net():
                        return
                    net_tries += 1
                    retry_exc, wait_for = e, min(2 ** net_tries, NET_RETRY_MAX)
                else:
                    attempts += 1
                    if attempts > MAX_RETRIES:
                        if not self.t.cancel_requested:
                            self.t.status = T.ERROR
                            # transient (timeout / connection reset) — resumes from disk
                            self.t.error = "Connection lost — Resume to retry"
                            log.error("seg %d of %s gave up after %d retries: %s",
                                      seg.index, self.t.filename, MAX_RETRIES, e)
                        return
                    if code == 429:
                        self._throttle_conns()
                        log.warning("429 rate-limited: %s — halved to %d connections",
                                    self.t.filename, self._max_conns)
                    elif code is None:
                        # connection-level failure (reset/refused/timeout, no HTTP
                        # code): the server or path is rejecting our concurrency —
                        # back off the gate like a 429 so the surviving retries go
                        # out at a rate the server tolerates.
                        self._throttle_conns()
                        log.debug("seg %d conn failure — gate now %d: %s",
                                  seg.index, self._max_conns, e)
                    else:
                        log.debug("seg %d retry %d/%d: %s — %s",
                                  seg.index, attempts, MAX_RETRIES, self.t.filename, e)
                    retry_exc, wait_attempt = e, attempts
            except OSError as e:
                # disk full / file locked: not retryable, surface a useful
                # error with the actual free space + needed space so the user
                # can pick a different drive in Settings and resume.
                if not self.t.cancel_requested:
                    self.t.status = T.ERROR
                    self.t.error = self._format_disk_error(e, temp_path)
                return
            finally:
                # Release the slot BEFORE the retry backoff so other tasks can use
                # it during a Retry-After window. Holding the global semaphore for
                # up to 60 s of sleep would re-create the cross-task starvation the
                # global cap was added to prevent.
                self._release_conn()
                self._leave_line(line)
            if retry_exc is not None:
                self._backoff_sleep(retry_exc, wait_attempt, wait_for)

    @staticmethod
    def _net_down(exc):
        """Whether a failed request says the network is not there: a name
        that will not resolve, a connect timeout, the network or the host
        unreachable. A refused connection is a server's answer, and an error
        once a stream was going (a read timeout, a reset) is retried as ever."""
        if isinstance(exc, requests.exceptions.ConnectTimeout):
            return True
        seen, todo = set(), [exc]
        while todo:
            e = todo.pop()
            if e is None or id(e) in seen or not isinstance(e, BaseException):
                continue
            seen.add(id(e))
            if isinstance(e, ConnectionRefusedError):
                return False
            if isinstance(e, (socket.gaierror, urllib3.exceptions.NameResolutionError)):
                return True
            if isinstance(e, OSError) and (e.errno in _NET_DOWN_ERRNOS
                                           or getattr(e, "winerror", None) in _NET_DOWN_ERRNOS):
                return True
            todo += [getattr(e, "reason", None), e.__cause__, e.__context__]
            todo += [a for a in e.args if isinstance(a, BaseException)]
        return False

    def _wait_for_net(self):
        """True while the download may go on waiting for the internet; False
        once it has waited NET_WAIT (the task is ERROR then)."""
        with self._conn_cv:
            now = time.monotonic()
            if self._net_since is None:
                self._net_since = now
                self.t.net_wait = time.time()
                self.t.log_event("No internet: waiting for it to come back")
                log.info("%s: no internet, waiting", self.t.filename)
            if now - self._net_since < NET_WAIT:
                return True
        if not self.t.cancel_requested:
            self.t.status = T.ERROR
            self.t.error = "No internet for %d minutes — Resume to retry" % (NET_WAIT // 60)
        return False

    def _net_back(self):
        with self._conn_cv:
            if self._net_since is None:
                return
            self._net_since = None
            self.t.net_wait = 0.0
        self.t.log_event("The internet is back")

    @staticmethod
    def _retry_wait(exc, attempt):
        """Seconds to wait before a retry; honors Retry-After on 429 and 503.
        attempt None: a pushed-back range, which waits a moment, or as long
        as Retry-After asks, and leaves the rest to the gate."""
        resp = getattr(exc, "response", None)
        if resp is not None and resp.status_code in (429, 503):
            ra = resp.headers.get("Retry-After", "")
            if ra.isdigit():
                return min(int(ra), 60)
        if attempt is None:
            return PUSHBACK_WAIT
        return min(2 ** attempt, 30)        # 2, 4, 8, 16, 30

    def _backoff_sleep(self, exc, attempt, seconds=None):
        """Sleep in small steps so pause/cancel stays responsive.
        Polling cancel_requested too (not just pause) — otherwise a Cancel
        during a 60s Retry-After window would sit dormant until the sleep
        ended, instead of breaking out within ~200ms."""
        deadline = time.monotonic() + (self._retry_wait(exc, attempt)
                                       if seconds is None else seconds)
        while not self.t.pause_requested and not self.t.cancel_requested:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(0.2, left))

    # ------------------------------------------------------------- run
    def run(self):
        try:
            self._run()
        finally:
            self._close_sessions()

    def _run(self):
        # magnet / .torrent -> aria2c sidecar engine, not an HTTP byte download
        import torrent
        if torrent.is_torrent_task(self.t.url, self.t.filename):
            torrent.TorrentDownloader(self.t).run()
            return

        # media pages (YouTube etc.) and DASH manifests -> yt-dlp; forced via the
        # New Download toggle or auto-detected by host/extension. Not a direct
        # file, so it can't be byte-split.
        import yt_dl
        if yt_dl.is_ytdlp_task(self.t, self._probe_ctype):
            yt_dl.YtDlpDownloader(self.t, segments=self.num_segments).run()
            return

        # a proxy requests cannot use: held, in words (videos above go on -
        # yt-dlp speaks SOCKS itself)
        held = utils.proxy_unusable()
        if held:
            self.t.status = T.ERROR
            self.t.error = held
            return

        # HLS (.m3u8) playlists need segment fetch+concat, not a byte download
        import hls
        if hls.is_hls(self.t.url, self.t.filename, self._probe_ctype):
            hls.HlsDownloader(self.t).run()
            return

        self.t.status = T.DOWNLOADING
        self.t.error = ""
        os.makedirs(os.path.dirname(self.t.save_path) or ".", exist_ok=True)
        temp_path = utils.temp_download_path(self.t)

        try:
            if self.t.segments and self.t.total_size > 0 and not os.path.exists(temp_path):
                # the partial is gone: start over as a new download does, with
                # a look at the server - the validators kept were the old
                # file's, and a later resume's If-Range read "changed" (B8)
                self.t.segments = []
                self.t.downloaded = 0
            if not self.t.segments:
                self._probe()
                self._take_server_name()
                # a web page where the file should be: a video page yt-dlp may
                # know, or an auth-gated host's (Google Drive etc.) login /
                # interstitial page — never write it out as the file. A name
                # ending .html/.htm asked for the page itself.
                ext = os.path.splitext(self.t.save_path)[1].lower()
                if (self._probe_ctype.startswith("text/html") and not self._attachment
                        and ext not in ("", ".html", ".htm")):
                    self._close_probe_resp()
                    self._web_page()
                    return
                self._lines = self._pick_lines()
                self._build_segments()
            else:
                self._lines = self._pick_lines()        # read afresh at each start
                self._resumed = True
        except OSError as e:
            self.t.status = T.ERROR
            self.t.error = str(e)
            return
        self._transfer(temp_path, first=4)

    def run_media(self):
        """Fetch a video page's file in byte ranges.

        self.url is the link yt-dlp found on the page; t.url stays the page and
        t.save_path is the name yt-dlp gave the file. The link is new on every
        run - yt-dlp extracts again, because such links are signed, short-lived
        or tied to this address - so a partial on disk is continued only when
        the server describes the same file: the same size, and the same ETag
        when it gives one. Anything else starts over.

        Returns False, having written nothing, when the link cannot be fetched
        that way - no ranges, no size, a refusal, a web page, no answer - so
        the caller lets yt-dlp fetch it as before. True when it ran: media_done
        says the file is whole, otherwise t.status says how it ended.

        A file that is whole leaves the task Downloading. yt-dlp then runs its
        post-processors on it (a fixup through ffmpeg can take seconds), and
        only after that is it the finished video; YtDlpDownloader marks it
        Completed then. The window reads the status twice a second and on
        Completed moves the file to its category folder and records it. Told
        early, it moved the file from under yt-dlp.
        """
        self._media = True
        try:
            return self._run_media()
        finally:
            self._close_sessions()

    def _run_media(self):
        temp_path = utils.temp_download_path(self.t)
        found = self._probe_range()
        if found is None:
            return False
        size, etag = found
        same = (self.t.segments and os.path.exists(temp_path)
                and size == self.t.total_size
                and (etag == self.t.etag or not (etag and self.t.etag)))
        if self.t.segments and not same:
            self.t.log_event("The server's file is not the one partly on disk — starting over")
            discard_partial(self.t)
        self.t.total_size, self.t.etag = size, etag
        self.t.supports_range = True
        self.t.status = T.DOWNLOADING
        self.t.error = ""
        try:
            os.makedirs(os.path.dirname(self.t.save_path) or ".", exist_ok=True)
            if not self.t.segments:
                self._build_segments()
        except OSError as e:
            self.t.status = T.ERROR
            self.t.error = str(e)
            return True
        # One connection first, then one more for each the server accepts. A
        # CDN that serves only so many answers the extra ones at once, and
        # only a stream already accepted tells that refusal from a dead link
        # (_pushed_back); opened together, the refusals can arrive first.
        self._transfer(temp_path, first=1)
        return True

    def _probe_range(self):
        """(size, etag) when self.url serves its file in byte ranges: the first
        byte comes back as a 206 with the file's total size, and it is not a
        web page. None otherwise, or when nothing answers."""
        try:
            with self._session.get(self.url,
                                   headers={**self._base_headers, "Range": "bytes=0-0"},
                                   stream=True, allow_redirects=True,
                                   timeout=CONNECT_TIMEOUT, verify=utils.VERIFY_TLS,
                                   proxies=utils.PROXIES) as r:
                ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
                total = r.headers.get("Content-Range", "").rpartition("/")[2].strip()
                if (r.status_code != 206 or not total.isdigit() or int(total) <= 0
                        or ctype.startswith("text/html")):
                    log.info("no byte ranges for %s: HTTP %s, %s, Content-Range %r",
                             self.t.filename, r.status_code, ctype or "no type",
                             r.headers.get("Content-Range"))
                    return None
                self._probe_ctype = ctype
                self._link_ok = True
                return int(total), r.headers.get("ETag", "")
        except requests.RequestException as e:
            log.info("no answer for %s: %s", self.t.filename, e)
            return None

    def _transfer(self, temp_path, first):
        """Run the segments to the end: the workers, then the final state."""
        # Connection ramp-up (TCP-style slow start): opening every segment
        # socket at once trips per-IP burst protection on big CDNs (Google's
        # gvt1 resets a 30-connection burst and the whole task dies with
        # "Connection lost"). Start at `first` (4; 1 for a video's link, see
        # _run_media); each stream that connects grows the gate by 1 (up to
        # the real segment count), and 429s/resets halve it — the task
        # self-tunes to what the server tolerates instead of failing.
        # The cap: the connections the setting gives, on each line; never more
        # than parts. Parts cut for two lines and resumed with one stay on one
        # line's count (it was one connection per part).
        n = max(1, len(self.t.segments))
        per_line = parts_for(self.t.total_size, self.num_segments) if self.t.supports_range else 1
        self._conn_cap = min(n, max(1, per_line) * max(1, len(self._lines)))
        self._max_conns = min(first, self._conn_cap)
        if self._lines:
            for name, ip in self._lines:
                s = _make_session(max(8, self._conn_cap), source=ip)
                s.cookies.update(self._session.cookies)
                self._line_sessions[name] = s
            names = ", ".join(name for name, _ in self._lines)
            self.t.log_event(f"Using {len(self._lines)} internet connections: {names}")
            log.info("%s over %d lines: %s", self.t.filename, len(self._lines), names)

        self.t.recompute_downloaded()
        for s in self.t.segments:
            s.saved = s.downloaded      # where this run starts is on disk already
        log.info("HTTP %s: %d segment(s), %d bytes, range=%s",
                 self.t.filename, len(self.t.segments), self.t.total_size,
                 self.t.supports_range)

        # a thread per connection, on the unfinished parts nearest the start;
        # the others wait to be taken (_take_waiting). One per part waited
        # at the gate: a resumed in-order download has ~256 parts.
        if self.t.supports_range:
            todo = sorted((s for s in self.t.segments if not s.complete),
                          key=lambda s: s.start)[:self._conn_cap]
        else:
            todo = list(self.t.segments)
        with self._split_lock:
            self._owned = {s.index for s in todo}
        threads = []
        for i, seg in enumerate(todo):
            th = threading.Thread(target=self._parts, args=(seg,), daemon=True)
            threads.append(th)
            th.start()
            if i < len(todo) - 1:
                time.sleep(STAGGER)

        stop_flush = threading.Event()
        flusher = threading.Thread(target=self._flusher, args=(temp_path, stop_flush),
                                   daemon=True)
        flusher.start()
        self._ordered = self._index_queued = False
        self.t.play_index = None
        try:
            while any(th.is_alive() for th in threads):
                self.t.recompute_downloaded()
                self._measure_parts(time.monotonic())
                self._keep_order(temp_path)
                time.sleep(0.25)
            for th in threads:
                th.join()
        finally:
            stop_flush.set()
            flusher.join()
        self.t.recompute_downloaded()
        self.t.net_wait = 0.0
        if not self.t.cancel_requested:
            self._flush_to_disk(temp_path)
        self.t.line_conns = {}

        # ---- decide final state ----
        if self.t.cancel_requested:
            utils.remove_temp(temp_path)
            self.t.status = T.CANCELLED
            return
        if self.t.status == T.ERROR:
            return
        if self.t.pause_requested:
            self.t.status = T.PAUSED
            return

        if self.t.supports_range:
            all_done = all(s.complete for s in self.t.segments)
        elif self.t.total_size > 0:
            if self.t.downloaded < self.t.total_size:
                self.t.status = T.ERROR
                self.t.error = "the server ended the file early — Restart"
                return
            all_done = True
        else:
            # an empty file is a finished one: it ended "Paused", no reason
            all_done = self.t.downloaded > 0 or self._ended_whole
        if all_done:
            # cross-volume-safe atomic finalize (shared helper); on failure leave
            # temp_path in %TEMP% for a retry and never mark COMPLETED.
            try:
                # room for a second copy only where finishing is a copy: on one
                # drive it is a rename, and the file's own bytes already took
                # the space (an 8 GB file on 10 GB free failed at 100% here)
                if not utils.same_drive(temp_path, self.t.save_path):
                    self._check_disk_space(self.t.save_path, self.t.total_size)
                utils.saved_at(self.t, utils.finalize_download(
                    temp_path, self.t.save_path, free_name=not self._media))
            except OSError as e:
                self.t.status = T.ERROR
                self.t.error = self._format_disk_error(e, self.t.save_path)
                return
            # a sidecar sits beside a file's own URL; a video's signed link
            # has none, and appending to its query only bothers the CDN
            if ((utils.HASH_CHECK or self.t.sha256_expected) and not self._media
                    and self._verify_hash() is False):
                self.t.status = T.ERROR
                self.t.error = "SHA-256 mismatch — the file may be corrupt"
                return
            if self._media:
                self.media_done = True      # Completed is yt-dlp's to say
            else:
                self.t.status = T.COMPLETED
        else:
            self.t.status = T.PAUSED

    def _stopped(self):
        return (self.t.pause_requested or self.t.cancel_requested
                or self.t.status == T.ERROR)

    def _parts(self, seg):
        """A thread's work: its part, then a part none holds, then halves of
        the slowest ones while any part is unfinished. It used to end with
        its part, and the download waited on its slowest part alone."""
        try:
            while not self._stopped():
                self._worker(seg)
                if self._stopped() or not seg.complete or not self.t.supports_range:
                    return
                speed, done, seg = self._rates.get(seg.index, 0), seg, None
                with self._split_lock:
                    self._owned.discard(done.index)
                while seg is None:
                    if self._stopped() or all(s.complete for s in list(self.t.segments)):
                        return
                    seg = self._next_part(speed)
                    if seg is None:
                        time.sleep(0.25)
        finally:
            if seg is not None:
                with self._split_lock:
                    self._owned.discard(seg.index)

    def _next_part(self, speed):
        """In order, the front's tail when the front is slower to finish
        than a new block would be at this thread's speed; else a part none
        holds; else the end of the slowest part (_steal)."""
        if getattr(self.t, "in_order", False) and speed > 0:
            todo = [s for s in list(self.t.segments) if not s.complete]
            front = min(todo, key=lambda s: s.start) if todo else None
            rate = self._rates.get(front.index, 0) if front is not None else 0
            if front is not None and rate > 0 and front.index in self._owned:
                left = front.end - (front.start + front.downloaded) + 1
                if left / rate > max(MIN_SPLIT_SECONDS, self._block / speed):
                    new = self._steal(speed, part=front)
                    if new is not None:
                        return new
        return self._take_waiting() or self._steal(speed)

    def _take_waiting(self):
        """An unfinished part no thread holds: one marked first (the MP4
        index), else the one nearest the file's start. In order, only its
        next block; the rest waits as a part of its own, added to the list
        before this one is cut short (as _steal)."""
        with self._split_lock:
            free = [s for s in self.t.segments
                    if not s.complete and s.index not in self._owned]
            if not free:
                return None
            first = [s for s in free if s.index in self._first]
            seg = min(first or free, key=lambda s: s.start)
            if getattr(self.t, "in_order", False):
                pos = seg.start + seg.downloaded
                b = self._block
                self._block = min(block_size(self.t.total_size), 2 * b)
                if seg.end - pos + 1 > b + MIN_SPLIT:
                    new = T.Segment(max(s.index for s in self.t.segments) + 1, pos + b, seg.end)
                    new.saved = 0
                    self.t.segments.append(new)
                    if seg.index in self._first:
                        self._first.add(new.index)
                    seg.end = pos + b - 1
            self._owned.add(seg.index)
            return seg

    def _keep_order(self, temp_path):
        """From the monitor loop: in order from the moment it is switched on
        (a resumed one may hold big parts too), and an MP4's end index taken
        before anything else."""
        on = bool(getattr(self.t, "in_order", False)) and self.t.supports_range
        if not on:
            self._ordered = False
        elif not self._ordered:
            self._recut_for_order()
            self._ordered = True
        if self.t.play_index is None:
            self._check_index(temp_path)
        if on and self.t.play_index and not self._index_queued:
            self._prioritise(*self.t.play_index)
            self._index_queued = True

    def _recut_for_order(self):
        """Cut every part a thread holds a block past where it has got to; the
        rest of each waits to be taken from the front (_take_waiting). The
        block is the run's next one, small at first: a block_size() kept every
        connection on its far part for 8 MiB more of a 2 GiB file."""
        b = self._block
        with self._split_lock:
            for s in list(self.t.segments):
                pos = s.start + s.downloaded
                if s.complete or s.index not in self._owned or s.end - pos + 1 <= b + MIN_SPLIT:
                    continue
                new = T.Segment(max(x.index for x in self.t.segments) + 1, pos + b, s.end)
                new.saved = 0
                self.t.segments.append(new)          # before the cut, as _steal
                s.end = pos + b - 1

    def _check_index(self, temp_path):
        """Once the file's first INDEX_HEAD bytes are in: where an MP4 keeps
        its index (task.play_index; False for any other name)."""
        total = self.t.total_size
        need = min(INDEX_HEAD, total) if total > 0 else INDEX_HEAD
        if self.t.front() < need:
            return
        ext = os.path.splitext(self.t.save_path or self.t.filename or "")[1].lower()
        if ext not in MP4_EXTS or total <= 0:
            self.t.play_index = False
            return
        try:
            with open(temp_path, "rb") as f:
                head = f.read(need)
        except OSError:
            return
        self.t.play_index = mp4_index_range(head, total) or False

    def _prioritise(self, start, end):
        """The bytes from `start` on become parts taken before any other
        (_first): cut out of a part none holds at `start`, out of a held one
        past where it has got to (a streaming one FRONT_SPLIT past)."""
        with self._split_lock:
            for s in list(self.t.segments):
                pos = s.start + s.downloaded
                if s.complete or s.end < start:
                    continue
                if s.index in self._owned:
                    if pos >= start:
                        continue                    # already fetching them
                    cut = max(start, pos + FRONT_SPLIT) if s.index in self._live_parts else start
                elif pos >= start:
                    self._first.add(s.index)
                    continue
                else:
                    cut = start
                if cut > s.end:
                    continue
                new = T.Segment(max(x.index for x in self.t.segments) + 1, cut, s.end)
                new.saved = 0
                self.t.segments.append(new)
                self._first.add(new.index)
                s.end = cut - 1

    def _measure_parts(self, now):
        """Each streaming part's speed (bytes/s, smoothed), for _steal."""
        for s in list(self.t.segments):
            last = self._rate_seen.get(s.index)
            self._rate_seen[s.index] = (s.downloaded, now)
            if s.index not in self._live_parts or last is None or now <= last[1]:
                continue
            got = max(0.0, (s.downloaded - last[0]) / (now - last[1]))
            was = self._rates.get(s.index)
            self._rates[s.index] = got if was is None else 0.7 * was + 0.3 * got

    def _steal(self, speed=0, part=None):
        """The end of the streaming part with the most time left, as a new
        part (or None). `speed`: what this thread's last part ran at; the cut
        is made where both would finish together (half when it is not known).
        A crawling connection's part has the most time left, so it is the
        first split, and split again. Nothing while a part
        waits to start: a server's limit or a line keeps it at the gate, and
        the slot this thread let go of is its. The new part goes into the
        list before the old one is cut short, so a list saved in between
        holds a range twice (fetched twice), never not at all; the cut is at
        least MIN_SPLIT past where the part has got to, so a chunk being
        written cannot cross it (_worker reads seg.end at every chunk)."""
        with self._split_lock:
            segs = list(self.t.segments)
            # a part a thread holds and that is not streaming waits at the gate
            if any(not s.complete and s.index in self._owned and s.index not in self._live_parts
                   for s in segs):
                return None
            margin = MIN_SPLIT if part is None else FRONT_SPLIT
            best, most = None, MIN_SPLIT_SECONDS
            for s in (segs if part is None else [part]):
                left = s.end - (s.start + s.downloaded) + 1
                rate = self._rates.get(s.index, 0)
                if s.index not in self._live_parts or left < 2 * margin or rate <= 0:
                    continue
                if part is not None or left / rate > most:
                    best, most = s, left / rate
            if best is None:
                return None
            pos = best.start + best.downloaded
            left = best.end - pos + 1
            rate = self._rates[best.index]
            keep = int(left * rate / (rate + speed)) if speed > 0 else left // 2
            keep = min(max(margin, keep), left - margin)
            cut = pos + keep
            new = T.Segment(max(s.index for s in segs) + 1, cut, best.end)
            new.saved = 0
            self.t.segments.append(new)
            self._owned.add(new.index)
            best.end = cut - 1
            log.debug("%s: part %d split at %d for part %d", self.t.filename,
                      best.index, cut, new.index)
            return new

    def _flusher(self, path, stop):
        """_flush_to_disk every FLUSH_EVERY, on a thread of its own: on a hard
        disk one force took up to 5 s (a 64 MiB/s download, 2026-12-17), and
        the monitor waiting in it left the card's progress and speed standing
        still. The download itself was not slowed."""
        while not stop.wait(FLUSH_EVERY):
            self._flush_to_disk(path)

    def _flush_to_disk(self, path):
        """Force the file to disk, then let each part save as far as it had
        got before that (task.Segment.saved). Its chunks are flushed to
        Windows as they come, not to the disk: after a power cut the list
        claimed bytes that were never written, and the sparse file read them
        as zeros - "Completed" with holes. A one-stream download starts over
        anyway."""
        if not self.t.supports_range or not os.path.exists(path):
            return
        got = [(s, s.downloaded) for s in list(self.t.segments)]
        began = time.monotonic()
        try:
            # one handle forces the file's cached data, whichever handle wrote it
            with open(path, "r+b") as f:
                os.fsync(f.fileno())
        except OSError as e:
            log.warning("could not force %s to disk: %s", self.t.filename, e)
            return
        took = time.monotonic() - began
        if took > 1:
            log.info("forcing %s to disk took %.1f s", self.t.filename, took)
        for s, n in got:
            s.saved = n

    def _fetch_expected_hash(self):
        """Look for a <file>.sha256 / .sha256sum sidecar; return the 64-hex digest
        or None if absent/unreachable.

        The suffix goes on the link's path, before its query: on the end of
        download.php?id=5 it asked for "?id=5.sha256", which a site reads as
        id=5 - the file itself, read whole into memory (2026-11-04). And only
        the start of the answer is read: a checksum file is a line
        (checksum_in says which)."""
        parts = urllib.parse.urlsplit(self.url)
        for suffix in (".sha256", ".sha256sum"):
            link = urllib.parse.urlunsplit(parts._replace(path=parts.path + suffix,
                                                          fragment=""))
            try:
                with self._session.get(link, headers=self._base_headers, stream=True,
                                       timeout=10, verify=utils.VERIFY_TLS,
                                       proxies=utils.PROXIES) as r:
                    if r.status_code != 200:
                        continue
                    head = r.raw.read(SIDECAR_MAX, decode_content=True) or b""
                # utf-8-sig: a byte order mark at its start is not the line's
                found = checksum_in(head.decode("utf-8-sig", "replace"),
                                    (urllib.parse.unquote(parts.path.rsplit("/", 1)[-1]),
                                     self.t.filename))
                if found:
                    return found
            except (requests.RequestException, urllib3.exceptions.HTTPError, OSError):
                pass
        return None

    def _verify_hash(self, always_digest=False):
        """Verify the finished file's SHA-256 against what the server's
        metalink said (task.sha256_expected), else a sidecar's digest.
        Returns True (match), False (mismatch), or None (no sidecar / unreadable).
        The computed digest is stored on the task (task.sha256) for the drawer's Integrity
        section. `always_digest=True` (Force Recheck) hashes the file even when
        no sidecar exists, so the user still gets a digest to compare by hand;
        the normal completion path skips that cost when there is nothing to
        compare against."""
        import hashlib
        expected = self.t.sha256_expected or self._fetch_expected_hash()
        if not expected and not always_digest:
            self.t.hash_status = "nohash"
            return None
        h = hashlib.sha256()
        t = self.t
        # the card says how far it has read (task.verifying): on a hard disk
        # 4 GB took near a minute at 100%, saying nothing
        t.verified_bytes = t.verified_pct = 0
        buf = bytearray(HASH_CHUNK)
        view = memoryview(buf)
        try:
            with open(t.save_path, "rb", buffering=0) as f:
                t.verified_of = os.fstat(f.fileno()).st_size
                t.verifying = True
                while True:
                    n = f.readinto(buf)
                    if not n:
                        break
                    if t.cancel_requested:
                        return None
                    h.update(view[:n])
                    t.verified_bytes += n
                    t.verified_pct = t.verified_bytes * 100 // max(1, t.verified_of)
        except OSError:
            t.hash_status = "nohash"
            return None
        finally:
            t.verifying = False
        self.t.sha256 = h.hexdigest().lower()
        if not expected:
            self.t.hash_status = "nohash"
            return None
        ok = self.t.sha256 == expected.lower()
        self.t.hash_status = "ok" if ok else "fail"
        return ok
