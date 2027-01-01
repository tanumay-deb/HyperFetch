"""Shared helpers: download dir, filename derivation, unique paths, app data,
plus security primitives (pairing token, TLS-verify flag, sensitive-header strip)."""
import os
import re
import sys
import json
import logging
import secrets
import tempfile
import threading
import urllib.parse

# Default request headers shared by the HTTP downloader, HLS grabber, and probe.
DEFAULT_HEADERS = {"User-Agent": "Mozilla/5.0 (HyperFetch)"}


def resource_path(*parts, root=None):
    """Locate a bundled resource across dev, a PyInstaller build, and a
    pip/pipx install. Checks, in order: the PyInstaller bundle (``_MEIPASS``),
    the dev repo root, and the install data dir
    (``<sys.prefix>/share/hyperfetch`` — where pip puts our data-files)."""
    candidates = []
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        candidates.append(mei)
    dev_root = root if root is not None else os.path.dirname(os.path.abspath(__file__))
    candidates.append(dev_root)
    candidates.append(os.path.join(sys.prefix, "share", "hyperfetch"))
    for base in candidates:
        p = os.path.join(base, *parts)
        if os.path.exists(p):
            return p
    return os.path.join(dev_root, *parts)



def temp_dir():
    """The folder this installation keeps its in-progress temp files in: one
    for each app-data folder, inside the system temp folder.

    They were straight in the temp folder, where every HyperFetch on the
    machine kept its own - the desktop app, the server beside it, a second
    window started with another app-data folder - and each took the others'
    for leftovers of its own (sweep_orphan_temps). Whose a temp file is, is
    now told by where it is."""
    return _temp_dir_in(INCOMPLETE_DIR or tempfile.gettempdir())


def _temp_dir_in(base, store=None):
    """This installation's own folder inside `base` (see temp_dir). Also in a
    folder the user picked (INCOMPLETE_DIR, Settings -> General): two
    installations pointed at one folder must not sweep each other's files.
    `store`: whose folder - the Store copy's or not; None = this one's."""
    import zlib
    home = os.path.normcase(os.path.abspath(app_data_dir()))
    if store_package() if store is None else store:
        # the Store copy names the same app-data path as the GitHub copy (its
        # reads go through to that folder) and %TEMP% is not virtualized:
        # one shared folder, and each swept the other's partials
        home += "|store"
    tag = zlib.crc32(home.encode("utf-8", "surrogatepass")) & 0xFFFFFFFF
    return os.path.join(base, "HyperFetch-%08x" % tag)


def leave_shared_temp(rows):
    """The Store copy's partials from before it had a temp folder of its own
    (2.8.14 used the GitHub copy's): moved into its own, where the GitHub
    copy's start-up sweep cannot take them, and each saved row pointed there.
    Called on the saved rows before any download runs; a rename, one drive."""
    if not store_package():
        return
    for base in {tempfile.gettempdir(), INCOMPLETE_DIR} - {""}:
        shared, own = _temp_dir_in(base, store=False), _temp_dir_in(base)
        for row in rows:
            p = row.get("temp_path") if isinstance(row, dict) else ""
            if not p or os.path.normcase(os.path.dirname(p)) != os.path.normcase(shared):
                continue
            dst = os.path.join(own, os.path.basename(p))
            try:
                os.makedirs(own, exist_ok=True)
                os.rename(p, dst)       # never over a file already there
            except OSError:
                continue                # gone, or in use: left where it is
            row["temp_path"] = dst


def existing_temp_path(task):
    """Where `task`'s `.hfdownload` file is on disk right now, or ""."""
    task_id = getattr(task, "id", task)
    name = f"{task_id}.hfdownload"
    old = os.path.join(tempfile.gettempdir(), name)
    remembered = getattr(task, "temp_path", "") or ""
    dest_dir = os.path.dirname(os.path.abspath(getattr(task, "save_path", "") or "")) \
        if getattr(task, "save_path", "") else ""
    beside = os.path.join(_temp_dir_in(dest_dir), name) if dest_dir else ""
    for where in (remembered, old, os.path.join(_temp_dir_in(tempfile.gettempdir()), name),
                  os.path.join(temp_dir(), name), beside):
        if where and os.path.exists(where):
            return where
    return ""


def temp_path_for(task, dest_dir):
    """Where a new `.hfdownload` file for `task` destined for `dest_dir` goes."""
    task_id = getattr(task, "id", task)
    name = f"{task_id}.hfdownload"
    old = os.path.join(tempfile.gettempdir(), name)
    dest_dir = os.path.abspath(dest_dir) if dest_dir else ""
    beside = os.path.join(_temp_dir_in(dest_dir), name) if dest_dir else ""
    folder = temp_dir()
    if beside and not INCOMPLETE_DIR and not same_drive(folder, dest_dir):
        try:
            os.makedirs(os.path.dirname(beside), exist_ok=True)
            _hide(os.path.dirname(beside))
            return beside
        except OSError:
            pass                    # cannot write there: the temp folder, as before
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return old                  # no folder of our own: where they always were
    return os.path.join(folder, name)


def temp_download_path(task):
    """The in-progress ``.hfdownload`` temp file for a task (one place defines the
    convention; downloader + HLS both use it). `task` is a DownloadTask, or
    only its id.

    A download whose file is already somewhere goes on from there: straight
    in the temp folder (before temp_dir), in the temp folder's own one, in the
    unfinished-downloads folder, or where it was put last (``task.temp_path``,
    saved - a paused download moved to another drive still has its bytes on
    the first). A new one goes in temp_dir, unless that is on another drive
    than the destination and no unfinished-downloads folder was picked: then
    in a hidden folder of our own beside the destination, so finishing is a
    rename and not a copy of the whole file (asked 2026-10-30)."""
    where = existing_temp_path(task)
    if where:
        return _remember(task, where)
    dest_dir = os.path.dirname(os.path.abspath(getattr(task, "save_path", "") or "")) \
        if getattr(task, "save_path", "") else ""
    return _remember(task, temp_path_for(task, dest_dir))


def _remember(task, path):
    if hasattr(task, "temp_path"):
        task.temp_path = path
    return path


def same_drive(a, b):
    """Whether two folders are on one volume (a move between them is a rename).
    Asked of the nearest folder that exists; unknown counts as the same, so
    nothing changes where it cannot be told."""
    def dev(p):
        p = os.path.abspath(p)
        while p and not os.path.exists(p):
            up = os.path.dirname(p)
            if up == p:
                return None
            p = up
        try:
            return os.stat(p).st_dev
        except OSError:
            return None
    da, db = dev(a), dev(b)
    return da is None or db is None or da == db


def _hide(folder):
    """Hidden in Explorer, as a download's own working folder should be."""
    if sys.platform == "win32":
        try:
            import ctypes
            FILE_ATTRIBUTE_HIDDEN = 0x2
            attrs = ctypes.windll.kernel32.GetFileAttributesW(folder)
            if attrs != -1 and not attrs & FILE_ATTRIBUTE_HIDDEN:
                ctypes.windll.kernel32.SetFileAttributesW(folder, attrs | FILE_ATTRIBUTE_HIDDEN)
        except Exception:
            pass


def remove_temp(temp_path):
    """Remove a download's temp file, and its hidden folder once empty."""
    if not temp_path:
        return
    try:
        os.remove(temp_path)
    except OSError:
        pass
    drop_empty_temp_home(temp_path)


def drop_empty_temp_home(temp_path):
    """Remove the hidden folder beside a destination once its last temp file
    is gone (temp_download_path); any other folder is left alone."""
    folder = os.path.dirname(temp_path)
    if not os.path.basename(folder).startswith("HyperFetch-"):
        return
    if os.path.normcase(folder) in {os.path.normcase(temp_dir()),
                                    os.path.normcase(_temp_dir_in(tempfile.gettempdir()))}:
        return
    try:
        os.rmdir(folder)            # only when empty
    except OSError:
        pass


