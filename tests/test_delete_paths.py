"""What "also delete from disk" actually removes.

save_path alone is wrong for torrents: it stays at the placeholder the task was
created with (…\Downloads\download.bin) until the download COMPLETES, so for
anything paused or unfinished it names a file that never existed — and the real
payload, a folder beside it named after the torrent, was left on disk while the
app reported success.
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import task as T
from gui2.app_shortcuts import ShortcutsMixin as S


def _task(save_path, filename):
    t = T.DownloadTask("magnet:?xt=urn:btih:abc", save_path, filename=filename)
    return t


def test_the_torrent_payload_folder_is_found(tmp_path):
    """The real case from the user's machine."""
    payload = tmp_path / "Hannibal.S01.1080p"
    payload.mkdir()
    (payload / "ep1.mkv").write_bytes(b"x" * 10)
    (tmp_path / "Hannibal.S01.1080p.aria2").write_bytes(b"ctl")   # aria2's, while unfinished
    t = _task(str(tmp_path / "download.bin"), "Hannibal.S01.1080p")
    assert S._payload_paths(t) == [str(payload)]


def test_a_plain_file_download_is_found(tmp_path):
    f = tmp_path / "a.zip"
    f.write_bytes(b"x")
    t = _task(str(f), "a.zip")
    t.status = T.COMPLETED
    assert S._payload_paths(t) == [str(f)]


def test_nothing_on_disk_returns_nothing(tmp_path):
    t = _task(str(tmp_path / "download.bin"), "Never.Downloaded")
    assert S._payload_paths(t) == []


def test_placeholder_names_are_never_joined(tmp_path):
    """"torrent" is the engine's own placeholder — a folder of that name in the
    download dir would not be this download's payload."""
    (tmp_path / "torrent").mkdir()
    t = _task(str(tmp_path / "download.bin"), "torrent")
    assert S._payload_paths(t) == []


def test_the_download_folder_itself_is_never_a_target(tmp_path):
    """One bad join here would take every download the user has."""
    t = _task(str(tmp_path / "download.bin"), ".")
    assert S._payload_paths(t) == []
    t2 = _task(str(tmp_path / "download.bin"), "..")
    assert S._payload_paths(t2) == []


def test_a_name_escaping_the_folder_is_refused(tmp_path):
    outside = tmp_path.parent / "elsewhere"
    outside.mkdir(exist_ok=True)
    t = _task(str(tmp_path / "download.bin"), os.path.join("..", "elsewhere"))
    assert S._payload_paths(t) == []


def test_both_are_returned_when_both_exist(tmp_path):
    f = tmp_path / "download.bin"
    f.write_bytes(b"x")
    (tmp_path / "download.bin.aria2").write_bytes(b"ctl")
    payload = tmp_path / "Show.S01"
    payload.mkdir()
    (tmp_path / "Show.S01.aria2").write_bytes(b"ctl")
    t = _task(str(f), "Show.S01")
    assert sorted(S._payload_paths(t)) == sorted([str(f), str(payload)])


def test_an_unfinished_torrent_does_not_take_another_file_of_its_name(tmp_path):
    """An earlier movie.mkv where a torrent of that name was to go: aria2
    refused to start over it, and "delete from disk" on the torrent then
    deleted it (2026-11-01). The torrent's own files have aria2's control
    file beside them until it finishes."""
    theirs = tmp_path / "movie.mkv"
    theirs.write_bytes(b"an earlier download")
    t = _task(str(tmp_path / "movie.mkv"), "movie.mkv")
    t.status = T.ERROR
    assert S._payload_paths(t) == []
    (tmp_path / "movie.mkv.aria2").write_bytes(b"ctl")      # now aria2's own
    assert S._payload_paths(t) == [str(theirs)]
    t.status = T.COMPLETED                                  # finished: its own, control file or not
    (tmp_path / "movie.mkv.aria2").unlink()
    assert S._payload_paths(t) == [str(theirs)]
    t.status = T.QUEUED                                     # queued again by a Force Recheck
    assert S._payload_paths(t) == [str(theirs)], "a finished one's files were left on disk"


