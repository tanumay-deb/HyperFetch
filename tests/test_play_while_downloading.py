"""Play while downloading (specs/2026-12-27-play-while-downloading-design.md):
a plain download fetched from its start in order, an MP4's end index early.

Before it, the file was cut into 8-32 parts fetched side by side, and its
start was whole only when the first part was, about 1/8 of the way through.
"""
import struct
import threading
import time

import pytest

import downloader
import task as T
from downloader import Downloader

MiB = 1024 * 1024


def _task(parts, total):
    t = T.DownloadTask("http://x.test/v.mp4", "v.mp4", total_size=total)
    t.segments = []
    for i, (a, b, done) in enumerate(parts):
        s = T.Segment(i, a, b)
        s.downloaded = done
        t.segments.append(s)
    return t


# ------------------------------------------------- the whole part from the start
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
    t = _task([(0, 9, 0)], 10)
    t.play_index = (5, 9)
    assert "play_index" not in t.to_dict()
    assert T.DownloadTask.from_dict(t.to_dict()).play_index is None


# ------------------------------------------------------- where an MP4's index is
def box(kind, body=b"", size=None):
    return struct.pack(">I", size if size is not None else 8 + len(body)) + kind + body


FTYP = box(b"ftyp", b"isom" + b"\0" * 12)          # 24 bytes


def test_an_index_after_the_media_is_found():
    head = FTYP + box(b"mdat", size=8 + 1000)
    assert downloader.mp4_index_range(head, 24 + 1008 + 500) == (24 + 1008, 24 + 1008 + 499)


def test_a_64_bit_media_size_is_read():
    mdat = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + 5000)
    assert downloader.mp4_index_range(FTYP + mdat, 24 + 5016 + 300) == (24 + 5016, 24 + 5016 + 299)


@pytest.mark.parametrize("head", [
    FTYP + box(b"moov", b"\0" * 40) + box(b"mdat", size=9000),       # index first
    FTYP + box(b"moov", b"\0" * 8) + box(b"moof", b"\0" * 8),        # fragmented
    FTYP + box(b"mdat", size=0),                                    # media to the end
    b"\x1aE\xdf\xa3 not an mp4",                                    # Matroska
    FTYP + box(b"free", size=10 ** 6),                              # media past the head
])
def test_no_index_to_fetch(head):
    assert downloader.mp4_index_range(head, 10 ** 7) is None


def test_an_index_reaching_past_the_file_is_none():
    assert downloader.mp4_index_range(FTYP + box(b"mdat", size=8 + 1000), 24 + 1008) is None


# ------------------------------------------------------------- blocks in order
def _engine(parts, owned, live=(), rates=None, total=None):
    """A Downloader over made-up parts [(start, end, downloaded)]; `owned`
    = the parts a thread holds."""
    total = total or (parts[-1][1] + 1)
    t = _task(parts, total)
    d = Downloader(t, segments=len(parts))
    d._owned = set(owned)
    d._live_parts = set(live)
    d._rates = dict(rates or {})
    return t, d


def _run(t, segments=4):
    run = threading.Thread(target=Downloader(t, segments=segments).run, daemon=True)
    run.start()
    return run