# What a crash left behind is removed once nobody has written it for this long.
ORPHAN_AGE = 24 * 60 * 60


def sweep_orphan_temps(known_ids, now=None):
    """Remove the temp files in this installation's own folder (temp_dir) that
    belong to no download in `known_ids` and that nobody has written for
    ORPHAN_AGE: what a crash left behind. Returns the paths removed.

    Only there, and only old ones. The window used to remove, as it started,
    every ``*.hfdownload`` in the temp folder that its own list did not name.
    Another HyperFetch's files are not in that list: the server's beside the
    desktop app, or the first app's when a second window is started with an
    app-data folder of its own. A file being written cannot be deleted on
    Windows - but one not being written can: every paused download's partial,
    and a finished one in the seconds it is copied to another drive. That
    last cost a 2 GB download on 2026-10-09 (finalize_download). A file
    straight in the temp folder, where they all were, is nobody's to remove:
    whose it is cannot be told.
    """
    import glob
    import time
    now = time.time() if now is None else now
    removed = []
    # shortcut: the hidden folders beside destinations are not swept - a
    # cancel or remove takes its file along (QueueManager.cancel_task), so
    # only a crash between the two leaves one; sweep the saved paths if seen.
    homes = {temp_dir(), _temp_dir_in(tempfile.gettempdir())}   # ours, picked or not
    for path in [p for h in homes
                 for p in glob.glob(os.path.join(glob.escape(h), "*.hfdownload"))]:
        tid = os.path.basename(path)[:-len(".hfdownload")]
        try:
            if tid in known_ids or now - os.path.getmtime(path) < ORPHAN_AGE:
                continue
            os.remove(path)
            removed.append(path)
        except OSError:
            pass                    # in use after all, or gone already
    return removed


_FSCTL_SET_SPARSE = 0x000900C4


def _set_sparse(f, on):
    """Mark an open file sparse, or ordinary again. True when Windows did it.
    FAT and exFAT have no sparse files; nothing but Windows needs asking."""
    if sys.platform != "win32":
        return False
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k32.DeviceIoControl.restype = wintypes.BOOL
    flag = ctypes.c_ubyte(1 if on else 0)           # FILE_SET_SPARSE_BUFFER
    returned = wintypes.DWORD(0)
    return bool(k32.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), _FSCTL_SET_SPARSE,
                                    ctypes.byref(flag), 1, None, 0,
                                    ctypes.byref(returned), None))


def _make_sparse(f):
    return _set_sparse(f, True)