def test_its_files_are_read_before_the_control_file_goes(tmp_path, monkeypatch):
    """remove_task and cleanup_artifacts take aria2's control file away, and
    the files were looked up after them: a half-done torrent was left on disk."""
    import types
    import gui2.dialogs.delete as D
    payload = tmp_path / "Pack"
    payload.mkdir()
    (payload / "e1.mkv").write_bytes(b"x")
    (tmp_path / "Pack.aria2").write_bytes(b"ctl")
    t = _task(str(tmp_path / "magnet_.bin"), "Pack")
    t.status = T.PAUSED

    class Asked:
        def __init__(self, **k):
            self.deleteDisk = types.SimpleNamespace(isChecked=lambda: True)

        def exec(self):
            return True

    monkeypatch.setattr(D, "DeleteDialog", Asked)
    win = _window()
    S._delete_tasks(win, [t])
    assert _gone(payload) and not (tmp_path / "Pack.aria2").exists()


class _Asked:
    def __init__(self, **k):
        import types
        self.deleteDisk = types.SimpleNamespace(isChecked=lambda: True)

    def exec(self):
        return True


def _window(remove_task=lambda t: None):
    """What _delete_tasks needs of the window."""
    import collections
    import types
    win = types.SimpleNamespace(
        queue=types.SimpleNamespace(remove_task=remove_task, tasks=[]),
        _toasts=types.SimpleNamespace(said=[]), _deletes=collections.deque(),
        _save_state=lambda: None, refresh=lambda: None,
        _payload_paths=S._payload_paths, _remove_path=S._remove_path,
        _why_not_deleted=getattr(S, "_why_not_deleted", None))
    win._toasts.show = lambda *a, **k: win._toasts.said.append(a)
    win._delete_files = lambda jobs: S._delete_files(win, jobs)
    win._finish_deletes = lambda: S._finish_deletes(win)
    from gui2.app_actions import ActionsMixin
    win._still_moving = lambda ts: ActionsMixin._still_moving(win, ts)
    return win


def _wait_for(cond, timeout=10):
    import time
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.05)
    return cond()


def _gone(path):
    return _wait_for(lambda: not os.path.exists(path))


def test_a_running_torrents_files_are_deleted_once_its_engine_lets_go(tmp_path, monkeypatch):
    """Its engine had the files open: the window retried for 2 s, frozen, then
    said "Try again in a moment" of an entry already gone from the list
    (2026-11-04, list #2). Now the delete waits for the worker, off the
    window's thread."""
    import threading
    import time
    import gui2.dialogs.delete as D
    payload = tmp_path / "Pack"
    payload.mkdir()
    (tmp_path / "Pack.aria2").write_bytes(b"ctl")
    held = open(payload / "e1.mkv", "wb")       # as aria2 holds it while it runs
    t = _task(str(tmp_path / "magnet_.bin"), "Pack")
    t.status, t._worker_alive = T.DOWNLOADING, True

    def worker_stops():                         # the run ends a while after the cancel
        time.sleep(3)
        held.close()
        t._worker_alive = False

    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    win = _window(remove_task=lambda t: threading.Thread(target=worker_stops).start())
    t0 = time.monotonic()
    S._delete_tasks(win, [t])
    assert time.monotonic() - t0 < 0.5, "the window waited for the files"
    assert _gone(payload), "the files were left on disk"
    assert _gone(tmp_path / "Pack.aria2")
    assert _wait_for(lambda: win._deletes)         # the thread's last step
    S._finish_deletes(win)
    assert win._toasts.said == []


def test_files_that_will_not_go_are_said_once_and_not_as_try_again(tmp_path, monkeypatch):
    import gui2.dialogs.delete as D
    f = tmp_path / "a.zip"
    f.write_bytes(b"x")
    t = T.DownloadTask("https://a.example/a.zip", str(f), filename="a.zip")
    t.status = T.COMPLETED
    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    busy = PermissionError(13, "The process cannot access the file")
    busy.winerror = 32                          # what Windows says of an open file
    monkeypatch.setattr(S, "_remove_path", staticmethod(lambda p, **k: busy))
    win = _window()
    win._remove_path = S._remove_path
    S._delete_tasks(win, [t])
    assert _wait_for(lambda: win._deletes)
    S._finish_deletes(win)
    assert len(win._toasts.said) == 1
    kind, title, body = win._toasts.said[0]
    assert kind == "error" and "a.zip" in body and "Try again" not in body