def _sample(t, run, until, timeout=30):
    """Poll a running download until `until(t)`; returns what front() was."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and run.is_alive():
        if until(t):
            return t.front()
        time.sleep(0.02)
    raise AssertionError("never got there: %d of %d" % (t.downloaded, t.total_size))


def test_block_size():
    assert downloader.block_size(100 * MiB) == MiB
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


def test_blocks_start_small_and_double(monkeypatch):
    """A run's first blocks are 1 MiB, then each twice the last, up to
    block_size(): 4 connections each on 4 MiB brought the start in one
    16 MiB lump after 16 s on a slow line."""
    t, d = _engine([(0, MiB - 1, 0), (MiB, 2048 * MiB - 1, 0)], owned={0}, total=2048 * MiB)
    t.in_order = True
    sizes = []
    for _ in range(6):
        seg = d._take_waiting()
        sizes.append(seg.size // MiB)
        d._owned.discard(seg.index)
        seg.downloaded = seg.size
    assert sizes == [1, 2, 4, 8, 8, 8]          # block_size(2 GiB) = 8 MiB


def test_without_in_order_a_waiting_part_is_taken_whole():
    t, d = _engine([(0, MiB - 1, 0), (MiB, 40 * MiB - 1, 0)], owned={0}, total=40 * MiB)
    assert (d._take_waiting().end, len(t.segments)) == (40 * MiB - 1, 2)


def test_more_parts_than_connections_start_only_that_many_threads(
        media_server, make_payload, tmp_path, monkeypatch):
    """20 saved parts of 1 MiB on 4 connections: the old code started a
    thread per part, and the 16 extra ones waited at the connection gate."""
    import utils
    data = media_server.put("v.bin", make_payload(20 * MiB))
    media_server.rate = 8 * MiB
    t = T.DownloadTask(media_server.url("v.bin"), str(tmp_path / "v.bin"),
                       total_size=20 * MiB)
    t.segments = [T.Segment(i, i * MiB, (i + 1) * MiB - 1) for i in range(20)]
    utils.allocate_file(utils.temp_download_path(t), 20 * MiB)
    running, most, lock = [0], [0], threading.Lock()
    real = Downloader._parts

    def counted(self, seg):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        try:
            return real(self, seg)
        finally:
            with lock:
                running[0] -= 1
    monkeypatch.setattr(Downloader, "_parts", counted)
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert most[0] == 4


def test_in_order_the_start_is_whole_first(media_server, make_payload, tmp_path, monkeypatch):
    """32 MiB on 4 connections: half way, the old code had about 4 MiB whole
    from the start (each of 4 parts half done)."""
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    data = media_server.put("v.mp4", make_payload(32 * MiB))
    media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    t.in_order = True
    run = _run(t)
    front = _sample(t, run, lambda t: t.downloaded >= 16 * MiB)
    run.join(30)
    assert front >= 12 * MiB, front
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data


def test_a_slow_front_is_helped(media_server, make_payload, tmp_path, monkeypatch):
    """The first answer crawls (128 KiB/s) while the others run at 2 MiB/s:
    without help the start stays at what that one connection brings."""
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    data = media_server.put("v.mp4", make_payload(32 * MiB))
    media_server.rate = 2 * MiB
    media_server.rates = {0: 128 * 1024}
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    t.in_order = True
    run = _run(t)
    front = _sample(t, run, lambda t: t.downloaded >= 12 * MiB)
    run.join(30)
    assert front >= 4 * MiB, front
    assert any(0 < s.start < MiB for s in t.segments), "the front was never split"
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data


def test_a_small_file_in_order_downloads_as_a_normal_one(media_server, make_payload, tmp_path):
    data = media_server.put("v.mp4", make_payload(6 * MiB))
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    t.in_order = True
    Downloader(t, segments=8).run()
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert all(s.size >= 1 for s in t.segments)


def test_in_order_pauses_and_resumes_whole(media_server, make_payload, tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    data = media_server.put("v.mp4", make_payload(24 * MiB))
    media_server.rate = MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    t.in_order = True
    run = _run(t)
    _sample(t, run, lambda t: len(t.segments) > 6)
    t.request_pause()
    run.join(15)
    assert t.status == T.PAUSED
    back = T.DownloadTask.from_dict(t.to_dict())
    assert back.in_order
    media_server.rate = 8 * MiB
    Downloader(back, segments=4).run()
    assert back.status == T.COMPLETED, back.error
    assert open(back.save_path, "rb").read() == data


# ----------------------------------------- switched on mid-run; the MP4 index
def _mp4_with_index_at_end(make_payload, total, index=MiB):
    """ftyp, then media up to `index` before the end, then the index."""
    media = total - index - 24
    data = (FTYP + struct.pack(">I", media) + b"mdat" + make_payload(media - 8)
            + struct.pack(">I", index) + b"moov" + make_payload(index - 8))
    assert len(data) == total
    return data


def test_switched_on_mid_run_the_front_fills(media_server, make_payload, tmp_path, monkeypatch):
    """Started as a normal download (4 parts of 8 MiB): the parts are cut a
    block past where they are, and the threads go back to the front."""
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    data = media_server.put("v.mp4", make_payload(32 * MiB))
    media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    run = _run(t)
    _sample(t, run, lambda t: t.downloaded >= 4 * MiB)
    t.in_order = True
    front = _sample(t, run, lambda t: t.downloaded >= 20 * MiB)
    run.join(30)
    assert front >= 10 * MiB, front
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data


def test_an_mp4_index_at_the_end_comes_early(media_server, make_payload, tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "BLOCK_MIN", MiB)
    total = 32 * MiB
    data = media_server.put("v.mp4", _mp4_with_index_at_end(make_payload, total))
    media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    t.in_order = True
    run = _run(t)
    front = _sample(t, run, lambda t: t.has_bytes(total - MiB, total - 1))
    run.join(30)
    assert t.play_index == (total - MiB, total - 1)
    assert front < 8 * MiB, front
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data


def test_an_mp4_from_a_server_without_ranges_says_where_its_index_is(
        media_server, make_payload, tmp_path):
    total = 8 * MiB
    data = media_server.put("v.mp4", _mp4_with_index_at_end(make_payload, total))
    media_server.no_range.add("v.mp4")
    media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mp4"), str(tmp_path / "v.mp4"))
    run = _run(t)
    _sample(t, run, lambda t: t.play_index is not None)
    run.join(30)
    assert t.play_index == (total - MiB, total - 1)
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data


def test_a_name_that_is_not_mp4_needs_no_index(media_server, make_payload, tmp_path):
    media_server.put("v.mkv", make_payload(8 * MiB))
    media_server.rate = 2 * MiB
    t = T.DownloadTask(media_server.url("v.mkv"), str(tmp_path / "v.mkv"))
    run = _run(t)
    _sample(t, run, lambda t: t.play_index is not None)
    run.join(30)
    assert t.play_index is False
    assert t.status == T.COMPLETED, t.error


def test_switched_on_mid_run_a_big_file_is_cut_one_small_block_ahead():
    """Play now on a normal 2 GiB download: each connection fetched a whole
    block_size (8 MiB) more of its far part before coming to the front."""
    t, d = _engine([(0, 1024 * MiB - 1, 3 * MiB), (1024 * MiB, 2048 * MiB - 1, 5 * MiB)],
                   owned={0, 1}, live={0, 1}, total=2048 * MiB)
    t.in_order = True
    d._recut_for_order()
    assert t.segments[0].end == 4 * MiB - 1
    assert t.segments[1].end == 1024 * MiB + 6 * MiB - 1
    assert sorted((s.start, s.end) for s in t.segments[2:]) == [
        (4 * MiB, 1024 * MiB - 1), (1030 * MiB, 2048 * MiB - 1)]