def _set_length(f, size):
    """Give an open file its length without writing it (SetEndOfFile). True
    when Windows did it."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                     ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    k32.SetFilePointerEx.restype = wintypes.BOOL
    k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
    k32.SetEndOfFile.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(f.fileno())
    return bool(k32.SetFilePointerEx(handle, size, None, 0) and k32.SetEndOfFile(handle))


def allocate_file(path, size):
    """Create `path`, `size` bytes long and empty, without writing those bytes.

    The engine makes its temp file the full size first, so every connection
    can write at its own offset. truncate() did that, and on Windows it
    extends a file by WRITING zeros, four kilobytes at a time: a 64 GiB
    download stood at 0 bytes for more than 44 seconds on an NVMe drive
    (measured 2026-10-05), writing what it was about to write again.

    On NTFS the file is made sparse and then given its length: a part nobody
    has written is not stored. Sparse, and not only long - with the length set
    alone, NTFS zero-fills everything up to the first write of the LAST
    connection, which is the same wait a moment later. Where the disk cannot
    leave gaps (FAT, exFAT) the file is made the old way. Elsewhere truncate()
    leaves a hole without being asked.
    """
    with open(path, "wb") as f:
        if size <= 0:
            return
        if sys.platform == "win32" and _make_sparse(f) and _set_length(f, size):
            return
        f.truncate(size)


def unsparse(path):
    """Make a finished file an ordinary one again. The sparse flag is for the
    temp file while it has gaps; it has none left, and a rename would carry
    the flag onto the user's file. Best effort: a file still flagged is whole
    all the same."""
    if sys.platform != "win32":
        return
    try:
        with open(path, "r+b") as f:
            _set_sparse(f, False)
    except OSError:
        pass


def tree_size(path):
    """Bytes in a file, or in every file under a folder."""
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(d, f))
               for d, _, files in os.walk(path) for f in files)


class MoveCancelled(Exception):
    """"Cancel move": what was copied is gone, the source stays where it was."""


def move_progress(task, base=0):
    """A progress callback for move_with_progress: keeps task.move_done (the
    card's "Moving… n%") and stops the copy once task.move_cancel is set."""
    def tell(n):
        if getattr(task, "move_cancel", False):
            raise MoveCancelled("Move cancelled")
        task.move_done = base + n
    return tell


def move_with_progress(src, dst, progress=lambda n: None, chunk=4 * 1024 * 1024):
    """Move a file or folder to `dst` (which must not exist), calling
    progress(bytes moved so far) as it goes. On one drive it is a rename. To
    another it is a copy, and the source is removed only once all of it is
    across: on any failure what was copied goes and the source stays."""
    import errno
    import shutil
    try:
        with _finish_lock:
            # Windows' rename refuses a name that is taken; POSIX's replaces
            # it, so "Move to…" on Linux overwrote a file of the same name
            # (sweep 4, 2026-11-25). Asked under the lock finishes take it in.
            if os.path.lexists(dst):
                raise FileExistsError("%s is already in %s"
                                      % (os.path.basename(dst), os.path.dirname(dst) or "."))
            os.rename(src, dst)
        try:
            progress(tree_size(dst))
        except MoveCancelled:
            pass                        # a rename is done in one step: nothing to undo
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != errno.EXDEV:
            raise                       # not "another drive": say so as it is
    moved = 0

    def copy_file(a, b):
        nonlocal moved
        with open(a, "rb") as fa, open(b, "wb") as fb:
            while True:
                block = fa.read(chunk)
                if not block:
                    break
                fb.write(block)
                moved += len(block)
                progress(moved)
        shutil.copystat(a, b)
        _copy_mark(a, b)

    # its own staging name: two moves of one name into one folder wrote one
    # file between them
    staged = "%s.%s.hfmove" % (dst, secrets.token_hex(4))
    if os.path.isfile(src):
        try:
            copy_file(src, staged)
            _take_name(staged, dst)
        except BaseException:
            try:
                os.remove(staged)
            except OSError:
                pass
            raise
        _drop_moved(src)
        return
    try:
        for d, _, files in os.walk(src):
            to = os.path.join(staged, os.path.relpath(d, src))
            os.makedirs(to, exist_ok=True)
            for f in files:
                copy_file(os.path.join(d, f), os.path.join(to, f))
        _take_name(staged, dst)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    _drop_moved(src)


def _take_name(staged, dst):
    """Put a whole copy at dst, never over what is there by now: a download
    of that name can finish there while a move copies (finalize_download
    takes its name under the same lock)."""
    with _finish_lock:
        if os.path.exists(dst):
            raise FileExistsError("%s is already in %s"
                                  % (os.path.basename(dst), os.path.dirname(dst) or "."))
        os.replace(staged, dst)


def _drop_moved(src):
    """Remove what was moved once its copy is whole. A file another program
    holds stays where it was - two copies, nothing lost - and is logged."""
    import shutil
    try:
        if os.path.isdir(src):
            shutil.rmtree(src)
        else:
            os.remove(src)
    except OSError as e:
        logging.getLogger("hyperfetch.utils").warning(
            "moved, but the old copy could not all be removed: %s", e)


_finish_lock = threading.Lock()


def finalize_download(temp_path, dest_path, free_name=True):
    """Atomically move a finished temp file to its destination, cross-volume safe.

    The temp lives in %TEMP% (often a different volume than the destination), so
    we stage into a sibling ``.hfmove`` in the DEST dir first (a plain
    ``shutil.move`` there is a same-dir rename) then ``os.replace`` it onto the
    final path (atomic same-volume swap). On failure the staging file is cleaned
    up and the OSError re-raised, so the caller can set the task error and leave
    the temp in place for a retry. Shared by the byte downloader and the HLS
    grabber.

    A copy that is whole is kept when the move then fails for want of its
    source. Across drives a move is a copy and then a remove; Windows copies
    with the source open for others to delete (Python 3.12 on), so another
    program's delete of the temp file succeeds meanwhile, the copy finishes,
    and the remove fails with WinError 2. Measured: 1.5 GB from C: to D:,
    removed 0.17 s into the move - the copy at the other end was whole. It
    was thrown away as a failed move all the same, and the download said
    "disk error" at 100% (2026-10-09; sweep_orphan_temps has who removed it).

    Never over another file: a name taken by the time it finishes - two
    downloads of one name, both named while neither was on disk - gets a free
    one (unique_path). Returns the path it was saved at. `free_name=False`
    for a video's part: yt-dlp named it, goes on to merge it by that name,
    and keeps its own rules for a file that is there."""
    import shutil
    if free_name and len(os.path.abspath(dest_path)) > 232:
        d = os.path.dirname(dest_path) or "."
        budget = max(24, 232 - len(os.path.abspath(d)))
        dest_path = os.path.join(d, safe_filename(os.path.basename(dest_path), max_len=min(200, budget)))
    # its own staging name: two downloads of one name may finish together
    staged = "%s.%s.hfmove" % (dest_path, os.path.splitext(os.path.basename(temp_path))[0][:12])
    unsparse(temp_path)
    try:
        size = os.path.getsize(temp_path)
    except OSError:
        size = -1                   # not there: the move says so below
    try:
        try:
            shutil.move(temp_path, staged)
        except OSError:
            whole = (size >= 0 and not os.path.exists(temp_path)
                     and os.path.isfile(staged) and os.path.getsize(staged) == size)
            if not whole:
                raise
            logging.getLogger("hyperfetch.downloader").warning(
                "the temp file %s went while it was being moved; the copy is whole "
                "and is kept", os.path.basename(temp_path))
        with _finish_lock:      # choose and take the name as one step
            if free_name and os.path.exists(dest_path):
                dest_path = unique_path(os.path.dirname(dest_path) or ".",
                                        os.path.basename(dest_path))
            os.replace(staged, dest_path)
        drop_empty_temp_home(temp_path)
        return dest_path
    except OSError:
        try:
            if os.path.exists(staged):
                if (not os.path.exists(temp_path) and size >= 0
                        and os.path.getsize(staged) == size):
                    # the only copy, whole: back where a retry looks (B10 -
                    # it was deleted, and Resume started from nothing)
                    shutil.move(staged, temp_path)
                else:
                    os.remove(staged)
        except OSError:
            logging.getLogger("hyperfetch.downloader").warning(
                "could not put %s back after a failed finish", os.path.basename(staged))
        raise

def saved_at(task, path):
    """Point the task at where finalize_download put it (another name if its
    own was taken)."""
    if path and path != task.save_path:
        task.log_event(f"Saved as {os.path.basename(path)}: "
                       f"{os.path.basename(task.save_path)} was taken")
        task.save_path, task.filename = path, os.path.basename(path)

# Global TLS-verification flag. Default ON (secure). The GUI may flip it from
# the saved setting; downloader/hls/probe read it for every request.
VERIFY_TLS = True

# Network / advanced settings wired from the GUI (Settings). Defaults = inactive.
PROXIES = None            # requests proxies: None=auto/env, {}=force-direct, {...}=custom
PROXY_TORRENTS = True     # torrents (aria2) use PROXIES too; the users server turns
                          # this off, since its torrents run direct by design


def _requests_speak_socks():
    """Whether requests can use a SOCKS proxy here: only with PySocks,
    which the build does not carry."""
    import importlib.util
    return importlib.util.find_spec("socks") is not None


def odd_proxy_scheme():
    """The scheme of the proxy Settings holds when it is not an http(s)
    one ("socks5"), else "": the kind neither requests (without PySocks)
    nor aria2 can use."""
    url = (PROXIES or {}).get("https") or (PROXIES or {}).get("http") or ""
    if "://" not in url or url.lower().startswith(("http://", "https://")):
        return ""
    return url.split("://", 1)[0]


# How a download held for the proxy says so (proxy_unusable, torrent.proxy_refused):
# put right in Settings, it goes back in line (SettingsMixin._release_proxy_holds).
PROXY_HOLD = "Settings has a proxy HyperFetch cannot use"


def proxy_unusable():
    """Why the proxy Settings holds cannot carry this app's own downloads
    (the HTTP and stream engines, which use requests), or "": a socks5://
    one saved before Settings refused them, with no SOCKS support at hand.
    Every such download failed as "Connection lost - Resume to retry", the
    real error ("Missing dependencies for SOCKS support") only in the log
    (2026-11-11). It is held instead, and says why. yt-dlp speaks SOCKS
    itself, so videos still go; torrents: torrent.proxy_refused."""
    scheme = odd_proxy_scheme()
    if not scheme or _requests_speak_socks():
        return ""
    return PROXY_HOLD + (
        " for this download (%s://…), so it is not started: it would fail or go "
        "around the proxy. Set an http:// proxy under Settings → Network → Proxy "
        "Settings, or clear it." % scheme)
MAX_CONNECTIONS = 0       # global ceiling on per-download segments (0 = unlimited)
LINES_OFF = None          # one download over several internet connections (lines.py): None = off;
                          # else the lines the user unticked - every other line there is used
LISTEN_PORT = 0           # torrent listen port (0 = aria2 default)
DISK_CACHE = True         # aria2 --disk-cache on/off
PREALLOCATE = False       # aria2 file pre-allocation
HASH_CHECK = False        # verify SHA-256 against a <url>.sha256 sidecar on finish
HLS_TO_MP4 = False        # rewrite a finished HLS video as an ordinary MP4 (hls.remux)
INCOMPLETE_DIR = ""       # unfinished downloads are kept here ("" = the system temp folder)
SPEED_IN_BYTES = False    # speed readout units: False = bits (Kb/s), True = bytes (KB/s)
# Torrent engine: False = one aria2c subprocess per task (legacy, stable),
# True = one shared aria2 daemon driven over JSON-RPC. The daemon gives every
# torrent one warm DHT table and one forwardable listen port; the legacy engine
# gives each its own cold table and they collide on the port. Default off until
# the RPC path has proven itself on real downloads.
# (the shared aria2 daemon is now the only torrent engine; the old
#  per-torrent-process engine and its TORRENT_RPC switch were removed)
# The queue's own concurrency limit, mirrored here so the aria2 daemon can size
# its internal queue to match. aria2 must never be the narrower of the two, or
# it silently holds downloads the app has already decided to run.
MAX_CONCURRENT_DOWNLOADS = 3
# Breathing room left on the volume after a download: filling a disk to the last
# byte breaks far more than the download.
DISK_SLACK = 64 << 20
# Seeding. Off by default (the app has always stopped dead on completion), but
# a ratio-zero client is unwelcome on private trackers and gives nothing back to
# the swarms it takes from.
SEED_ENABLED = False
SEED_RATIO = 1.0          # share ratio to stop at (0 = no ratio limit)
SEED_MINUTES = 0          # also stop after this long (0 = no time limit)
# Fetch the start and end of each file first, so a part-downloaded video plays
# and seeks instead of having to finish first.
TORRENT_PREVIEW = False
# Upload ceiling in bytes/sec across all torrents (0 = unlimited). Matters most
# once seeding is on: home connections are asymmetric, so an uncapped upload
# saturates the upstream and takes the DOWNLOAD down with it — TCP ACKs for the
# incoming data have to fit in the same starved pipe.
MAX_UPLOAD_BPS = 0


def disk_shortfall(path, needed):
    """How many bytes ``path``'s volume is short of holding ``needed``.

    0 means it fits — or that the volume could not be queried, in which case the
    write is left to find out for itself rather than blocking on a guess.
    """
    import shutil
    if needed <= 0:
        return 0
    probe = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        return 0
    return max(0, needed + DISK_SLACK - free)


def format_disk_error(exc, path):
    """Turn a write OSError into something actionable: for ENOSPC, name the
    drive and its free space, and tell the user to free space there or
    Move to… another drive and Resume."""
    import errno
    import shutil
    if getattr(exc, "errno", None) == errno.ENOSPC:
        folder = os.path.dirname(os.path.abspath(path or ".")) or "."
        drive = os.path.splitdrive(folder)[0] or folder
        where = f" ({drive})" if drive else ""
        try:
            free = shutil.disk_usage(folder).free
            return (f"disk full{where} — {free >> 20} MiB free; "
                    "free space there, or Move to… another drive and Resume.")
        except OSError:
            return (f"disk full{where} — "
                    "free space there, or Move to… another drive and Resume.")
    return f"disk error: {exc}"

BADGE_CORNER = "top-right"  # extension's on-page download-button corner (served via /ping)

# Per-host download rules (Settings -> Network). {host: {"segments": int,
# "ytdlp": bool}} — override the segment count or force the yt-dlp engine for
# specific hosts (some servers throttle or reject many parallel connections).
HOST_RULES = {}


def rule_host(text):
    """A host as a per-host rule keys it, and as a link names it: lowercase,
    no scheme, user, port, path, query, "*." or trailing dot, an IPv6 address
    without its brackets, an international name in its ASCII (xn--) form.
    The dialog kept "*.example.com" or "x.com?a=1" as typed - rules that
    never match - and "[::1]:8080" as "[", which every IPv6 link's host read
    as too (2026-11-12). "" when there is no host."""
    h = (text or "").strip().lower()
    if "//" in h:
        h = h.split("//", 1)[1]
    h = re.split(r"[/?#]", h, 1)[0].rsplit("@", 1)[-1]
    if h.startswith("["):
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]              # a port; more colons: an IPv6 address
    h = h.lstrip("*.").rstrip(".")
    try:
        return h.encode("idna").decode("ascii")
    except UnicodeError:
        return h                            # not a name IDNA takes: as it is


