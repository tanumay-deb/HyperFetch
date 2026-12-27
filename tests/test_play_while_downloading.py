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
