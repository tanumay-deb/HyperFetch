"""Play now: an unfinished plain download opened in VLC
(specs/2026-12-27-play-while-downloading-design.md).

The window had nothing for a plain download until it finished; torrents had
"Play preview". VLC reads the .hfdownload file by its content and lets it be
renamed while it plays (measured 2026-12-27), so the temp file is opened.
"""
import inspect
import os
import sys
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import task as T
from gui2 import play
from gui2.app import DownloadAppV2
from gui2.app_actions import ActionsMixin

MiB = 1024 * 1024


def _plain(tmp_path, name="v.mp4", total=1000 * MiB, front=0, temp=True):
    t = T.DownloadTask("https://cdn.test/" + name, str(tmp_path / name),
                       filename=name, total_size=total)
    s = T.Segment(0, 0, total - 1)
    s.downloaded = front
    t.segments = [s]
    t.status = T.DOWNLOADING
    if temp:
        t.temp_path = str(tmp_path / (t.id + ".hfdownload"))
        open(t.temp_path, "wb").close()
    return t


class _Win:
    """What _play_now and _plays_due use of the window."""
    _open_in_vlc = ActionsMixin._open_in_vlc
    def __init__(self, *tasks):
        self.toasts, self.saved, self.resumed = [], 0, []
        self._toasts = types.SimpleNamespace(show=lambda *a, **k: self.toasts.append(a))
        self._play_waiting = set()
        by_id = {t.id: t for t in tasks}
        self.queue = types.SimpleNamespace(get_task=by_id.get,
                                           resume_task=self.resumed.append)

    def _save_state(self):
        self.saved += 1


@pytest.fixture
def vlc(monkeypatch):
    opened = []
    monkeypatch.setattr(play, "vlc_path", lambda: r"C:\VLC\vlc.exe")
    monkeypatch.setattr(play, "launch", opened.append)
    return opened


def test_can_play(tmp_path):
    def t(url, name):
        return T.DownloadTask(url, str(tmp_path / name), filename=name)
    assert play.can_play(t("https://cdn.test/a.mp4", "a.mp4"))
    assert play.can_play(t("https://cdn.test/a.mkv", "a.mkv"))
    assert play.can_play(t("https://cdn.test/a.mp3", "a.mp3"))
    assert not play.can_play(t("magnet:?xt=urn:btih:" + "a" * 40, "a.mp4"))
    assert not play.can_play(t("https://cdn.test/a.torrent", "a.torrent"))
    assert not play.can_play(t("https://cdn.test/live/index.m3u8", "a.ts"))
    assert not play.can_play(t("https://www.youtube.com/watch?v=abcdefghijk", "a.mp4"))
    assert not play.can_play(t("https://cdn.test/a.zip", "a.zip"))


def test_ready_needs_the_start_and_the_index(tmp_path):
    t = _plain(tmp_path, front=9 * MiB)
    t.play_index = False
    assert not play.ready(t)                        # 1% of 1000 MiB = 10 MiB
    t.segments[0].downloaded = 10 * MiB
    assert play.ready(t)
    t.play_index = (990 * MiB, 1000 * MiB - 1)      # the index is not here yet
    assert not play.ready(t)
    t.play_index = None                             # an MP4 not read yet
    assert not play.ready(t)
    mkv = _plain(tmp_path, name="v.mkv", front=10 * MiB)
    assert play.ready(mkv)                          # no index to wait for
    small = _plain(tmp_path, name="s.mp4", total=5 * MiB, front=5 * MiB)
    small.play_index = False
    assert play.ready(small)
    gone = _plain(tmp_path, name="g.mp4", front=10 * MiB, temp=False)
    gone.play_index = False
    assert not play.ready(gone)


def test_play_now_when_ready_opens_vlc_on_the_temp_file(tmp_path, vlc):
    t = _plain(tmp_path, front=20 * MiB)
    t.play_index = False
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    assert vlc == [t.temp_path] and not w._play_waiting


def test_play_now_before_the_start_switches_in_order_on_and_opens_later(tmp_path, vlc):
    t = _plain(tmp_path, front=MiB)
    t.play_index = False
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    assert t.in_order and t.id in w._play_waiting and vlc == [] and w.saved
    assert w.toasts[-1][1] == "Getting the start first"
    ActionsMixin._plays_due(w)
    assert vlc == []                                # still not there
    t.segments[0].downloaded = 20 * MiB
    ActionsMixin._plays_due(w)
    ActionsMixin._plays_due(w)
    assert vlc == [t.temp_path] and not w._play_waiting


def test_play_now_resumes_a_paused_download_that_is_not_ready(tmp_path, vlc):
    t = _plain(tmp_path, front=MiB)
    t.status = T.PAUSED
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    assert w.resumed == [t] and t.in_order and t.id in w._play_waiting