def host_rule(url):
    """The per-host rule for a URL's host (matches the exact host or a parent
    domain, e.g. a rule for 'example.com' also covers 'cdn.example.com'); {} if
    none. Of several that match, the longest host's rule is used, whole."""
    try:
        host = rule_host(urllib.parse.urlsplit(url).netloc)
    except Exception:
        return {}
    if not host:
        return {}
    # The most specific host wins, not the first one added: a rule for
    # cdn.example.com added after example.com was never used (2026-11-11).
    best, found = 0, {}
    for h, rule in (HOST_RULES or {}).items():
        h = rule_host(h)
        if h and (host == h or host.endswith("." + h)) and len(h) > best:
            best, found = len(h), (rule if isinstance(rule, dict) else {})
    return found

# Auto-capture allowlist (Settings -> Browser Integration). When the extension's
# browser-download capture forwards an auto-captured file, the server only accepts
# it if its extension is in this list. Empty list = capture everything. The
# extension itself no longer holds the list — the app is the single source of truth.
DEFAULT_CAPTURE_EXTS = ["zip", "rar", "7z", "iso", "tar", "gz", "exe", "msi",
                        "deb", "jar", "apk", "bin", "mp3", "aac", "pdf", "mp4",
                        "3gp", "avi", "mkv", "wav", "mpeg", "srt"]
CAPTURE_EXTS = list(DEFAULT_CAPTURE_EXTS)


def capture_allowed(name):
    """True if an auto-captured download named/URL'd `name` may be accepted.
    Empty CAPTURE_EXTS means accept everything."""
    if not CAPTURE_EXTS:
        return True
    base = (name or "").split("?")[0].split("#")[0].rstrip("/")
    base = base.rsplit("/", 1)[-1]
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return ext in CAPTURE_EXTS

# Request headers that must NEVER be written to disk (account-level secrets).
SENSITIVE_HEADERS = {"cookie", "authorization", "proxy-authorization"}


# The app version, kept here rather than in gui.theme so the headless server
# can report it without importing PySide6.
APP_VERSION = "2.8.14"

# The brand line. The About page shows this; the site (docs/index.html), the
# README and the extension's welcome page say the same words by hand -
# tests/test_tagline.py keeps them in step. The extension's manifest
# description and the store listings still describe the extension.
TAGLINE = "Fetch everything. Download faster."

# Where each browser gets the extension, in the order they are offered. The
# app's "Get Extension" shows these; the site and the README repeat them by
# hand (tests/test_store_links.py). Chrome's listing also serves Brave.
EXTENSION_STORES = {
    "Chrome Web Store": "https://chromewebstore.google.com/detail/hyperfetch/finojjembpabfbincabngboedegokdlm",
    "Firefox Add-ons": "https://addons.mozilla.org/addon/hyperfetch/",
    "Edge Add-ons": "https://microsoftedge.microsoft.com/addons/detail/ebgbghogfnompbkhihmaohhdehkdkcjj",
}


_STORE = None          # store_package()'s answer; None until it is asked


def store_package():
    """Running as the Microsoft Store (MSIX) package: the Store updates it, so
    it never looks for or fetches an update itself (specs/2026-12-15-microsoft-
    store-design.md). GetCurrentPackageFullName answers 15700
    (APPMODEL_ERROR_NO_PACKAGE) for a process that has no package."""
    global _STORE
    if _STORE is None:
        _STORE = False
        if sys.platform == "win32":
            try:
                import ctypes
                n = ctypes.c_uint32(0)
                _STORE = ctypes.windll.kernel32.GetCurrentPackageFullName(
                    ctypes.byref(n), None) != 15700
            except (AttributeError, OSError):
                pass
    return _STORE


