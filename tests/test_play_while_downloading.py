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
