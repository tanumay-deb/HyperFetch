"""Unticking files in the Files tab must stick.

It did not: change_torrent_files returned early unless the torrent happened to
be running, and stored nothing — so closing the drawer lost the choice, and the
next start selected everything again.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

import aria2d
import task as T
import torrent
import utils
from queue_manager import QueueManager
from test_aria2d import _FakeDaemon, _drive_with


def _q_with(task):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    q.shutdown()
    q.tasks.append(task)
    return q


def _task():
    return T.DownloadTask("magnet:?xt=urn:btih:abc&dn=Show", "C:/dl/x",
                          filename="Show")


def test_the_choice_is_recorded_even_when_nothing_is_running():
    """The old code returned early with no gid and stored nothing at all."""
    t = _task()
    q = _q_with(t)
    q.change_torrent_files(t.id, "1,3,5")
    assert t.selected_files == "1,3,5"


def test_a_running_torrent_is_told_immediately(monkeypatch):
    t = _task()
    t.gid = "livegid"
    q = _q_with(t)
    sent = []

    class _D:
        def call(self, method, *params, **kw):
            sent.append((method, params))
            return {}

    monkeypatch.setattr(aria2d, "DAEMON", _D())
    q.change_torrent_files(t.id, "2,4")
    assert t.selected_files == "2,4"
    assert _soon(lambda: sent), "aria2 was never told"     # off the window's thread (B32)
    assert sent[0][0] == "aria2.changeOption"
    assert sent[0][1][1] == {"select-file": "2,4"}


def _soon(cond, timeout=5.0):
    import time
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def test_a_busy_engine_never_holds_the_window(monkeypatch):
    """The Files tab's tick ran on the window's thread and waited for aria2 -
    up to 15 s a call, more behind the daemon's lock: a torrent hash-checking
    froze the window when a file of another was unticked (B32). Two quick
    ticks still leave aria2 with the newer choice."""
    import time
    t = _task()
    t.gid = "livegid"
    q = _q_with(t)
    sent = []

    class _Slow:
        def call(self, method, *params, **kw):
            time.sleep(0.5)
            sent.append(params[1]["select-file"])
            return {}

    monkeypatch.setattr(aria2d, "DAEMON", _Slow())
    began = time.monotonic()
    q.change_torrent_files(t.id, "1,2")
    q.change_torrent_files(t.id, "2")
    assert time.monotonic() - began < 0.3, "the window waited for aria2"
    assert _soon(lambda: len(sent) == 2)
    assert sent[-1] == "2", "an older choice reached aria2 last: %r" % sent


def test_the_choice_is_re_applied_on_the_next_start(tmp_path, monkeypatch):
    """A paused torrent used to come back with everything selected: aria2 only
    ever knew about the selection through a live changeOption."""
    payload = str(tmp_path / "Movie.mkv")
    open(payload, "w").close()
    daemon = _FakeDaemon([
        {"status": "complete", "completedLength": "1000", "totalLength": "1000",
         "files": [{"path": payload}]},
    ])
    t = T.DownloadTask("magnet:?xt=urn:btih:abc&dn=Movie",
                       str(tmp_path / "download.bin"))
    t.selected_files = "1,4,7"
    _drive_with(tmp_path, monkeypatch, daemon, task=t)
    adds = [p for m, p in daemon.calls
            if m in ("aria2.addUri", "aria2.addTorrent")]
    assert adds and adds[0][-1].get("select-file") == "1,4,7"


def test_no_selection_means_every_file(tmp_path, monkeypatch):
    """aria2 reads an absent select-file as 'all', which is what we want — but
    it must not be sent as an empty string."""
    payload = str(tmp_path / "Movie.mkv")
    open(payload, "w").close()
    daemon = _FakeDaemon([
        {"status": "complete", "completedLength": "1000", "totalLength": "1000",
         "files": [{"path": payload}]},
    ])
    _drive_with(tmp_path, monkeypatch, daemon)
    adds = [p for m, p in daemon.calls
            if m in ("aria2.addUri", "aria2.addTorrent")]
    assert "select-file" not in adds[0][-1]


def test_the_choice_survives_save_and_restore():
    t = _task()
    t.selected_files = "1,2,9"
    restored = T.DownloadTask.from_dict(t.to_dict())
    assert restored.selected_files == "1,2,9"


# ---- the drawer shows the choice, not aria2's last report ------------------------
# Reported 2026-10-29 on 2.8.4: untick files, open the drawer again - every
# box ticked. The choice was kept (selected_files); the boxes were drawn from
# file_progress, aria2's last report, read once a minute while running and
# never while paused - or, with no report yet, every file ticked.
def _drawer_for(t):
    from PySide6.QtWidgets import QApplication, QWidget
    from gui2.details_drawer import DetailsDrawer
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.queue = _q_with(t)
    d = DetailsDrawer(host)
    d._host_ref = host                     # or the host is collected, and the drawer with it
    d.open_for(t)
    app.processEvents()
    return d


def _boxes(d):
    return [cb.isChecked() for _i, cb, _s in sorted(d._file_row_widgets, key=lambda w: w[0])]


def test_an_unticked_file_is_unticked_when_the_drawer_opens_again(tmp_path):
    t = _task()
    t.status = T.PAUSED
    t.file_progress = [{"index": i, "path": str(tmp_path / ("e%d.mkv" % i)), "length": 10,
                        "completed": 0, "selected": True} for i in (1, 2, 3)]
    t.save_path = str(tmp_path / "magnet_.bin")
    d = _drawer_for(t)
    d._file_row_widgets[1][1].setChecked(False)
    assert t.selected_files == "1,3"
    d.close_drawer()
    d.open_for(t)
    assert _boxes(d) == [True, False, True]


def test_the_choice_shows_before_aria2_has_reported_any_file(tmp_path):
    t = _task()
    t.status = T.PAUSED
    t.files = [["Show/e1.mkv", 10], ["Show/e2.mkv", 10], ["Show/e3.mkv", 10]]
    t.selected_files = "2"
    d = _drawer_for(t)
    assert _boxes(d) == [False, True, False]


# ---- a paused torrent's size and progress follow the choice (asked 2026-10-29) ---
# aria2 works them out only while it runs, so after unticking files the card
# kept the old size and percent until the next start.
def _two_files(status):
    t = _task()
    t.status = status
    t.file_progress = [{"index": 1, "path": "a", "length": 600, "completed": 300, "selected": True},
                       {"index": 2, "path": "b", "length": 400, "completed": 100, "selected": True}]
    t.total_size, t.downloaded = 1000, 400
    return t


def test_a_paused_torrents_size_and_progress_follow_the_choice():
    t = _two_files(T.PAUSED)
    q = _q_with(t)
    q.change_torrent_files(t.id, "1")
    assert (t.total_size, t.downloaded) == (600, 300)
    q.change_torrent_files(t.id, "1,2")
    assert (t.total_size, t.downloaded) == (1000, 400)


def test_one_that_never_ran_takes_its_size_from_the_file_list():
    t = _task()
    t.status = T.QUEUED
    t.files = [["Show/a.mkv", 600], ["Show/b.mkv", 400]]
    t.total_size = 1000
    _q_with(t).change_torrent_files(t.id, "2")
    assert (t.total_size, t.downloaded) == (400, 0)


def test_a_running_one_is_left_to_aria2(monkeypatch):
    t = _two_files(T.DOWNLOADING)
    t.gid = "livegid"

    class _D:
        def call(self, method, *params, **kw):
            return {}

    monkeypatch.setattr(aria2d, "DAEMON", _D())
    _q_with(t).change_torrent_files(t.id, "1")
    assert (t.total_size, t.downloaded) == (1000, 400)


# ---- files ticked after it finished (reported 2026-10-30) ------------------------
# Five of ten files down and the torrent Completed; ticking the other five
# recorded the choice and nothing more: nothing ran, and the Files tab showed
# them at 100%, because a finished torrent's ticked files read whole.
def _finished(selected):
    t = _task()
    t.status = T.COMPLETED
    t.selected_files = selected
    # aria2's numbers are read once a minute: these are from before the end
    t.file_progress = [{"index": n, "path": "f%d" % n, "length": 100, "completed": c,
                        "selected": True} for n, c in ((1, 40), (2, 100), (3, 0), (4, 0))]
    t.total_size = t.downloaded = 200
    return t


def test_files_ticked_after_it_finished_are_fetched():
    t = _finished("1,2")
    q = _q_with(t)
    q.change_torrent_files(t.id, "1-4")
    assert t.status == T.QUEUED and t in q._heap
    # aria2 dropped its control file as it completed, and takes the files
    # back only through a hash check: without one it refuses them
    assert t.force_recheck
    assert (t.total_size, t.downloaded) == (400, 200)


def test_the_files_tab_shows_them_at_what_they_have():
    from gui2.details_drawer import DetailsDrawer
    t = _finished("1,2")
    _q_with(t).change_torrent_files(t.id, "1-4")
    assert [c for _rel, _len, c, _sel in DetailsDrawer._live_file_entries(t)] == [100, 100, 0, 0]


def test_unticking_files_of_a_finished_one_fetches_nothing():
    t = _finished("1,2")
    q = _q_with(t)
    q.change_torrent_files(t.id, "2")
    assert t.status == T.COMPLETED and not getattr(t, "force_recheck", False)
    assert t not in q._heap


def test_a_seeding_one_is_stopped_first(monkeypatch):
    """Its run still polls aria2: the queue stops it and starts the new one
    when it has ended (run_again). The old registration is not told the new
    choice - the new run drops it and adds the torrent afresh."""
    t = _finished("1,2")
    t.gid = "seedgid"
    t._worker_alive = True
    sent = []

    class _D:
        def call(self, method, *params, **kw):
            sent.append(method)
            return {}

    monkeypatch.setattr(aria2d, "DAEMON", _D())
    _q_with(t).change_torrent_files(t.id, "1-4")
    assert t.pause_requested and t._run_again
    assert sent == []