def app_data_dir():
    """Per-user folder for settings + persisted download state."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "HyperFetch")
    if not os.path.isdir(d):
        # one-time migration from the pre-rebrand folder name
        legacy = os.path.join(base, "SmartDownloadManager")
        if os.path.isdir(legacy):
            try:
                os.rename(legacy, d)
            except OSError:
                return legacy            # old data still in use; keep using it
    os.makedirs(d, exist_ok=True)
    return d


def get_or_create_token(retries=6, delay=0.2):
    """Stable per-install pairing secret the extension must present on /download.
    Generated once, stored 0600 in the app-data dir.

    A FAILED READ MUST NOT MINT A NEW TOKEN. This used to treat any OSError as
    "no token yet" and generate a fresh one, which silently unpairs the browser
    extension: it presents the token it stored, the app answers 401, and the
    user is told to pair by hand. A brief lock on the file is enough to trigger
    it — an antivirus scan right after an installer replaces the app is exactly
    that, which is why pairing broke on update while the file itself was never
    modified. Same shape as the bug that let a locked downloads.json read as an
    empty download list.

    So: retry a genuinely locked file, and only mint when the file is really
    absent or empty.
    """
    path = os.path.join(app_data_dir(), "pair_token")
    for attempt in range(retries):
        try:
            with open(path, "r", encoding="utf-8") as f:
                tok = f.read().strip()
            if tok:
                return tok
            get_logger("utils").warning(
                "pair_token at %s is empty — minting a new one, so the browser "
                "extension will have to pair again", path)
            break                          # exists but empty -> mint below
        except FileNotFoundError:
            # Only silent case worth keeping quiet is a genuine first run, and
            # that is exactly what this distinguishes. Minting when the file was
            # there a moment ago unpairs the extension, and used to do it with
            # nothing written anywhere to say it had happened.
            if os.path.isdir(os.path.dirname(path)):
                get_logger("utils").warning(
                    "pair_token is missing from an existing %s — minting a new "
                    "one; the browser extension will have to pair again",
                    os.path.dirname(path))
            break                          # genuinely absent -> mint below
        except OSError as e:
            if attempt == retries - 1:
                # Still unreadable, and it EXISTS. Minting now would unpair the
                # extension, so say so loudly rather than doing it quietly.
                log = get_logger("utils")
                log.error("pair_token exists but could not be read (%s) — "
                          "issuing a temporary token; the extension will need "
                          "to re-pair", e)
                break
            time.sleep(delay)
    return _mint_token(path)


def new_token():
    """A new pairing token, saved in place of the old one: whoever held that
    has to pair again (pairing.PairRequests.forget_all, B23)."""
    return _mint_token(os.path.join(app_data_dir(), "pair_token"))


def _mint_token(path):
    tok = secrets.token_urlsafe(24)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(tok)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        # Read it back. A write that reports success but leaves different bytes
        # on disk is the difference between "the extension pairs once" and "the
        # extension is unpaired again at every launch", and without this check
        # the process happily carries on with a token nothing else can see.
        try:
            with open(path, "r", encoding="utf-8") as f:
                if f.read().strip() != tok:
                    get_logger("utils").error(
                        "pair_token was written but %s does not contain it — "
                        "this token dies with the process and the extension "
                        "will need to pair again on every launch", path)
        except OSError:
            pass
    except OSError as e:
        # Not persisted: this token dies with the process, so the next launch
        # hands out a different one and the extension has to re-pair every time.
        get_logger("utils").error(
            "could not save pair_token (%s) — pairing will not survive a "
            "restart", e)
    return tok


def strip_sensitive(headers):
    """Drop cookies/auth before persisting a task to downloads.json."""
    if not headers:
        return {}
    return {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}


# Windows refuses these as filenames even WITH an extension ("con.txt" fails).
_WIN_RESERVED = {"con", "prn", "aux", "nul",
                 *(f"com{i}" for i in range(1, 10)),
                 *(f"lpt{i}" for i in range(1, 10))}


def safe_filename(name, max_len=200):
    """Filename guaranteed safe to create on disk — no path separators/traversal,
    no Windows reserved device name, and capped in length (Windows MAX_PATH
    headroom). The last line of defense before joining to a download directory."""
    name = os.path.basename(name or "")
    name = name.replace("\\", "_").replace("/", "_")
    name = _safe_chars(name)         # keep '#' and the extension; do NOT URL-split
    if name in ("", ".", ".."):
        name = "download"
    # reserved device name (CON, NUL, COM1, …), with or without an extension
    if name.split(".", 1)[0].lower() in _WIN_RESERVED:
        name = "_" + name
    # cap length, preserving the extension
    if len(name) > max_len:
        base, ext = os.path.splitext(name)
        ext = ext[:24]                       # guard an absurdly long "extension"
        name = (base[:max(1, max_len - len(ext))] or "download") + ext
    return name


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_durably(path, text):
    """Replace ``path`` with ``text`` so that a power cut leaves the old file or
    the new one — never a file of the right size full of zeros.

    A temp file renamed over the original is atomic for the NAME, not the data:
    the rename reaches the disk's journal at once, while the bytes can wait in
    the write cache for seconds. Lose power in between and Windows keeps the
    rename and a file whose contents never arrived. That is how downloads.json
    and its .bak both became ~5,900 zero bytes on 8 September. fsync before the
    rename closes the gap.
    """
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.02)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _rotate_backup(path):
    """Copy the current ``path`` to ``<path>.bak`` — if it is worth keeping.

    Only a file that parses: rotating whatever was there is how a zeroed main
    file would overwrite the one good copy left. An empty container ("[]",
    "{}") is not rotated either, so clearing a list cannot empty its backup.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            current = f.read()
        json.loads(current)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        logging.getLogger("hyperfetch.utils").warning(
            "not backing up %s: it does not hold valid JSON", path)
        return
    if len(current.strip()) <= 2:
        return
    try:
        write_durably(path + ".bak", current)
    except OSError:
        pass                              # never let a backup failure block a save


def save_json(path, data, keep_backup=False):
    """Write JSON durably (see write_durably). ``keep_backup`` rotates the
    previous contents to ``<path>.bak`` first — cheap insurance for files that
    are the only copy of something the user cares about (the download list),
    so a bad write or a wrongly-empty save is always recoverable."""
    try:
        text = json.dumps(data, indent=2)
        if keep_backup:
            _rotate_backup(path)
        write_durably(path, text)
    except (OSError, TypeError, ValueError):
        # never crash a save (a TypeError from a non-serializable value would
        # otherwise propagate mid-shutdown), and write_durably has already removed
        # its .tmp — but never fail SILENTLY either: a quietly-frozen state file
        # resurrects days-old task statuses on every restart.
        logging.getLogger("hyperfetch.utils").exception("save_json failed: %s", path)


def default_download_dir():
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(d, exist_ok=True)
    return d


