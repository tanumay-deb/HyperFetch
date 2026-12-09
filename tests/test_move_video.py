"""Move to... for a video that has not finished (2026-12-08).

What yt-dlp had written - its .part, .ytdl, the parts of a merge - stayed in
the old folder and the video started again from nothing in the new one; a
running video's move was undone as it ended, its run having fixed its folder
as it started. Now it is paused, its pieces go along, and it goes on there.
"""
import errno
import os
import threading
import time
import types

import pytest

import task as T
import utils
import yt_dl


def _video(tmp_path, pieces=("Talk.webm.part", "Talk.webm.ytdl", "Talk.f137.mp4.part")):
    here = tmp_path / "Videos"
    here.mkdir()
    for n in pieces:
        (here / n).write_bytes(os.urandom(2 * 1024 * 1024 + 3))
    (here / "Talk.fr.srt").write_text("the user's subtitles")      # not the video's
    t = T.DownloadTask("https://www.youtube.com/watch?v=x", str(here / "Talk.webm"),
                       filename="Talk.webm")
    t.yt_named, t.status = True, T.PAUSED
    dest = tmp_path / "Elsewhere"
    dest.mkdir()
    return t, here, dest


def test_its_pieces_go_along_and_the_users_files_stay(tmp_path):
    t, here, dest = _video(tmp_path)
    before = {n: (here / n).read_bytes() for n in os.listdir(here) if n != "Talk.fr.srt"}
    yt_dl.move_left(t, str(dest))
    assert sorted(os.listdir(dest)) == sorted(before)
    assert all((dest / n).read_bytes() == b for n, b in before.items())
    assert os.listdir(here) == ["Talk.fr.srt"]
    assert t.move_done == t.move_total == sum(len(b) for b in before.values())


def test_a_cancel_part_way_takes_the_moved_pieces_back(tmp_path, monkeypatch):
    t, here, dest = _video(tmp_path)

    def other_drive(a, b):
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(utils.os, "rename", other_drive)
    real = utils.move_progress

    def cancel_on_the_second_piece(task, base=0):
        tell = real(task, base)

        def told(n):
            if base:                          # the first piece is across
                task.move_cancel = True
            tell(n)
        return told

    monkeypatch.setattr(utils, "move_progress", cancel_on_the_second_piece)
    names = sorted(os.listdir(here))
    with pytest.raises(utils.MoveCancelled):
        yt_dl.move_left(t, str(dest))
    t.move_cancel = False
    assert sorted(os.listdir(here)) == names, "a piece was left in the new folder"
    assert os.listdir(dest) == []


def test_a_name_taken_there_is_refused(tmp_path):
    t, here, dest = _video(tmp_path)
    (dest / "Talk.webm.part").write_bytes(b"another video's")
    with pytest.raises(FileExistsError):
        yt_dl.move_left(t, str(dest))
    assert "Talk.webm.part" in os.listdir(here)


def test_nothing_to_carry_in_the_unfinished_folder_or_before_it_is_named(tmp_path):
    t, here, dest = _video(tmp_path)
    t.unfinished_in = str(tmp_path / "Unfinished")
    yt_dl.move_left(t, str(dest))
    t.unfinished_in, t.yt_named = "", False
    yt_dl.move_left(t, str(dest))
    assert os.listdir(dest) == []


def test_the_window_pauses_a_running_video_moves_it_and_starts_it_again(tmp_path, monkeypatch):
    from collections import deque
    import gui2.app_actions as actions
    from PySide6.QtWidgets import QFileDialog
    t, here, dest = _video(tmp_path)
    t.status = T.DOWNLOADING
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(dest))
    paused, resumed, toasts = [], [], []
    win = types.SimpleNamespace(
        save_dir=str(tmp_path), _moves=deque(), refresh=lambda: None, _save_state=lambda: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: toasts.append(a)),
        queue=types.SimpleNamespace(pause_task=lambda x: (paused.append(x), setattr(x, "status", T.PAUSED)),
                                    resume_task=resumed.append))
    for n in ("_move_task_files", "_move_video", "_move_on_thread", "_finish_moves", "_moved"):
        setattr(win, n, (lambda m: lambda *a: getattr(actions.ActionsMixin, m)(win, *a))(n))
    win._move_task_files(t)
    assert paused == [t] and t.moving
    end = time.monotonic() + 10
    while not win._moves and time.monotonic() < end:
        time.sleep(0.02)
    win._finish_moves()
    assert not t.moving and resumed == [t]
    assert t.save_path == str(dest / "Talk.webm") and t.sort_base == ""
    assert "Talk.webm.part" in os.listdir(dest) and os.listdir(here) == ["Talk.fr.srt"]
    assert toasts[-1][1] == "Moved"


def test_a_video_that_will_not_stop_is_not_moved_and_says_so(tmp_path, monkeypatch):
    """Paused in the middle of yt-dlp's final merge, a video's worker can hold
    on past the wait: the move fails, nothing is touched, and it goes on where
    it was (review finding, 2026-12-09)."""
    from collections import deque
    import gui2.app_actions as actions
    from PySide6.QtWidgets import QFileDialog
    t, here, dest = _video(tmp_path)
    t.status, t._worker_alive = T.DOWNLOADING, True          # a worker that never lets go
    monkeypatch.setattr(actions, "MOVE_WAIT", 0.3)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(dest))
    resumed, toasts = [], []
    win = types.SimpleNamespace(
        save_dir=str(tmp_path), _moves=deque(), refresh=lambda: None, _save_state=lambda: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: toasts.append(a)),
        queue=types.SimpleNamespace(pause_task=lambda x: setattr(x, "status", T.PAUSED),
                                    resume_task=resumed.append))
    for n in ("_move_task_files", "_move_video", "_move_on_thread", "_finish_moves", "_moved"):
        setattr(win, n, (lambda m: lambda *a: getattr(actions.ActionsMixin, m)(win, *a))(n))
    before = sorted(os.listdir(here))
    win._move_task_files(t)
    end = time.monotonic() + 10
    while not win._moves and time.monotonic() < end:
        time.sleep(0.02)
    win._finish_moves()
    assert toasts[-1][1] == "Move failed" and "did not stop" in toasts[-1][2]
    assert sorted(os.listdir(here)) == before and os.listdir(dest) == []
    assert t.save_path == str(here / "Talk.webm") and not t.moving
    assert resumed == [t]