def test_removal_handles_a_directory(tmp_path):
    d = tmp_path / "Show.S01"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "ep.mkv").write_bytes(b"x" * 5)
    assert S._remove_path(str(d)) is None
    assert not d.exists()


def test_an_unfinished_download_does_not_take_a_finished_file_of_its_name(tmp_path):
    """Two of one name were both given file.bin while neither was on disk; the
    first finished there. Deleting the second "from disk" took the first's."""
    f = tmp_path / "file.bin"
    f.write_bytes(b"the first one's")
    t = T.DownloadTask("https://a.example/file.bin", str(f), filename="file.bin")
    t.status = T.PAUSED
    assert S._payload_paths(t) == []
    t.status = T.COMPLETED                     # its own, once it has finished
    assert S._payload_paths(t) == [str(f)]


def test_a_torrent_added_again_while_its_delete_waits_keeps_its_files(tmp_path, monkeypatch):
    """The same magnet added again as the removed one's run ends: the files
    are the new one's, and aria2's registration too."""
    import time
    import torrent
    import gui2.dialogs.delete as D
    payload = tmp_path / "Pack"
    payload.mkdir()
    (payload / "e1.mkv").write_bytes(b"x")
    (tmp_path / "Pack.aria2").write_bytes(b"ctl")
    t = _task(str(tmp_path / "magnet_.bin"), "Pack")
    t.status, t._worker_alive = T.DOWNLOADING, True
    let_go = []
    monkeypatch.setattr(torrent, "_let_go", let_go.append)
    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    win = _window()
    S._delete_tasks(win, [t])
    win.queue.tasks.append(_task(str(tmp_path / "magnet_.bin"), "Pack"))
    t._worker_alive = False
    assert _wait_for(lambda: win._deletes)
    assert payload.exists() and let_go == []



def test_a_file_windows_refuses_is_not_blamed_on_another_program(tmp_path, monkeypatch):
    """The message always said "another program has them open" - also of a
    file refused for want of permission, or a read-only one (list #19)."""
    import gui2.dialogs.delete as D
    f = tmp_path / "a.zip"
    f.write_bytes(b"x")
    t = T.DownloadTask("https://a.example/a.zip", str(f), filename="a.zip")
    t.status = T.COMPLETED
    denied = PermissionError(13, "Access is denied")
    denied.winerror = 5
    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    monkeypatch.setattr(S, "_remove_path", staticmethod(lambda p, **k: denied))
    win = _window()
    win._remove_path = S._remove_path
    S._delete_tasks(win, [t])
    assert _wait_for(lambda: win._deletes)
    S._finish_deletes(win)
    body = win._toasts.said[-1][2]
    assert "a.zip" in body and "permission" in body and "another program" not in body, body


def test_a_read_only_file_says_why_for_real(tmp_path):
    import stat
    import sys
    if sys.platform != "win32":
        pytest.skip("deleting a read-only file is allowed off Windows")
    f = tmp_path / "locked.bin"
    f.write_bytes(b"x")
    os.chmod(f, stat.S_IREAD)
    try:
        err = S._remove_path(str(f), attempts=1)
        assert err is not None and "permission" in S._why_not_deleted(err)
    finally:
        os.chmod(f, stat.S_IWRITE | stat.S_IREAD)


# ---- a delete the app's closing cut short is done at the next start (list #18) --------
# A delete waits for the download's engine to let go of its files; closing the app
# meanwhile killed the wait, and the files stayed on disk with nothing said.
def _pending():
    import utils
    from gui2 import app_shortcuts
    return [e["path"] if isinstance(e, dict) else e
            for e in utils.load_json(app_shortcuts._pending_path(), [])]