def _safe_chars(name):
    """Replace characters illegal in a Windows filename with '_'. Keeps legal
    ones like '#' — unlike sanitize(), which URL-splits on '?'/'#'."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "")
    return name.strip(". ")


def sanitize(name):
    # URL-oriented: decode %-escapes and drop any query/fragment, THEN make the
    # remaining chars file-safe. Only for names derived from a URL — a real
    # filename/title (e.g. a video title with '#') must use _safe_chars instead,
    # or everything after the '#' (including the extension) would be lost.
    name = urllib.parse.unquote(name or "").strip()
    name = name.split("?")[0].split("#")[0]
    return _safe_chars(name) or ""


def filename_from_url(url, suggested=None):
    """Best-effort filename from a browser-suggested name or the URL path.

    A suggested name that is the link's own last part (the extension's grab
    panel and video button take it from there, raw) is read as a link's:
    %-decoded, cut at "?"/"#". Any other is the browser's name for the file
    (Content-Disposition): %-decoded too, but never cut - "C# in Depth.pdf"
    was cut to "C" and saved as C.bin (B36) - and then only Windows'
    forbidden characters go."""
    s = (suggested or "").strip()
    link_part = os.path.basename((url or "").split("?")[0].split("#")[0])
    from_link = s.split("?")[0].split("#")[0] == link_part
    name = ((sanitize(s) if from_link else _safe_chars(urllib.parse.unquote(s)))
            if s else "")
    if not name:
        path = urllib.parse.urlparse(url).path
        name = sanitize(os.path.basename(path))
    if not name:
        name = "download"
    if "." not in name:
        name += ".bin"
    return name


def typed_filename(name):
    """A file name the user typed, fit to save under: as typed but for the
    characters Windows forbids. Not cut at a "#" or "?", nor %-decoded, as a
    name from a link is (sanitize) - "Lecture #3" stays "Lecture #3" - and
    given ".bin" when it says no type, as filename_from_url does. "" when
    nothing usable is left."""
    name = _safe_chars((name or "").strip())
    if name and "." not in name:
        name += ".bin"
    return name


def unique_path(directory, filename):
    """Avoid clobbering existing files: foo.zip -> foo (1).zip, foo (2).zip ...
    Always confines the result to `directory` (defends against traversal)."""
    budget = max(24, 232 - len(os.path.abspath(directory))) if directory else 200
    filename = safe_filename(filename, max_len=min(200, budget))
    base, ext = os.path.splitext(filename)
    candidate = os.path.join(directory, filename)
    i = 1
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{base} ({i}){ext}")
        i += 1
    return candidate


# Query parameters that only sign a link or say when it runs out. A site
# signs a fresh link on every click - GitHub release files, Amazon S3, Google
# Cloud Storage, CloudFront, Azure - so two links to one file differ in these
# alone, and duplicate detection never matched them (2026-11-03: the same
# zip from a GitHub release added twice, nothing asked).
_SIGNED_BY = {"sig", "signature", "x-amz-signature", "x-goog-signature", "jwt"}
_SIGNING = {"sig", "signature", "jwt", "expires", "key-pair-id", "policy",
            "awsaccesskeyid", "googleaccessid",
            # Azure shared access signatures, which GitHub's release files use
            "sv", "ss", "srt", "sp", "se", "st", "spr", "sr", "si", "sdd", "ses",
            "skoid", "sktid", "skt", "ske", "sks", "skv"}


def _signed_key(url):
    """A signed link without its signing parts; None for one that is not
    signed (no signature among its parameters)."""
    try:
        p = urllib.parse.urlsplit((url or "").strip())
        pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if p.scheme.lower() not in ("http", "https") or not (
                {k.lower() for k, _ in pairs} & _SIGNED_BY):
            return None
        kept = sorted((k, v) for k, v in pairs
                      if k.lower() not in _SIGNING
                      and not k.lower().startswith(("x-amz-", "x-goog-")))
        return p.scheme.lower(), (p.hostname or "").lower(), p.port, p.path, tuple(kept)
    except ValueError:
        return None


def looks_like_link(s):
    """Whether text is a download: an http(s) or magnet link, or a .torrent
    file on this PC - a name in a sentence, or one copied while renaming a
    file, is not a download."""
    s = (s or "").strip()
    low = s.lower()
    return (low.startswith(("http://", "https://", "magnet:"))
            or (low.endswith(".torrent") and os.path.isfile(s)))


def _unwrapped(word):
    """A word of a sentence without what the sentence put around it - "(", a
    full stop, quotes - keeping a ")" the word opened: "wiki/Foo_(bar)"."""
    w = word.lstrip("(<[\"'")
    while w and w[-1] in ".,;:!?)>]\"'":
        if w[-1] == ")" and w.count("(") >= w.count(")"):
            break
        w = w[:-1]
    return w


def links_in(text):
    """The links of a text - a drop, a paste, several lines of them: its words
    that are links, without the sentence around them, once each, in order."""
    return list(dict.fromkeys(w for w in map(_unwrapped, (text or "").split())
                              if looks_like_link(w)))


def links_text(text):
    """What of copied text goes in New Download's link box: its links, one a
    line; a .torrent file's path as it is (a path may hold spaces)."""
    text = (text or "").strip()
    if text.lower().endswith(".torrent") and os.path.isfile(text):
        return text
    return "\n".join(links_in(text))


def is_signed(url):
    """Whether a link carries a signature (_SIGNED_BY): one that runs out."""
    return _signed_key(url) is not None


def same_link(a, b):
    """Whether two links fetch the same download: equal, or two signings of
    one signed link. A link that is not signed is compared as it is -
    download.php?id=1 and ?id=2 are two files."""
    if a == b:
        return True
    key = _signed_key(a)
    return key is not None and key == _signed_key(b)


# What Windows RUNS rather than opens: programs, scripts, installers and
# shortcuts. "Open file when it finishes" started one of these as it came
# off the internet - the dialog off, a web page could have it run unasked
# (2026-11-02). PATHEXT's types count too (runs_code).
RUNS_CODE = {".exe", ".msi", ".msp", ".com", ".bat", ".cmd", ".scr", ".pif", ".cpl",
             ".msc", ".jar", ".js", ".jse", ".vbs", ".vbe", ".wsf", ".wsh", ".ps1",
             ".hta", ".lnk", ".url", ".reg", ".inf", ".scf", ".chm", ".gadget",
             ".appref-ms", ".application", ".appx", ".appxbundle", ".msix",
             ".msixbundle",
             # through a file association, not PATHEXT: python.org's Python
             # opens .py/.pyw/.pyz in py.exe/pyw.exe - .pyw with no window (B38)
             ".py", ".pyw", ".pyz", ".pyzw", ".msu", ".appinstaller", ".wsc",
             ".sct", ".ws", ".mst", ".diagcab", ".settingcontent-ms"}

# Programs that run what they open: a type Windows opens in one of these is code
_INTERPRETERS = {"py.exe", "pyw.exe", "python.exe", "pythonw.exe", "wscript.exe",
                 "cscript.exe", "mshta.exe", "powershell.exe", "pwsh.exe", "node.exe",
                 "perl.exe", "ruby.exe", "rubyw.exe", "java.exe", "javaw.exe", "php.exe",
                 "bash.exe", "wsl.exe", "autohotkey.exe", "autohotkey64.exe",
                 "autoit3.exe"}


def _associated_program(ext):
    """The program Windows opens files of type `ext` in, or ""."""
    if sys.platform != "win32" or not ext:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        # ASSOCF_NONE, ASSOCSTR_EXECUTABLE
        if ctypes.windll.shlwapi.AssocQueryStringW(0, 2, ext, None, buf, ctypes.byref(size)):
            return ""
        return buf.value
    except (AttributeError, OSError):
        return ""


def runs_code(path):
    """Whether Windows would run this file, rather than open it, when it is
    started: a program, a script, an installer, a shortcut - or a type it
    opens in an interpreter (_INTERPRETERS), whatever the list says (B38)."""
    ext = os.path.splitext(path or "")[1].lower()
    if not ext:
        return False
    pathext = {e.strip().lower() for e in os.environ.get("PATHEXT", "").split(";")}
    import ntpath                   # the program is a Windows path, whatever runs this
    return (ext in RUNS_CODE or ext in pathext
            or ntpath.basename(_associated_program(ext)).lower() in _INTERPRETERS)


def mark_from_internet(path, cap=2000):
    """Give a finished download the "from the internet" mark a browser gives
    one (its Zone.Identifier stream, zone 3): SmartScreen then asks before a
    program from it runs, and Office opens a document in Protected View.
    HyperFetch takes over the browser's downloads, programs among them, and
    they came without it (2026-11-02). A folder: each file in it, up to
    `cap`. Best-effort: only on Windows, and a drive without streams (FAT,
    exFAT) takes none."""
    if sys.platform != "win32" or not path:
        return
    files = ((os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs)
             if os.path.isdir(path) else iter([path]))
    for n, f in enumerate(files):
        if n >= cap:
            break
        try:
            with open(f + ":Zone.Identifier", "wb") as z:
                z.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
        except OSError as e:
            # the next file may take it: one read-only file in a torrent's
            # folder left every file after it unmarked (sweep 4, 2026-11-25).
            # A drive that takes none fails each at once.
            logging.getLogger("hyperfetch.utils").debug(
                "no internet mark on %s: %s", f, e)


