"""The real torrent engine, end to end, on this machine.

Everything else in the suite drives TorrentDownloader against a scripted
stand-in for aria2. This runs the real one: the app's shared daemon
(aria2d), started as the app starts it, fetches a torrent from a seeding
aria2c through a tracker - both here, on loopback. The torrent is private,
so neither aria2 asks DHT, PEX or the public trackers for anybody else.

Skipped where there is no aria2c (CI installs one on Linux; Windows has
bin/aria2c.exe).
"""
import hashlib
import http.server
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

import pytest

import aria2d
import task as T
import torrent
import utils

EXE = torrent.aria2c_path()
# CI installs aria2 and sets this: there, a missing aria2c is a failure
if os.environ.get("HF_REQUIRE_ENGINES") and not EXE:
    raise RuntimeError("HF_REQUIRE_ENGINES is set and there is no aria2c")
pytestmark = pytest.mark.skipif(not EXE, reason="no aria2c on this machine")

PIECE = 256 * 1024


def _bencode(x):
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    if isinstance(x, list):
        return b"l" + b"".join(map(_bencode, x)) + b"e"
    return b"d" + b"".join(_bencode(k) + _bencode(x[k]) for k in sorted(x)) + b"e"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Tracker(http.server.ThreadingHTTPServer):
    """Answers every announce with the peers that announced, compact form."""
    daemon_threads = True


@pytest.fixture
def swarm(tmp_path):
    payload = os.urandom(3 * 1024 * 1024 + 12345)          # not a whole piece
    yield from _swarm(tmp_path, "Payload.bin", payload)