def _join_deletes(timeout=30):
    """Wait for the delete threads, then read: a read polled while one writes
    the list holds the file open, and on Windows the write's replace is then
    refused - the path stayed listed, and CI's windows/py3.12 failed
    (2026-11-11). The app has no such reader."""
    import threading
    for th in threading.enumerate():
        if th.name == "delete":
            th.join(timeout)


def test_the_paths_are_noted_before_the_wait_and_crossed_off_after(tmp_path, monkeypatch):
    import threading
    import time
    import gui2.dialogs.delete as D
    payload = tmp_path / "Pack"
    payload.mkdir()
    (payload / "e1.mkv").write_bytes(b"x")
    (tmp_path / "Pack.aria2").write_bytes(b"ctl")
    t = _task(str(tmp_path / "magnet_.bin"), "Pack")
    t.status, t._worker_alive = T.DOWNLOADING, True
    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    win = _window(remove_task=lambda t: None)
    S._delete_tasks(win, [t])
    assert _pending() == [str(payload)], "nothing noted while it waits for the engine"
    t._worker_alive = False
    assert _gone(payload)
    _join_deletes()
    assert _pending() == []


def _resume(win):
    S._resume_deletes(win)
    _join_deletes()
    assert _pending() == []


def test_a_delete_the_close_cut_short_is_done_at_the_next_start(tmp_path):
    import utils
    from gui2 import app_shortcuts
    f, d = tmp_path / "a.zip", tmp_path / "Show.S01"
    f.write_bytes(b"x")
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "e1.mkv").write_bytes(b"x")
    app_shortcuts._note_pending(add=[str(f), str(d)])     # sizes and times kept
    win = _window()
    _resume(win)
    assert _gone(f) and _gone(d)
    assert _wait_for(lambda: win._deletes) and win._deletes[-1] == []


def test_one_with_no_size_and_time_kept_is_not_deleted_at_the_next_start(tmp_path):
    """A delete notes its paths at once and their size and time a moment
    later, on its thread; closed in between, the next start deleted the
    path unchecked - a file saved there meanwhile by another program with
    it (sweep 3, 2026-11-25). Kept now, and said; an old list of bare
    paths too."""
    import utils
    from gui2 import app_shortcuts
    f = tmp_path / "a.zip"
    f.write_bytes(b"saved here by another program")
    utils.save_json(app_shortcuts._pending_path(), [{"path": str(f)}, str(tmp_path / "b.zip")])
    (tmp_path / "b.zip").write_bytes(b"b")
    win = _window()
    _resume(win)
    assert f.read_bytes() == b"saved here by another program"
    assert (tmp_path / "b.zip").exists()
    said = [item for batch in win._deletes for item in batch]
    assert {name for name, _ in said} == {"a.zip", "b.zip"}, said
    assert all("kept" in reason for _, reason in said), said


def test_one_a_download_in_the_list_points_at_again_is_kept(tmp_path):
    import utils
    from gui2 import app_shortcuts
    f = tmp_path / "a.zip"
    f.write_bytes(b"the new one")
    utils.save_json(app_shortcuts._pending_path(), [str(f)])
    again = T.DownloadTask("https://a.example/a.zip", str(f), filename="a.zip")
    again.status = T.COMPLETED
    win = _window()
    win.queue.tasks.append(again)
    _resume(win)
    assert f.read_bytes() == b"the new one"