def _copy_mark(src, dst):
    """The "from the internet" mark goes with a copy (move_with_progress to
    another drive): a copy takes a file's contents only, and a program moved
    there lost it (2026-11-02)."""
    if sys.platform != "win32":
        return
    try:
        with open(src + ":Zone.Identifier", "rb") as f:
            mark = f.read()
    except OSError:
        return                  # none to take
    try:
        with open(dst + ":Zone.Identifier", "wb") as f:
            f.write(mark)
    except OSError:
        pass                    # the other drive takes no streams (FAT, exFAT)


CATEGORIES = {
    "Video": {".mp4", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m3u8", ".m4v", ".flv"},
    "Music": {".mp3", ".m4a", ".flac", ".wav", ".ogg"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg",
               ".heic", ".heif", ".tiff", ".ico", ".avif"},
    "Compressed": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
    "Programs": {".exe", ".msi", ".dmg", ".pkg", ".appimage", ".apk", ".deb", ".rpm"},
    "Documents": {".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".txt"}
}

_VIDEO_KEYWORDS = ("1080p", "720p", "2160p", "480p", "4k", "x264", "x265",
                   "h264", "h265", "hevc", "web-dl", "webrip", "bluray", "blu-ray",
                   "bdrip", "brrip", "hdrip", "dvdrip", "xvid", "hdtv")
_AUDIO_KEYWORDS = ("flac", "320kbps", "mp3", "discography")


def category_for(filename):
    """Category for a file. Extension match first (matches CATEGORIES keys);
    for extension-less names (torrent/release titles like
    'Show.S01E01.1080p.WEB.x264') fall back to release-keyword detection so a
    task lands in ONE stable category instead of drifting between 'Other' and a
    real category as its name changes during a torrent's lifecycle."""
    name = (filename or "").lower()
    ext = os.path.splitext(name)[1]
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    if any(k in name for k in _VIDEO_KEYWORDS):
        return "Video"
    if any(k in name for k in _AUDIO_KEYWORDS):
        return "Music"
    return "Other"


def category_of(task):
    """The category a download is listed under - the one answer for the
    sidebar, search, the web client and history.

    A torrent the app filed sits in a category folder chosen from what it
    holds (torrent.sort_into_category), and that folder is the answer: its
    name is a folder name, with no extension and often no hint. Everything
    else goes by its name (category_for), as before - a media page waits in
    Other until it finishes, but is a video the moment its name says so. So
    does a torrent in a folder the user chose, which may be named anything.
    """
    import torrent
    name = getattr(task, "filename", "") or ""
    base = getattr(task, "sort_base", None)
    save = getattr(task, "save_path", "") or ""
    if base and save and torrent.is_torrent_task(getattr(task, "url", ""), name):
        folder = os.path.dirname(save)
        if (os.path.normcase(os.path.normpath(os.path.dirname(folder)))
                == os.path.normcase(os.path.normpath(base))):
            filed = os.path.basename(folder).lower()
            for cat in list(CATEGORIES) + ["Other"]:
                if cat.lower() == filed:
                    return cat
    return category_for(name)


def user_download_dir(base_dir, username):
    """Where one site account's downloads live: ``base_dir/<username>``.

    The username was already validated when the account was created, but this
    is the last point before it becomes a real path, so it is checked again
    rather than trusted. A name that does not survive the check is refused, not
    rewritten into some neighbouring folder: quietly relocating one account's
    files into another account's directory is the failure worth preventing.

    Returns base_dir unchanged for the empty owner, which is the desktop app
    and everything queued before accounts existed.
    """
    name = (username or "").strip()
    if not name:
        return base_dir
    if name != safe_filename(name) or name in (".", ".."):
        raise ValueError("unsafe username for a folder: %r" % username)
    d = os.path.join(base_dir, name)
    # Belt and braces: the join must not have escaped base_dir.
    if os.path.realpath(d) != os.path.realpath(os.path.join(base_dir, name)):
        raise ValueError("username escaped the download folder: %r" % username)
    # a drive root's real path ends in a separator already ("D:\\"): with one
    # more, no folder under it matched and every account was refused (B39)
    root = os.path.realpath(base_dir).rstrip("\\/") + os.sep
    if not os.path.realpath(d).startswith(root):
        raise ValueError("username escaped the download folder: %r" % username)
    os.makedirs(d, exist_ok=True)
    return d


def get_category_dir(base_dir, filename):
    """The category folder under base_dir for a file, created if need be.

    The same answer category_for gives the list, so a download sits in the
    folder named after the category it is shown under. What cannot be
    classified goes to Other rather than staying in base_dir, which otherwise
    collects every type the table does not know."""
    cat_dir = os.path.join(base_dir, category_for(filename))
    try:
        os.makedirs(cat_dir, exist_ok=True)
    except OSError:
        return base_dir         # a drive that is not there: the download says so
    return cat_dir


def place_download(base_dir, url, filename, category="Auto", categorize=True):
    """Where a new download is saved and who chose: ``(folder, sort_base)``.

    sort_base goes onto the task (see DownloadTask.sort_base). With the
    category left on "Auto" and sorting on, the app chooses and sort_base is
    base_dir: a file goes to its category folder, Other when nobody can name
    its type; a .torrent says what it holds, so it is filed by that at once; a
    magnet says nothing yet and waits in base_dir until its metadata arrives
    (torrent.sort_into_category files it then, before it downloads).

    Otherwise the user chose - a category picked by hand, or sorting switched
    off - and sort_base is "", which means the download is never moved.
    """
    import torrent
    if category != "Auto":
        folder = os.path.join(base_dir, category)
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            folder = base_dir
        return folder, ""
    if not categorize:
        return base_dir, ""
    if not torrent.is_torrent_task(url, filename):
        return get_category_dir(base_dir, filename), base_dir
    local = torrent.local_torrent_path(url)
    if not (torrent.is_torrent(url, filename) and os.path.isfile(local)
            and torrent.torrent_top_name(local)):
        return base_dir, base_dir
    folder = os.path.join(base_dir, torrent.torrent_category(local))
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = base_dir
    return folder, base_dir

import time
import threading

class RateLimiter:
    """A thread-safe Token Bucket rate limiter."""
    def __init__(self):
        self.limit_bps = 0
        self._share = 0             # see set_share
        self._lock = threading.Lock()
        self._tokens = 0.0
        self._last_check = time.monotonic()

    @property
    def rate(self):
        """Bytes a second let through right now."""
        return self._share or self.limit_bps

    def set_limit(self, bps):
        with self._lock:
            if bps == self.limit_bps:
                # Applied again, not changed. The window does that every
                # minute, and each time used to refill the bucket: a second's
                # worth, free.
                return
            self.limit_bps = bps
            self._share = 0
            self._tokens = float(bps)
            self._last_check = time.monotonic()

    def set_share(self, bps):
        """Let only `bps` of the limit through for now; 0, or all of it, gives
        the whole limit back. The rest is in use elsewhere: aria2 keeps the
        torrents' part of the download speed limit itself."""
        with self._lock:
            bps = int(bps or 0)
            if bps <= 0 or bps >= self.limit_bps:
                bps = 0
            self._share = bps
            self._tokens = min(self._tokens, float(self._share or self.limit_bps))

    def wait(self, amount, stop=lambda: False):
        """Hold the caller until `amount` bytes may pass. `stop()` is asked
        between slices: under a low limit one 64 KiB chunk waited many
        seconds, and a Pause with it (8 KB/s over 8 parts: about a minute)."""
        if self.limit_bps <= 0:
            return

        # Consume in bucket-capacity pieces: if amount > capacity (e.g. a 64 KiB
        # chunk against a 50 KB/s limit) the tokens could otherwise NEVER reach
        # `amount` and this would spin forever.
        remaining = float(amount)
        with self._lock:
            while remaining > 0:
                if self.limit_bps <= 0:
                    return
                rate = self._share or self.limit_bps
                capacity = float(rate)
                take = min(remaining, capacity)

                now = time.monotonic()
                elapsed = now - self._last_check
                self._last_check = now
                self._tokens = min(capacity, self._tokens + elapsed * rate)

                if self._tokens >= take:
                    self._tokens -= take
                    remaining -= take
                    continue

                # sleep in short slices so pause/limit changes stay responsive
                sleep_t = min((take - self._tokens) / rate, 0.2)
                self._lock.release()
                try:
                    time.sleep(sleep_t)
                    if stop():
                        return
                finally:
                    self._lock.acquire()

global_limiter = RateLimiter()

# What the app's own connections leave for a torrent that is using less than
# its part: this much above what it is doing now, so it has room to speed up.
SHARE_HEADROOM = 1.2
# Never hand out 0: to the bucket and to aria2 alike, 0 means "no limit".
SHARE_FLOOR = 8 * 1024


def share_speed_limit(limit, n_http, n_torrent, torrent_rate=0):
    """Split the download speed limit between the two engines that keep it.

    -> (this app's own connections, aria2), bytes a second; 0 is "no limit".

    `global_limiter` paces every byte this app fetches itself. Torrents are
    fetched by aria2, which the bucket never sees, so aria2 is given a part of
    the limit to keep on its own (--max-overall-download-limit) and the bucket
    lets the rest through.

    Each side is owed a part by how many downloads it is running. This side
    also takes whatever the torrents are not using - a torrent with no seeders
    is still "running", and holding half the limit back for it would cap an
    ordinary download at half for nothing. It does not go the other way:
    aria2's part moves only when the mix of downloads does. Measured on aria2
    1.37.0, its limit is an average over about ten seconds, and each time the
    limit is RAISED it takes the difference at once (2 -> 6 MiB/s on a fast
    source: about 40 MiB in one second). A part that followed this side's
    speed up and down would be a burst every time it rose.
    """
    limit = int(limit or 0)
    if limit <= 0:
        return 0, 0
    if n_http <= 0 or n_torrent <= 0:
        return limit, limit
    owed_http = limit * n_http // (n_http + n_torrent)
    owed_torrent = limit - owed_http
    http = max(owed_http, limit - int(torrent_rate * SHARE_HEADROOM))
    return max(http, SHARE_FLOOR), max(owed_torrent, SHARE_FLOOR)


# ---------------------------------------------------------- a speed, as typed
_SPEED_UNITS = (("G", 1000 ** 3), ("M", 1000 ** 2), ("K", 1000))     # bits a second


def _speed_bits(text):
    """Bits a second from "5 Mb/s", "500 Kb/s", "12mbps" or a bare "25"; 0 for
    "Unlimited", nothing, or anything that is not a speed above zero.

    A bare number is megabits, like every entry in the Settings list. A capital
    B is bytes ("5 MB/s" is 40 Mb/s): the two differ by eight, and someone who
    types the capital means it.
    """
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)*)\s*([kmg])?\s*([a-z/ ]*)", str(text or ""), re.I)
    if not m:
        return 0
    num = m.group(1)
    # "0,5" is a decimal comma, "1,000" groups thousands: it read as 0 - and
    # 0 is Unlimited, saved so (B50)
    if ("." not in num and num.count(",") == 1
            and not re.fullmatch(r"[1-9]\d{0,2},\d{3}", num)):
        num = num.replace(",", ".")
    try:
        value = float(num.replace(",", ""))
    except ValueError:
        return 0
    unit, rest = (m.group(2) or "m").lower(), m.group(3)
    if rest[:1].lower() == "i":                 # KiB, MiB, GiB: steps of 1024 (B50)
        per, rest = 1024 ** "kmg".index(unit) * 1024, rest[1:]
    else:
        per = dict((k.lower(), v) for k, v in _SPEED_UNITS)[unit]
    bits = value * per
    if rest.startswith("B"):
        bits *= 8
    return bits