def _swarm(tmp_path, name, payload, files=None):
    """A seeding aria2c and a tracker for one file, or for a folder of
    `files` [(name, bytes)] whose bytes make up `payload`."""
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    if files:
        (seed_dir / name).mkdir()
        for fname, data in files:
            (seed_dir / name / fname).write_bytes(data)
    else:
        (seed_dir / name).write_bytes(payload)

    peers = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            port = int((q.get("port") or ["0"])[0])
            if port:
                peers[port] = time.time()
            compact = b"".join(socket.inet_aton("127.0.0.1") + struct.pack(">H", p)
                               for p in peers)
            body = _bencode({"interval": 5, "min interval": 1, "peers": compact})
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    tracker = _Tracker(("127.0.0.1", 0), Handler)
    threading.Thread(target=tracker.serve_forever, daemon=True).start()
    announce = "http://127.0.0.1:%d/announce" % tracker.server_address[1]
    info = {"name": name, "piece length": PIECE,
            "pieces": b"".join(hashlib.sha1(payload[i:i + PIECE]).digest()
                               for i in range(0, len(payload), PIECE)),
            "private": 1}
    if files:
        info["files"] = [{"length": len(data), "path": [fname]} for fname, data in files]
    else:
        info["length"] = len(payload)
    tpath = tmp_path / (os.path.splitext(name)[0] + ".torrent")
    tpath.write_bytes(_bencode({"announce": announce, "info": info}))

    seed_port = _free_port()
    seeder = subprocess.Popen(
        [EXE, "--dir=%s" % seed_dir, "--listen-port=%d" % seed_port,
         "--dht-listen-port=%d" % _free_port(), "--enable-dht=false",
         "--enable-dht6=false", "--bt-enable-lpd=false", "--enable-peer-exchange=false",
         "--check-integrity=true", "--seed-ratio=0.0", "--file-allocation=none",
         "--summary-interval=0", "--console-log-level=warn", "--bt-tracker-interval=2",
         "--rpc-save-upload-metadata=false", "--bt-save-metadata=false", str(tpath)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        yield {"torrent": str(tpath), "payload": payload, "peers": peers,
               "seed_port": seed_port, "announce": announce}
    finally:
        seeder.kill()
        seeder.wait(10)
        tracker.shutdown()


@pytest.fixture
def daemon(monkeypatch):
    """The app's daemon as the app starts it - on ports of its own, and with
    nothing to find on the internet."""
    monkeypatch.setattr(utils, "LISTEN_PORT", _free_port())
    monkeypatch.setattr(torrent, "PUBLIC_TRACKERS", [])
    monkeypatch.setattr(torrent, "DHT_ENTRY_POINTS", [])
    monkeypatch.setattr(torrent, "DHT_ENTRY_POINTS6", [])
    # the seeder runs from the same aria2c, and is nobody's to reap
    monkeypatch.setattr(aria2d.Aria2Daemon, "_reap_others", lambda self: None)
    d = aria2d.Aria2Daemon()
    monkeypatch.setattr(aria2d, "DAEMON", d)
    try:
        yield d
    finally:
        d.shutdown(wait=5.0, force=True)


def _run(t, limit=90):
    done = threading.Event()

    def go():
        try:
            torrent.TorrentDownloader(t).run()
        finally:
            done.set()

    threading.Thread(target=go, daemon=True).start()
    if not done.wait(limit):
        t.request_cancel()
        done.wait(15)
        pytest.fail("not done in %ds: %s %s, %d of %d bytes" % (
            limit, t.status, t.error, t.downloaded, t.total_size))


def test_a_torrent_comes_down_whole_through_the_real_engine(swarm, daemon, tmp_path):
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(swarm["torrent"], str(out / "Payload.torrent"))
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    got = out / "Payload.bin"
    assert got.read_bytes() == swarm["payload"]
    assert t.filename == "Payload.bin" and t.downloaded == len(swarm["payload"])
    assert t.infohash and os.path.isfile(torrent.kept_torrent(t.infohash))
    left = sorted(p.name for p in out.iterdir())
    assert left == ["Payload.bin"], "left beside the payload: %s" % left


def test_a_paused_torrent_goes_on_from_where_it_was(swarm, daemon, tmp_path, monkeypatch):
    """Pause mid-way, resume: the control file carries it, nothing is fetched twice."""
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(swarm["torrent"], str(out / "Payload.torrent"))

    def pause_when_started():
        end = time.monotonic() + 60
        while time.monotonic() < end and t.downloaded < PIECE:
            time.sleep(0.05)
        t.request_pause()

    # slow enough to catch it half done - the app's own limit, which the
    # engine hands aria2 on every poll (torrent.tell_download_limit)
    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(256 * 1024)
    try:
        threading.Thread(target=pause_when_started, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert t.status == T.PAUSED, (t.status, t.error)
    part = t.downloaded
    assert 0 < part < len(swarm["payload"])

    t.clear_pause()                     # what Resume does before the queue runs it
    t.status = T.QUEUED
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert (out / "Payload.bin").read_bytes() == swarm["payload"]


@pytest.mark.parametrize("picked", ["", "1"])
def test_a_seeding_torrent_removed_leaves_no_control_file(request, daemon, tmp_path, monkeypatch, picked):
    """aria2 writes the control file as a download stops when some of its
    pieces were never fetched - files left unticked. The cancel told it to
    stop and removed the file at once, so it came back: a seeding torrent
    removed from the list left <name>.aria2 beside its files (2026-11-17)."""
    pack = request.getfixturevalue("pack")
    out = tmp_path / "downloads"
    out.mkdir()
    monkeypatch.setattr(utils, "SEED_ENABLED", True)
    monkeypatch.setattr(utils, "SEED_RATIO", 0.0)
    monkeypatch.setattr(utils, "SEED_MINUTES", 60)
    t = T.DownloadTask(pack["torrent"], str(out / "Pack.torrent"))
    t.selected_files = picked
    done = threading.Event()
    threading.Thread(target=lambda: (torrent.TorrentDownloader(t).run(), done.set()),
                     daemon=True).start()
    try:
        assert _wait(lambda: t.seeding and not t.verifying, 90), (t.status, t.error)
        assert (out / "Pack" / "first.bin").read_bytes() == pack["payload"][:4 * PIECE]
        # a busy aria2 - five torrents, a slow drive - gets to a remove late,
        # after the app has gone on; on a quiet one the stop beat the delete
        real = daemon.call

        def late_remove(method, *a, **k):
            if method == "aria2.forceRemove":
                threading.Timer(0.5, real, (method, *a), k).start()
                return "OK"
            return real(method, *a, **k)
        monkeypatch.setattr(daemon, "call", late_remove)
    finally:
        t.request_cancel()                          # what Remove does to a running one
        assert done.wait(30)
    time.sleep(1.0)                                 # anything aria2 writes late is there by now
    assert sorted(p.name for p in out.iterdir()) == ["Pack"]


def test_a_seeding_torrent_does_not_keep_a_new_one_waiting(daemon, tmp_path, monkeypatch):
    """aria2 counts a seeding torrent as running; the app does not - it gave
    its slot back. With seeding unlimited, 8 finished torrents held every
    place aria2 had, and each new torrent waited inside it with no peers and
    was read as stalled, for hours (the user's app, 2026-12-01)."""
    monkeypatch.setattr(aria2d, "MIN_CONCURRENT", 1)
    monkeypatch.setattr(aria2d, "CONCURRENCY_HEADROOM", 0)
    monkeypatch.setattr(utils, "MAX_CONCURRENT_DOWNLOADS", 1, raising=False)
    monkeypatch.setattr(utils, "SEED_ENABLED", True)
    monkeypatch.setattr(utils, "SEED_RATIO", 0.0)            # no ratio, no time:
    monkeypatch.setattr(utils, "SEED_MINUTES", 0)            # it seeds for ever
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    swarms = [_swarm(tmp_path / "a", "First.bin", os.urandom(3 * PIECE + 7)),
              _swarm(tmp_path / "b", "Second.bin", os.urandom(3 * PIECE + 9))]
    a, b = (next(s) for s in swarms)
    out = tmp_path / "downloads"
    out.mkdir()
    runs = []

    def start(t):
        done = threading.Event()
        threading.Thread(target=lambda: (torrent.TorrentDownloader(t).run(), done.set()),
                         daemon=True).start()
        runs.append((t, done))

    first = T.DownloadTask(a["torrent"], str(out / "First.torrent"))
    second = T.DownloadTask(b["torrent"], str(out / "Second.torrent"))
    try:
        start(first)
        assert _wait(lambda: first.seeding, 60), (first.status, first.error)
        start(second)                    # both seed for ever: a run never ends
        assert _wait(lambda: second.status == T.COMPLETED, 40), (
            second.status, second.error, second.downloaded)
        assert (out / "Second.bin").read_bytes() == b["payload"]
    finally:
        for t, done in runs:
            t.request_cancel()
            done.wait(30)
        for s in swarms:
            next(s, None)


def test_a_seeding_torrent_is_moved_and_seeds_from_its_new_folder(pack, daemon, tmp_path, monkeypatch):
    """aria2 keeps a seeding torrent's files open, and "Move to…" copied
    them as they were: Windows refused, "Move failed - [WinError 32] The
    process cannot access the file because it is being used by another
    process" (the user's screenshot, 2026-12-01): a folder is not renamed
    while a file in it is open. The seeding run lets go,
    the files move, and it seeds again from there after a hash check."""
    import types
    from collections import deque
    from PySide6 import QtWidgets
    from gui2.app_actions import ActionsMixin
    from queue_manager import QueueManager
    monkeypatch.setattr(utils, "SEED_ENABLED", True)
    monkeypatch.setattr(utils, "SEED_RATIO", 0.0)
    monkeypatch.setattr(utils, "SEED_MINUTES", 0)
    out, dest = tmp_path / "downloads", tmp_path / "elsewhere"
    out.mkdir()
    dest.mkdir()
    qm = QueueManager(queues=[{"name": "Main", "max_concurrent": 3}])
    t = T.DownloadTask(pack["torrent"], str(out / "Pack.torrent"))
    toasts = []
    win = types.SimpleNamespace(queue=qm, _moves=deque(), save_dir=str(out),
                                refresh=lambda: None, _save_state=lambda: None,
                                _toasts=types.SimpleNamespace(show=lambda *a, **k: toasts.append(a)))
    win._moved = lambda *a: ActionsMixin._moved(win, *a)
    win._move_on_thread = lambda *a: ActionsMixin._move_on_thread(win, *a)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(dest)))
    try:
        qm.add_task(t)
        assert _wait(lambda: t.seeding, 60), (t.status, t.error)
        ActionsMixin._move_task_files(win, t)
        assert _wait(lambda: win._moves, 60), "the move never ended"
        ActionsMixin._finish_moves(win)
        assert not [a for a in toasts if a[0] == "error"], toasts
        moved = (dest / "Pack" / "first.bin").read_bytes() + (dest / "Pack" / "second.bin").read_bytes()
        assert moved == pack["payload"]
        # its control file too: aria2 writes one as the seeding stops, and it
        # stayed in the old folder (C: -> D:, real engine, 2026-12-02)
        assert sorted(p.name for p in out.iterdir() if p.name.startswith("Pack")) == []
        assert _wait(lambda: t.seeding and t.status == T.COMPLETED, 60), (t.status, t.error)
        assert os.path.dirname(t.save_path) == str(dest)
    finally:
        t.request_cancel()
        _wait(lambda: not getattr(t, "_worker_alive", False), 30)
        qm.shutdown()


def test_a_torrent_held_with_the_old_allocation_is_added_again(swarm, daemon, tmp_path, monkeypatch):
    """Registered with file-allocation=none (before trunc), a torrent writes
    zeros into every gap on NTFS for as long as aria2 holds it: a changeOption
    is taken and changes nothing (measured on 1.37.0). Its next start adds it
    again, and it goes on from its control file with its file sparse."""
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(swarm["torrent"], str(out / "Payload.torrent"))
    trunc = torrent.allocation
    monkeypatch.setattr(torrent, "allocation", lambda: "none")    # as an older version added it

    def pause_when_started():
        end = time.monotonic() + 60
        while time.monotonic() < end and t.downloaded < PIECE:
            time.sleep(0.05)
        t.request_pause()

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(256 * 1024)
    try:
        threading.Thread(target=pause_when_started, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert t.status == T.PAUSED, (t.status, t.error)
    # aria2.pause returns before the download has paused (it tells the
    # tracker first): read at once, the list was empty now and then (CI
    # ubuntu/py3.10, 2026-11-26, "not enough values to unpack")
    paused = lambda: [w["gid"] for w in daemon.call("aria2.tellWaiting", 0, 100,
                                                    ["gid", "status"])
                      if w["status"] == "paused"]
    assert _wait(paused, 10), "aria2 never reported it paused"
    held, = paused()
    assert daemon.call("aria2.getOption", held)["file-allocation"] == "none"
    if sys.platform == "win32":
        assert not os.stat(out / "Payload.bin").st_file_attributes & 0x200

    monkeypatch.setattr(torrent, "allocation", trunc)
    t.clear_pause()
    t.status = T.QUEUED
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    with pytest.raises(aria2d.Aria2Error):            # dropped and added again,
        daemon.call("aria2.getOption", held)          # not re-attached as it was
    assert (out / "Payload.bin").read_bytes() == swarm["payload"]
    # added again with the setting's allocation (a file already whole-length
    # before the re-add stays as it is: only gaps still to come go sparse)
    gids = [x["gid"] for x in daemon.call("aria2.tellStopped", 0, 100, ["gid"])]
    gids += [x["gid"] for x in daemon.call("aria2.tellActive", ["gid"])]
    assert [daemon.call("aria2.getOption", g)["file-allocation"] for g in gids] == ["trunc"]


# ---- the unfinished-downloads folder (utils.INCOMPLETE_DIR) ---------------------
def _wait(cond, limit=60):
    end = time.monotonic() + limit
    while time.monotonic() < end and not cond():
        time.sleep(0.05)
    return cond()


def test_it_is_written_in_the_unfinished_folder_and_finishes_in_its_own(
        swarm, daemon, tmp_path, monkeypatch):
    unfinished, home = tmp_path / "unfinished", tmp_path / "downloads"
    home.mkdir()
    monkeypatch.setattr(utils, "INCOMPLETE_DIR", str(unfinished))
    t = T.DownloadTask(swarm["torrent"], str(home / "Payload.torrent"))
    seen = {}

    def watch():                                   # where are the bytes while it runs?
        if _wait(lambda: t.downloaded > 0, 60):
            seen["unfinished"] = (unfinished / "Payload.bin").exists()
            seen["home"] = (home / "Payload.bin").exists()

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(512 * 1024)     # slow enough to look while it runs
    try:
        threading.Thread(target=watch, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert seen == {"unfinished": True, "home": False}, seen
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert (home / "Payload.bin").read_bytes() == swarm["payload"]
    assert t.save_path == str(home / "Payload.bin") and t.unfinished_in == ""
    left = [f for _, _, fs in os.walk(unfinished) for f in fs]
    assert left == [], "left in the unfinished folder: %s" % left


def test_one_that_seeds_is_moved_and_seeds_from_its_own_folder(
        swarm, daemon, tmp_path, monkeypatch):
    unfinished, home = tmp_path / "unfinished", tmp_path / "downloads"
    home.mkdir()
    monkeypatch.setattr(utils, "INCOMPLETE_DIR", str(unfinished))
    monkeypatch.setattr(utils, "SEED_ENABLED", True)
    monkeypatch.setattr(utils, "SEED_RATIO", 0.0)
    monkeypatch.setattr(utils, "SEED_MINUTES", 60)
    t = T.DownloadTask(swarm["torrent"], str(home / "Payload.torrent"))
    done = threading.Event()
    threading.Thread(target=lambda: (torrent.TorrentDownloader(t).run(), done.set()),
                     daemon=True).start()
    try:
        assert _wait(lambda: t.seeding and not t.verifying
                     and (home / "Payload.bin").exists(), 90), (t.status, t.error)
        assert (home / "Payload.bin").read_bytes() == swarm["payload"]

        # aria2's own word, waited for: the re-add from home checks the files
        # first, and the task reads seeding before a poll has seen that check
        # begin - CI caught it mid-check, seeder "false" (2026-11-06)
        def seeds_from_home():
            try:
                st = daemon.call("aria2.tellStatus", t.gid,
                                 ["dir", "status", "seeder", "verifiedLength"])
            except Exception:
                return None
            return (st if st.get("status") == "active" and st.get("seeder") == "true"
                    and "verifiedLength" not in st else None)

        assert _wait(seeds_from_home, 60), daemon.call("aria2.tellStatus", t.gid)
        st = seeds_from_home()
        assert os.path.normcase(st["dir"]) == os.path.normcase(str(home)), st
        assert not (unfinished / "Payload.bin").exists()
        assert t.status == T.COMPLETED and t.unfinished_in == ""
    finally:
        t.request_pause()
        done.wait(20)


def test_a_magnets_metadata_record_outlives_its_payload_and_is_not_reattached(
        swarm, daemon, tmp_path):
    """What a stall yield leaves in aria2 for a magnet (reported 2026-10-28:
    six magnets restarting about once a second, for as long as the app ran)."""
    ih = torrent.torrent_infohash(swarm["torrent"])
    magnet = "magnet:?xt=urn:btih:%s&tr=%s" % (ih, urllib.parse.quote(swarm["announce"], safe=""))
    meta = daemon.call("aria2.addUri", [magnet], {"dir": str(tmp_path), "pause-metadata": "true"})
    assert _wait(lambda: daemon.call("aria2.tellStatus", meta).get("followedBy"), 60)
    payload = daemon.call("aria2.tellStatus", meta)["followedBy"][0]
    stopped = lambda: daemon.call("aria2.tellStopped", 0, 100)  # noqa: E731
    # dropped as _yield_slot and _hand_over drop it; a held (paused) download
    # leaves no result behind - measured: its gid is "not found" at once
    daemon.call("aria2.forceRemove", payload)
    with pytest.raises(aria2d.Aria2Error, match="is not found"):
        daemon.call("aria2.tellStatus", payload)
    left = [r for r in stopped() if r["gid"] == meta]
    assert left and left[0]["status"] == "complete" and left[0]["followedBy"] == [payload], left

    t = T.DownloadTask(magnet, str(tmp_path / "magnet_.bin"))
    assert torrent.TorrentDownloader(t)._rpc_find_existing(daemon) == ""
    assert not [r for r in stopped() if r["gid"] == meta], "the record was not cleared"


def test_a_torrent_moved_half_way_goes_on_in_its_new_folder(swarm, daemon, tmp_path):
    """Move to… on a paused torrent (asked 2026-10-29): what it has written,
    and aria2's control file, go along, and it goes on from them there."""
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    t = T.DownloadTask(swarm["torrent"], str(old / "Payload.torrent"))
    t.sort_base = ""                                  # where the user put it
    seen = []

    def pause_half_way():
        _wait(lambda: t.downloaded >= 4 * PIECE)
        t.request_pause()

    def first_reading():                             # after the move: from 0, or from the bytes?
        if _wait(lambda: t.downloaded > 0, 60):
            seen.append(t.downloaded)

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(256 * 1024)       # slow enough to catch it half way
    try:
        threading.Thread(target=pause_half_way, daemon=True).start()
        _run(t)
        assert t.status == T.PAUSED, (t.status, t.error)
        assert 4 * PIECE <= t.downloaded < len(swarm["payload"])

        assert torrent.move_unfinished(t, str(new))
        assert sorted(p.name for p in new.iterdir()) == ["Payload.bin", "Payload.bin.aria2"]
        t.save_path = str(new / os.path.basename(t.save_path))   # what the window does
        t.downloaded = 0
        t.clear_pause()
        t.status = T.QUEUED
        threading.Thread(target=first_reading, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert seen and seen[0] >= 4 * PIECE, "it started over: first read %s" % seen
    assert (new / "Payload.bin").read_bytes() == swarm["payload"]
    assert not (old / "Payload.bin").exists()


def test_one_with_bytes_in_its_own_folder_goes_on_there(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "INCOMPLETE_DIR", str(tmp_path / "unfinished"))
    t = T.DownloadTask("magnet:?xt=urn:btih:%040d" % 1, str(tmp_path / "dl" / "x"))
    t.downloaded = 1234                               # started before the folder was picked
    td = torrent.TorrentDownloader(t)
    td._final_dir = str(tmp_path / "dl")
    assert td._work_dir() == str(tmp_path / "dl") and t.unfinished_in == ""


# ---- a file unticked while paused (reported 2026-10-29) -------------------------
# A paused torrent stays in the daemon, and Resume re-attached to it as it was:
# the choice made while it was paused was saved but never reached aria2, which
# fetched the unticked file anyway.
@pytest.fixture
def pack(tmp_path):
    first, second = os.urandom(4 * PIECE), os.urandom(4 * PIECE)    # no piece in both
    yield from _swarm(tmp_path, "Pack", first + second,
                      [("first.bin", first), ("second.bin", second)])


def test_a_file_unticked_while_paused_is_not_fetched(pack, daemon, tmp_path):
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(pack["torrent"], str(out / "Pack.torrent"))

    def pause_when_started():
        end = time.monotonic() + 60
        while time.monotonic() < end and t.downloaded < PIECE:
            time.sleep(0.05)
        t.request_pause()

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(256 * 1024)
    try:
        threading.Thread(target=pause_when_started, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert t.status == T.PAUSED, (t.status, t.error)

    t.selected_files = "1"              # what unticking second.bin records while paused
    t.clear_pause()
    t.status = T.QUEUED
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert (out / "Pack" / "first.bin").read_bytes() == pack["payload"][:4 * PIECE]
    assert t.total_size == 4 * PIECE, "aria2 fetched the unticked file too"


# ---- files ticked after it finished (reported 2026-10-30) -----------------------
# Five of ten files down and the torrent Completed; ticking the other five
# recorded the choice and nothing more. aria2 dropped the control file as the
# torrent completed, so the files on disk are taken back by a hash check and
# only the rest is fetched, in the folder the rest already is in.
def test_files_ticked_after_it_finished_are_fetched(pack, daemon, tmp_path):
    from queue_manager import QueueManager
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(pack["torrent"], str(out / "Pack.torrent"))
    t.selected_files = "1"
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    first = out / "Pack" / "first.bin"
    assert first.read_bytes() == pack["payload"][:4 * PIECE]

    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    q.shutdown()
    q.tasks.append(t)
    q.change_torrent_files(t.id, "1,2")             # second.bin ticked
    assert t.status == T.QUEUED, t.status
    _run(t)
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert (out / "Pack" / "second.bin").read_bytes() == pack["payload"][4 * PIECE:]
    assert first.read_bytes() == pack["payload"][:4 * PIECE]
    assert t.total_size == 8 * PIECE


def test_in_order_fetches_the_file_from_its_start(tmp_path, daemon, monkeypatch):
    """"Download in order": with the head moved on as the file fills, the
    pieces come from the start - half of them here means most of the first
    half."""
    payload = os.urandom(12 * 1024 * 1024)             # 48 pieces
    gen = _swarm(tmp_path, "Movie.bin", payload)
    sw = next(gen)
    monkeypatch.setattr(torrent, "IN_ORDER_MIN", 2 * 1024 * 1024)        # 8 pieces
    monkeypatch.setattr(torrent, "IN_ORDER_SECONDS", 4)
    monkeypatch.setattr(torrent, "IN_ORDER_TAIL", PIECE)
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(sw["torrent"], str(out / "Movie.torrent"))
    t.in_order = True
    seen = {}

    def watch():
        def half():
            have = torrent.pieces_have(t.tor_bitfield, 48)
            for at in (24, 36):
                if sum(have) >= at and at not in seen:
                    seen[at] = (have + [False]).index(False)
            return 36 in seen
        _wait(half, 60)

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(1024 * 1024)
    try:
        threading.Thread(target=watch, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
        try:
            next(gen)
        except StopIteration:
            pass
    assert t.status == T.COMPLETED, (t.status, t.error)
    assert (out / "Movie.bin").read_bytes() == payload
    # block by block (measured: 16-31 at half, 28-31 at three quarters);
    # without it the start stayed nearly empty
    # (CI's slower Windows runner, 2026-11-10: {24: 20, 36: 20} - the head
    # stepped on late; still a third of the file in order, where without it
    # the start stays nearly empty)
    assert seen.get(24, 0) >= 12 and seen.get(36, 0) >= 16, seen


def test_settings_saved_while_it_runs_reach_the_real_engine(daemon, monkeypatch):
    """aria2 took the upload cap, seeding and preview only on its command line,
    as it started: changed in Settings, they did nothing until a restart
    (2026-11-03). Read back from the running daemon."""
    daemon.ensure()
    for k, v in (("MAX_UPLOAD_BPS", 100 * 1024), ("SEED_ENABLED", True),
                 ("SEED_RATIO", 2.0), ("SEED_MINUTES", 0), ("TORRENT_PREVIEW", True)):
        monkeypatch.setattr(utils, k, v)
    daemon.apply_preferences()
    got = daemon.call("aria2.getGlobalOption")
    assert (got["max-overall-upload-limit"], got["seed-ratio"], got["seed-time"],
            got["bt-prioritize-piece"]) == (str(100 * 1024), "2", torrent.SEED_TIME_NONE,
                                            "head,tail")
    for k, v in (("MAX_UPLOAD_BPS", 0), ("SEED_ENABLED", False), ("TORRENT_PREVIEW", False)):
        monkeypatch.setattr(utils, k, v)
    daemon.apply_preferences()
    got = daemon.call("aria2.getGlobalOption")
    assert (got["max-overall-upload-limit"], got["seed-time"],
            got.get("bt-prioritize-piece")) == ("0", "0", "")


def test_pre_allocation_and_the_proxy_reach_the_real_engine_and_a_bad_proxy_stops_nothing(
        daemon, monkeypatch):
    """Measured on 1.37.0 (2026-11-04): file-allocation and all-proxy are
    taken by a running daemon; a socks5:// proxy is refused, and it used to
    take the upload cap down with it, sent in one call."""
    daemon.ensure()
    proxy = "http://127.0.0.1:9"
    monkeypatch.setattr(utils, "PREALLOCATE", True)
    monkeypatch.setattr(utils, "PROXY_TORRENTS", True)
    monkeypatch.setattr(utils, "PROXIES", {"http": proxy, "https": proxy})
    daemon.apply_preferences()
    got = daemon.call("aria2.getGlobalOption")
    assert (got["file-allocation"], got["all-proxy"].rstrip("/")) == ("falloc", proxy)
    monkeypatch.setattr(utils, "PROXIES", {"http": "socks5://127.0.0.1:9",
                                           "https": "socks5://127.0.0.1:9"})
    monkeypatch.setattr(utils, "MAX_UPLOAD_BPS", 77 * 1024)
    daemon.apply_preferences()
    assert daemon.call("aria2.getGlobalOption")["max-overall-upload-limit"] == str(77 * 1024)


def test_the_listen_port_in_use_is_the_running_engines(daemon, monkeypatch):
    daemon.ensure()
    started = utils.LISTEN_PORT
    monkeypatch.setattr(utils, "LISTEN_PORT", _free_port())
    assert torrent.listen_port() == started, "aria2 does not move to a new port"


def test_a_real_control_file_names_its_torrent(swarm, daemon, tmp_path):
    """cleanup_artifacts tells another torrent's control file of the same
    name by the infohash in it (list #15): read from one aria2 wrote."""
    out = tmp_path / "downloads"
    out.mkdir()
    t = T.DownloadTask(swarm["torrent"], str(out / "Payload.torrent"))

    def pause_when_started():
        _wait(lambda: t.downloaded >= PIECE)
        t.request_pause()

    was = utils.global_limiter.limit_bps
    utils.global_limiter.set_limit(256 * 1024)
    try:
        threading.Thread(target=pause_when_started, daemon=True).start()
        _run(t)
    finally:
        utils.global_limiter.set_limit(was)
    assert t.status == T.PAUSED, (t.status, t.error)
    ctl = out / "Payload.bin.aria2"
    assert torrent.control_infohash(str(ctl)) == torrent.task_infohash(t) != ""


def test_the_engine_is_not_started_with_a_socks_proxy_set(daemon, monkeypatch):
    """aria2 takes http proxies only (--all-proxy=socks5://... exits 28).
    b11881e started it without the proxy: torrents then connected straight
    from this address while Settings showed one. Now there is no daemon at
    all, and the torrent says why (2026-11-10)."""
    monkeypatch.setattr(utils, "PROXY_TORRENTS", True)
    monkeypatch.setattr(utils, "PROXIES", {"http": "socks5://127.0.0.1:9",
                                           "https": "socks5://127.0.0.1:9"})
    assert daemon.ensure() is False
    assert not daemon.pid and daemon._proc is None, "an aria2c was started"
    monkeypatch.setattr(utils, "PROXIES", None)             # the proxy cleared in Settings
    assert daemon.ensure() is True
