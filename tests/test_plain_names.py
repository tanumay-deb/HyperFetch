"""A download's name is shown as it is, never read as markup (B11).

A torrent's name comes from the magnet's dn= or the .torrent's metadata, as
the page that offered it wrote it. Qt reads text that looks like HTML as
HTML in labels and tooltips, and loads the pictures it names: a file:// link
to another machine is a UNC path, so Windows connected to that host over SMB
when the drawer, the "Download complete" window or Manage Queues showed the
name (sweep 6, 2026-12-21)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QLabel, QWidget

import task as T

TALL = 100          # a 200 px picture loaded makes a label this tall or more


@pytest.fixture
def name(tmp_path):
    QApplication.instance() or QApplication([])
    png = str(tmp_path / "marker.png")
    img = QImage(300, 200, QImage.Format_RGB32)
    img.fill(QColor("red"))
    img.save(png)
    return '<img src="%s"> Movie.2026.mkv' % QUrl.fromLocalFile(png).toString()


def _loaded(label):
    return label.sizeHint().height() >= TALL


def _raw(tip):
    return "<img" in (tip or "")


def test_a_card_shows_a_name_as_text(name):
    from gui2.download_card import ElideLabel
    lab = ElideLabel(name)
    lab.setText(name + " ")            # setText is where the tooltip is set
    assert not _loaded(lab) and lab.textFormat() == Qt.PlainText
    assert not _raw(lab.toolTip())


def test_the_drawer_shows_names_trackers_and_headers_as_text(name, monkeypatch):
    import aria2d
    from gui2.details_drawer import DetailsDrawer
    monkeypatch.setattr(aria2d.DAEMON, "_post",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no daemon")))
    host = QWidget()
    host.resize(1200, 800)
    drawer = DetailsDrawer(host)
    t = T.DownloadTask("https://example.test/f.bin", "C:/Downloads/f.bin", filename=name)
    t.status = T.PAUSED
    t.response_headers = {"X-Note": name}
    drawer.open_for(t, slide=False)
    QApplication.processEvents()
    assert not _loaded(drawer.h_name)
    shown = [w for w in drawer.findChildren(QLabel) if "Movie.2026" in w.text()]
    assert shown and not any(_loaded(w) for w in shown)
    tips = [drawer.h_table.item(r, 1).toolTip() for r in range(drawer.h_table.rowCount())
            if drawer.h_table.item(r, 1)]
    assert any("Movie.2026" in tip for tip in tips) and not any(_raw(tip) for tip in tips)
    drawer._static_trackers = [name]
    drawer._render_trackers(t)
    QApplication.processEvents()
    trackers = [w for w in drawer.findChildren(QLabel) if "Movie.2026" in w.text()]
    assert trackers and not any(_loaded(w) for w in trackers)


def test_the_complete_window_and_manage_queues_show_names_as_text(name):
    from gui2.dialogs.complete import CompleteDialog
    from gui2.dialogs.queues import QueueManagerDialog
    from gui2.download_card import ElideLabel
    from queue_manager import QueueManager
    t = T.DownloadTask("magnet:?xt=urn:btih:" + "12" * 20, "C:/Downloads/Movie.mkv",
                       filename=name)
    t.status, t.total_size, t.downloaded = T.COMPLETED, 10, 10
    dlg = CompleteDialog(None, t)
    dlg.show()
    QApplication.processEvents()
    labels = [w for w in dlg.findChildren(ElideLabel) if "Movie.2026" in w._full]
    assert labels and not any(_loaded(w) or _raw(w.toolTip()) for w in labels)
    dlg.close()
    qm = QueueManager()
    try:
        qm.add_task(t, start=False)
        q = QueueManagerDialog(None, qm)
        q.show()
        QApplication.processEvents()
        lines = [w for w in q.findChildren(QLabel) if "Movie.2026" in w.text()]
        assert lines and not any(_loaded(w) or _raw(w.toolTip()) for w in lines)
        q.close()
    finally:
        qm.shutdown()


def test_a_toast_shows_a_name_as_text(name):
    from gui2.toast import Toast
    host = QWidget()
    toast = Toast(host, "info", "Added", name, lambda: None)
    QApplication.processEvents()
    shown = [w for w in toast.findChildren(QLabel) if "Movie.2026" in w.text()]
    assert shown and not any(_loaded(w) for w in shown)