def parse_speed(text):
    """Bytes a second for a download speed limit chosen or typed in Settings."""
    return int(_speed_bits(text) / 8)


def speed_text(text):
    """The same speed, written the way the Settings list writes it: "25" ->
    "25 Mb/s". What is saved, so it reads the same the next time."""
    bits = _speed_bits(text)
    if parse_speed(text) <= 0:
        return "Unlimited"
    unit, per = next(((u, p) for u, p in _SPEED_UNITS if bits >= p), _SPEED_UNITS[-1])
    return "%s %sb/s" % (("%.3f" % (bits / per)).rstrip("0").rstrip("."), unit)


# ----------------------------------------------------------------- debug logging
def get_logger(engine):
    """A per-engine child logger ('hyperfetch.<engine>'). Its records inherit the
    'hyperfetch' handler/level set by setup_logging, and the engine name shows up
    in each line — so a log mixes downloader/hls/queue/server lines legibly."""
    return logging.getLogger("hyperfetch." + engine)


# A link, as it appears in an error: scheme, host, and the rest of it.
_ADDRESS = re.compile(r"\b([a-z][a-z0-9+.\-]+://)([^\s/?#'\"<>]+)([^\s'\"<>]*)", re.I)
_MAGNET = re.compile(r"magnet:\?[^\s'\"<>]+", re.I)
_ASKED_PATH = re.compile(r"(with url: )\S+")      # requests, in a connection error
# yt-dlp's errors name the video: "[youtube] dQw4w9WgXcQ: Video unavailable"
_VIDEO_ID = re.compile(r"(\[[A-Za-z][\w:+.\-]*\]) [^\s:]+:")


def without_addresses(text):
    """`text` with every download address cut down to its site: a link keeps
    its scheme and host ("https://example.com/…"), a magnet nothing, and
    neither does the path requests names in a connection error ("with url:
    /f.zip?token=…") nor the video yt-dlp names in its errors ("[youtube]
    <id>:"). The privacy policy says the log holds download
    addresses only with Debug logging on, and crash reports none: error
    lines carried them whole, a sign-in token in the query included
    (2026-11-04)."""
    def site(m):
        host = m.group(2).rsplit("@", 1)[-1]        # never a user:password
        return m.group(1) + host + ("/…" if m.group(3) else "")

    text = _MAGNET.sub("magnet:…", text)
    text = _ADDRESS.sub(site, text)
    text = _VIDEO_ID.sub(lambda m: m.group(1), text)
    return _ASKED_PATH.sub(lambda m: m.group(1) + "…", text)


class _LogFormat(logging.Formatter):
    """The log's lines - the traceback under one too - with download addresses
    cut down to their site unless Debug logging is on (without_addresses)."""

    def __init__(self, addresses):
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                         "%Y-%m-%d %H:%M:%S")
        self._addresses = addresses

    def format(self, record):
        line = super().format(record)
        return line if self._addresses else without_addresses(line)


def setup_logging(debug=False):
    """Configure the 'hyperfetch' logger tree. Warnings/errors are always written
    to %APPDATA%\\HyperFetch\\hyperfetch.log (created lazily, so a clean run leaves
    no file); the Debug-logging toggle additionally records verbose DEBUG output.
    Per-engine context comes from child loggers (hyperfetch.downloader, .hls,
    .queue, .server, …). Idempotent — safe to call on startup and on toggle."""
    logger = logging.getLogger("hyperfetch")
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    logger.propagate = False
    logger.setLevel(logging.DEBUG if debug else logging.WARNING)
    try:
        # delay=True: the file is created only when something is actually logged
        fh = logging.FileHandler(os.path.join(app_data_dir(), "hyperfetch.log"),
                                 encoding="utf-8", delay=True)
        fh.setFormatter(_LogFormat(addresses=debug))
        logger.addHandler(fh)
    except OSError:
        logger.addHandler(logging.NullHandler())
    return logger