@pytest.mark.parametrize("status", [T.PAUSED, T.ERROR, T.CANCELLED, "removed"])
def test_a_wait_ends_when_paused_or_removed(tmp_path, vlc, status):
    t = _plain(tmp_path, front=MiB)
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    if status == "removed":
        w.queue.get_task = lambda tid: None
    else:
        t.status = status
    t.segments[0].downloaded = 20 * MiB
    t.play_index = False
    ActionsMixin._plays_due(w)
    assert vlc == [] and not w._play_waiting


def test_finished_while_waiting_opens_the_finished_file(tmp_path, vlc):
    t = _plain(tmp_path, front=MiB)
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    t.status = T.COMPLETED
    ActionsMixin._plays_due(w)
    assert vlc == [t.save_path] and not w._play_waiting


def test_no_vlc_says_so(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(play, "vlc_path", lambda: "")
    monkeypatch.setattr(play, "launch", opened.append)
    t = _plain(tmp_path, front=20 * MiB)
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    assert w.toasts[-1][:2] == ("error", "VLC not found")
    assert opened == [] and not w._play_waiting and not t.in_order


def test_no_ranges_and_an_end_index_says_it_plays_once_finished(tmp_path, vlc):
    t = _plain(tmp_path, front=20 * MiB)
    t.supports_range = False
    t.play_index = (990 * MiB, 1000 * MiB - 1)
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    assert w.toasts[-1][:2] == ("info", "Plays once finished")
    assert vlc == [] and not w._play_waiting


def test_launch_hands_vlc_no_qt_paths(monkeypatch, tmp_path):
    """PyInstaller's PySide6 hook sets QT_PLUGIN_PATH in the frozen app: VLC
    3 (Qt 5) handed it would load Qt 6's plugins."""
    seen = {}
    monkeypatch.setattr(play, "vlc_path", lambda: r"C:\VLC\vlc.exe")
    monkeypatch.setattr(play.subprocess, "Popen",
                        lambda args, **k: seen.update(args=args, env=k.get("env")))
    # folders of this system: a "C:\\..." PATH split on Linux's ":" (CI)
    own, other = str(tmp_path / "_internal"), str(tmp_path / "system")
    monkeypatch.setenv("QT_PLUGIN_PATH", os.path.join(own, "PySide6", "plugins"))
    monkeypatch.setenv("QML2_IMPORT_PATH", os.path.join(own, "PySide6", "qml"))
    monkeypatch.setenv("PATH", own + os.pathsep + other)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", own, raising=False)
    play.launch("C:/t/x.hfdownload")
    assert seen["args"] == [r"C:\VLC\vlc.exe", os.path.normpath("C:/t/x.hfdownload")]
    env = seen["env"]
    assert "QT_PLUGIN_PATH" not in env and "QML2_IMPORT_PATH" not in env
    path = next(v for k, v in env.items() if k.upper() == "PATH").split(os.pathsep)
    assert own not in path and other in path


def test_refresh_runs_the_waiting_plays():
    assert "self._plays_due()" in inspect.getsource(DownloadAppV2.refresh)
    init = inspect.getsource(DownloadAppV2.__init__)
    assert init.index("self._play_waiting = set()") < init.index("self._restore_window()")


def test_the_drawer_offers_in_order_for_a_plain_video(tmp_path):
    from PySide6.QtWidgets import QApplication, QWidget
    from gui.theme import human_size
    from gui2.details_drawer import DetailsDrawer
    app = QApplication.instance() or QApplication([])
    host = QWidget()                        # hold a ref: the drawer's parent
    drawer = DetailsDrawer(host)
    t = _plain(tmp_path, front=340 * MiB)
    drawer.open_for(t)
    drawer.update_live(t, 0)
    app.processEvents()
    assert not drawer.in_order.isHidden() and "VLC" in drawer.in_order.toolTip()
    assert drawer.ov_watch.isHidden()                       # in order is off
    t.in_order = True
    drawer.update_live(t, 0)
    assert not drawer.ov_watch.isHidden()
    assert drawer.ov_watch.text() == human_size(340 * MiB) + " from the start"
    z = _plain(tmp_path, name="a.zip", front=MiB)
    z.in_order = True
    drawer.open_for(z)
    drawer.update_live(z, 0)
    assert drawer.in_order.isHidden() and drawer.ov_watch.isHidden()


def test_a_vlc_that_will_not_start_is_said_once(tmp_path, monkeypatch):
    """VLC gone between Play now and the start arriving: Popen raised inside
    refresh(), that tick stopped there, and nothing told the user."""
    monkeypatch.setattr(play, "vlc_path", lambda: r"C:\VLC\vlc.exe")
    def broken(path):
        raise FileNotFoundError(2, "The system cannot find the file specified")
    monkeypatch.setattr(play, "launch", broken)
    t = _plain(tmp_path, front=MiB)
    w = _Win(t)
    ActionsMixin._play_now(w, t)
    t.segments[0].downloaded = 20 * MiB
    t.play_index = False
    ActionsMixin._plays_due(w)
    assert w.toasts[-1][:2] == ("error", "Could not open VLC")
    assert not w._play_waiting
    ActionsMixin._play_now(w, t)                    # ready now: at once
    assert w.toasts[-1][:2] == ("error", "Could not open VLC")
