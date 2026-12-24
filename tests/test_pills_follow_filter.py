"""The status pills say the list's filter (B29).

_set_filter set the filter and the sidebar, never the pills: after a start
with a saved status filter "All" was lit over a list of finished downloads
only, and after a click on the sidebar's Videos "Paused" stayed lit."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

from PySide6.QtWidgets import QApplication, QButtonGroup, QPushButton

from gui2.app import DownloadAppV2


def _win():
    QApplication.instance() or QApplication([])
    w = types.SimpleNamespace(_filter="All", refresh=lambda: None,
                              sidebar=types.SimpleNamespace(set_active=lambda k: None))
    w.pill_group = QButtonGroup()
    w.pills = {}
    for i, label in enumerate(["All", "Active", "Paused", "Completed", "Failed"]):
        b = QPushButton(label)
        b.setCheckable(True)
        b.setChecked(i == 0)
        w.pill_group.addButton(b, i)
        w.pills[label] = b
    w._sync_pills = lambda: DownloadAppV2._sync_pills(w)
    return w


def checked(w):
    return [k for k, b in w.pills.items() if b.isChecked()]


def test_a_status_filter_lights_its_pill():
    w = _win()
    DownloadAppV2._set_filter(w, "Completed")
    assert checked(w) == ["Completed"]


def test_a_category_filter_lights_none():
    w = _win()
    DownloadAppV2._set_filter(w, "Paused")
    DownloadAppV2._set_filter(w, "Video")
    assert checked(w) == []
    DownloadAppV2._set_filter(w, "All")
    assert checked(w) == ["All"]


def test_a_theme_change_keeps_the_pill_the_filter_says():
    import inspect
    from gui2.app_settings import SettingsMixin
    src = inspect.getsource(SettingsMixin._reskin)
    assert "self._sync_pills()" in src
