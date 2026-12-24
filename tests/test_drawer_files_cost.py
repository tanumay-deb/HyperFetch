"""An open drawer's tick leaves the Files tab alone while it is not shown
(B33). update_live refreshed every file row - a path worked out and a style
sheet set for each - twice a second on the window's thread, whatever tab was
on screen: with a paused 6000-file torrent on Overview a tick took 0.45 s of
its 0.5."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

from PySide6.QtWidgets import QApplication, QProgressBar, QWidget

import task as T
from gui2.details_drawer import DetailsDrawer


def _drawer(tmp_path, n=50):
    app = QApplication.instance() or QApplication([])
    base = str(tmp_path / "dl")
    t = T.DownloadTask("magnet:?xt=urn:btih:abc&dn=Pack", os.path.join(base, "magnet_.bin"))
    t.status = T.PAUSED
    t.file_progress = [{"index": i + 1, "path": f"{base}/Pack/f{i:04d}.bin", "length": 100,
                        "completed": 50, "selected": True} for i in range(n)]
    host = QWidget()
    host.queue = types.SimpleNamespace(tasks=[t], change_torrent_files=lambda *a: None)
    d = DetailsDrawer(host)
    d._host_ref = host
    d.open_for(t)
    app.processEvents()
    return d, t


def test_the_files_rows_wait_while_another_tab_is_shown(tmp_path, monkeypatch):
    d, t = _drawer(tmp_path)
    d.tabs.setCurrentIndex(0)                      # Overview
    calls = []
    real = d._refresh_files
    monkeypatch.setattr(d, "_refresh_files", lambda task: (calls.append(1), real(task)))
    for _ in range(3):
        d.update_live(t, 0.0)
    assert calls == [], "the Files rows were refreshed on Overview"
    d.tabs.setCurrentIndex(d.tabs.indexOf(d.files_table.parent()))
    assert calls, "opening the Files tab did not bring its rows up to date"
    calls.clear()
    d.update_live(t, 0.0)
    assert calls == [1]


def test_a_bar_is_restyled_only_when_its_colour_changes(tmp_path, monkeypatch):
    d, t = _drawer(tmp_path)
    d.tabs.setCurrentIndex(d.tabs.indexOf(d.files_table.parent()))
    styled = []
    real = QProgressBar.setStyleSheet
    monkeypatch.setattr(QProgressBar, "setStyleSheet",
                        lambda self, s: (styled.append(1), real(self, s)))
    d.update_live(t, 0.0)
    assert styled == [], "restyled bars whose colour did not change"
    t.file_progress[0]["completed"] = 100          # one file done: its bar turns green
    d.update_live(t, 0.0)
    assert len(styled) == 1
