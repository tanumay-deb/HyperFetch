"""A connection that finishes its part takes half of the slowest one.

The file was cut into fixed parts at the start, and each thread streamed its
own to the end: a download waited on its slowest part while the others' threads
had nothing to do. Measured (scratchpad engine_bench): 32 MiB on 8 connections
at 1 MiB/s, 4.2 s; the same with one connection at a quarter of that, 16.2 s.
Now a thread whose part is done takes the second half of the part with the
most time left, and a crawling connection's part is the first split
(specs/2026-12-17-http-engine-improvements-design.md, part C).
"""
import threading
import time

import pytest

import downloader
import task as T
from downloader import Downloader

MiB = 1024 * 1024


def _engine(parts, live, rates, total=None):
    """A Downloader over made-up parts: [(start, end, downloaded)]."""
    total = total or (parts[-1][1] + 1)
    t = T.DownloadTask("http://x.test/f.bin", "f.bin", total_size=total)
    t.segments = []
    for i, (a, b, done) in enumerate(parts):
        s = T.Segment(i, a, b)
        s.downloaded = done
        t.segments.append(s)
    d = Downloader(t, segments=len(parts))
    d._owned = set(range(len(parts)))         # a thread holds each part
    d._live_parts = set(live)
    d._rates = dict(rates)
    return t, d


def test_the_part_with_the_most_time_left_is_split():
    # part 0: 8 MiB left at 4 MiB/s = 2 s; part 1: 3 MiB left at 0.5 MiB/s = 6 s
    t, d = _engine([(0, 16 * MiB - 1, 8 * MiB), (16 * MiB, 20 * MiB - 1, MiB)],
                   live={0, 1}, rates={0: 4 * MiB, 1: MiB // 2})
    new = d._steal()
    assert new is not None and new.index == 2
    old = t.segments[1]
    pos = old.start + old.downloaded
    assert new.start == old.end + 1 and new.end == 20 * MiB - 1
    assert new.start - pos >= downloader.MIN_SPLIT
    assert new.start == pos + (20 * MiB - pos) // 2


def test_a_faster_connection_takes_more_of_a_slow_part():
    """Cut where both finish together: from a part at 0.5 MiB/s, a thread
    that ran at 1.5 MiB/s takes three quarters."""
    t, d = _engine([(0, 8 * MiB - 1, 0)], live={0}, rates={0: MiB // 2})
    new = d._steal(speed=3 * MiB // 2)
    assert new.start == 2 * MiB and new.end == 8 * MiB - 1


@pytest.mark.parametrize("parts,live,rates", [
    ([(0, 3 * MiB - 1, 2 * MiB + MiB // 4)], {0}, {0: 1024}),    # 0.75 MiB left
    ([(0, 8 * MiB - 1, 0)], {0}, {0: 8 * MiB}),                  # 1 s left
    ([(0, 8 * MiB - 1, 0)], set(), {0: 1024}),                   # not streaming
    ([(0, 8 * MiB - 1, 0)], {0}, {}),                            # no speed yet
])
def test_nothing_is_split_that_is_nearly_done_or_not_going(parts, live, rates):
    _, d = _engine(parts, live, rates)
    assert d._steal() is None


def test_a_part_waiting_to_start_comes_before_any_split():
    """A server's limit or a line keeps parts waiting at the gate: a thread
    that finished hands its slot to them, it does not take a half."""
    _, d = _engine([(0, 8 * MiB - 1, 0), (8 * MiB, 16 * MiB - 1, 0)],
                   live={0}, rates={0: 1024})
    assert d._steal() is None


def test_a_list_saved_mid_split_still_covers_the_file():
    """The new part goes into the list before the old one is cut short: saved
    between the two, a range is in two parts (fetched twice), never in none."""
    t, d = _engine([(0, 16 * MiB - 1, 0)], live={0}, rates={0: 1024})
    seen = []

    class Watched(list):
        def append(self, item):
            super().append(item)
            covered = set()
            for s in self:
                covered.add((s.start, s.end))
            ends = sorted(covered)
            seen.append(all(any(a <= x <= b for a, b in ends)
                            for x in (0, 8 * MiB, 16 * MiB - 1)))
    t.segments = Watched(t.segments)
    assert d._steal() is not None
    assert seen == [True]


def test_a_slow_connection_does_not_hold_the_download_up(media_server, make_payload,
                                                         tmp_path):
    """16 MiB in 4 parts at 1 MiB/s each, the third connection at a quarter
    of that: the old code waits 16 s on that part (4 MiB at 256 KiB/s); the
    best any split can do is about 5 s."""
    data = media_server.put("f.bin", make_payload(16 * MiB))
    media_server.rate = MiB
    media_server.rates = {2: MiB // 4}
    t = T.DownloadTask(media_server.url("f.bin"), str(tmp_path / "f.bin"))
    began = time.monotonic()
    Downloader(t, segments=4).run()
    took = time.monotonic() - began
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert len(t.segments) > 4
    assert took < 8, took


def test_a_split_download_pauses_and_resumes_whole(media_server, make_payload, tmp_path):
    data = media_server.put("f.bin", make_payload(16 * MiB))
    media_server.rate = MiB
    media_server.rates = {2: MiB // 4}
    t = T.DownloadTask(media_server.url("f.bin"), str(tmp_path / "f.bin"))
    run = threading.Thread(target=Downloader(t, segments=4).run)
    run.start()
    deadline = time.monotonic() + 15
    while len(t.segments) <= 4 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(t.segments) > 4, "nothing was split"
    t.request_pause()
    run.join(15)
    assert t.status == T.PAUSED
    back = T.DownloadTask.from_dict(t.to_dict())
    media_server.rates = {}
    Downloader(back, segments=4).run()
    assert back.status == T.COMPLETED, back.error
    assert open(back.save_path, "rb").read() == data
