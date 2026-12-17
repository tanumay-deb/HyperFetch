"""A download's saved progress never claims bytes the disk does not have.

Each chunk is flushed to Windows, not forced to disk, while the download list
is (utils.write_durably). After a power cut the list could count bytes Windows
had not written yet; the temp file is sparse, so they read back as zeros and
the download finished Completed with holes in it. The engine now forces the
file to disk every FLUSH_EVERY seconds and as a run ends, and the list saves
each part only as far as the last forced write
(specs/2026-12-17-http-engine-improvements-design.md, part A).
"""
import threading
import time

import pytest

import downloader
import task as T
from downloader import Downloader

SIZE = 4 * 1024 * 1024


def test_a_part_the_engine_never_ran_saves_as_it_reads():
    t = T.DownloadTask("http://x.test/a.bin", "a.bin", total_size=2048)
    t.segments = [T.Segment(0, 0, 2047)]
    t.segments[0].downloaded = 1024
    row = t.to_dict()
    assert row["segments"][0]["downloaded"] == 1024 and row["downloaded"] == 1024


def test_a_part_saves_only_what_was_forced_to_disk():
    t = T.DownloadTask("http://x.test/a.bin", "a.bin", total_size=4096)
    t.segments = [T.Segment(0, 0, 2047), T.Segment(1, 2048, 4095)]
    t.segments[0].downloaded, t.segments[0].saved = 2000, 1500
    t.segments[1].downloaded, t.segments[1].saved = 900, 900
    t.downloaded = 2900
    row = t.to_dict()
    assert [s["downloaded"] for s in row["segments"]] == [1500, 900]
    assert row["downloaded"] == 2400
    back = T.DownloadTask.from_dict(row)
    assert [(s.downloaded, s.saved) for s in back.segments] == [(1500, 1500), (900, 900)]


def _slow_run(media_server, make_payload, tmp_path, monkeypatch, flush_every):
    data = media_server.put("f.bin", make_payload(SIZE))
    media_server.rate = 1024 * 1024                  # 4 parts: about a second each
    monkeypatch.setattr(downloader, "FLUSH_EVERY", flush_every)
    synced = []
    real = downloader.os.fsync
    monkeypatch.setattr(downloader.os, "fsync",
                        lambda fd: (synced.append(time.monotonic()), real(fd))[1])
    t = T.DownloadTask(media_server.url("f.bin"), str(tmp_path / "f.bin"))
    return t, data, synced


def test_nothing_is_saved_as_downloaded_before_it_is_forced_to_disk(
        media_server, make_payload, tmp_path, monkeypatch):
    t, data, synced = _slow_run(media_server, make_payload, tmp_path, monkeypatch, 3600)
    rows = []
    run = threading.Thread(target=Downloader(t, segments=4).run)
    run.start()
    deadline = time.monotonic() + 30
    while run.is_alive() and time.monotonic() < deadline:
        if t.downloaded > SIZE // 4 and not synced:
            rows.append((t.downloaded, t.to_dict()))
        time.sleep(0.05)
    run.join(30)
    assert t.status == T.COMPLETED and open(t.save_path, "rb").read() == data
    assert rows, "no moment between the first bytes and the first forced write"
    for written, row in rows:
        assert written > 0 and row["downloaded"] == 0
        assert all(s["downloaded"] == 0 for s in row["segments"])
    assert synced                                    # forced once as the run ended


def test_the_file_is_forced_to_disk_every_few_seconds_and_at_a_pause(
        media_server, make_payload, tmp_path, monkeypatch):
    t, data, synced = _slow_run(media_server, make_payload, tmp_path, monkeypatch, 0.2)
    run = threading.Thread(target=Downloader(t, segments=4).run)
    run.start()
    deadline = time.monotonic() + 10
    while t.downloaded < SIZE // 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    t.request_pause()
    run.join(30)
    assert t.status == T.PAUSED
    assert len(synced) >= 2
    assert all(s.saved == s.downloaded for s in t.segments)
    assert t.to_dict()["downloaded"] == t.downloaded > 0