def test_a_file_replaced_while_the_app_was_closed_is_kept_at_the_next_start(tmp_path, caplog):
    """If HyperFetch closed before a delete finished and the user saved a new
    file at that path meanwhile, the next start must keep the new file and
    drop the path from the list; left unchanged, it is deleted (B4)."""
    from gui2 import app_shortcuts
    replaced = tmp_path / "report.pdf"
    replaced.write_bytes(b"old copy")
    unchanged = tmp_path / "old.zip"
    unchanged.write_bytes(b"still the one asked for")
    folder = tmp_path / "Show.S01"
    folder.mkdir()
    (folder / "ep1.mkv").write_bytes(b"ep1")

    app_shortcuts._note_pending(add=[str(replaced), str(unchanged), str(folder)])
    replaced.write_bytes(b"new copy downloaded while the app was closed")
    (folder / "ep2.mkv").write_bytes(b"new episode")

    win = _window()
    with caplog.at_level("INFO", logger="hyperfetch.gui"):
        _resume(win)

    assert replaced.read_bytes() == b"new copy downloaded while the app was closed"
    assert (folder / "ep2.mkv").read_bytes() == b"new episode"
    assert not unchanged.exists()
    assert any("report.pdf" in r.getMessage() for r in caplog.records)
    reported = [item for batch in win._deletes for item in batch]
    assert any(name == "report.pdf" and "changed" in reason and "kept" in reason
               for name, reason in reported), reported
    assert any(name == "Show.S01" and "changed" in reason and "kept" in reason
               for name, reason in reported), reported
    S._finish_deletes(win)
    assert any("report.pdf" in body and "changed" in body
               for _, _, body in win._toasts.said), win._toasts.said


def test_delete_tasks_does_not_measure_files_on_the_main_thread(tmp_path, monkeypatch):
    """B4: _path_stamp walks folders and stats files; doing it on the window's
    thread freezes the UI for large torrents on slow/network drives."""
    import threading
    from gui2 import app_shortcuts
    import gui2.dialogs.delete as D
    payload = tmp_path / "Pack"
    payload.mkdir()
    (payload / "e1.mkv").write_bytes(b"x" * 10)
    (tmp_path / "Pack.aria2").write_bytes(b"ctl")
    t = _task(str(tmp_path / "magnet_.bin"), "Pack")
    t.status = T.PAUSED

    seen = []
    real_stamp = app_shortcuts._path_stamp

    def spy(path):
        seen.append(threading.current_thread())
        return real_stamp(path)

    monkeypatch.setattr(app_shortcuts, "_path_stamp", spy)
    monkeypatch.setattr(D, "DeleteDialog", _Asked)
    win = _window()
    S._delete_tasks(win, [t])
    _join_deletes()
    assert seen, "_path_stamp was never called"
    assert threading.main_thread() not in seen, "measured files on the main thread"


def test_the_window_finishes_them_as_it_starts():
    import inspect
    from gui2.app import DownloadAppV2
    src = inspect.getsource(DownloadAppV2.__init__)
    assert src.index("self._load_state()") < src.index("self._resume_deletes()")


def test_delete_dialog_renders_themed_trash_icon():
    from PySide6.QtWidgets import QApplication, QLabel
    from gui2.dialogs.delete import DeleteDialog
    QApplication.instance() or QApplication([])
    dlg = DeleteDialog(finished=1, downloading=0)
    assert dlg.findChild(QLabel, "iconFallback") is None
    assert any(lbl.pixmap() and not lbl.pixmap().isNull()
               for lbl in dlg.findChildren(QLabel))


def test_an_icon_asked_for_by_a_palette_colours_name_takes_that_colour():
    """themed_icon("trash", "error"): "error" is no colour to QColor, and the
    Delete dialog's icon filled black on the dark theme (B47)."""
    from PySide6.QtWidgets import QApplication
    from gui.icons import themed_icon
    from gui2 import palette
    QApplication.instance() or QApplication([])
    by_name = themed_icon("trash", "error").pixmap(40, 40).toImage()
    assert by_name == themed_icon("trash", palette.COLORS["error"]).pixmap(40, 40).toImage()
    assert by_name != themed_icon("trash", "#000000").pixmap(40, 40).toImage(), "filled black"


def test_the_delete_dialog_says_what_its_counts_are():
    """It counted failed and cancelled ones as "Completed" and paused or
    queued ones as "Downloading": 2 failed + 1 paused + 1 queued read
    "Completed 2, Downloading 2" (B48)."""
    from PySide6.QtWidgets import QApplication, QLabel
    from gui2.dialogs.delete import DeleteDialog
    QApplication.instance() or QApplication([])
    dlg = DeleteDialog(finished=2, downloading=2)
    text = "\n".join(l.text() for l in dlg.findChildren(QLabel))
    assert "Completed" not in text and "Downloading" not in text
    assert "Finished or failed" in text and "Not finished" in text
