"""Every control says what it is to a screen reader.

Measured 2026-12-06 through Qt's accessibility interface (what Narrator
reads): 9 of the main window's 20 controls and 66 of Settings' 92 had no
name - each card's checkbox and icon buttons, every switch, drop-down, slider
and number box in Settings (their row's label is only text beside them), and
the accent swatches. Narrator said "check box, not checked" and nothing else.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QAccessible
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QAbstractButton, QAbstractItemView, QAbstractSlider,
                               QAbstractSpinBox, QComboBox, QLineEdit, QWidget)

KINDS = (QAbstractButton, QComboBox, QAbstractSpinBox, QAbstractSlider, QLineEdit, QAbstractItemView)
COMMON = dict(save_dir=".", max_concurrent=3, segments=8, verify_tls=True, pair_token="T",
              theme="Dark", accent="purple", sched_en=False, sched_start="00:00",
              sched_stop="06:00")


def _name(w):
    i = QAccessible.queryAccessibleInterface(w)
    return (i.text(QAccessible.Name) or "").strip() if i else ""


def _unnamed(top):
    out = []
    for w in top.findChildren(QWidget):
        if not isinstance(w, KINDS) or w.focusPolicy() == Qt.NoFocus or not w.isVisibleTo(top):
            continue
        if isinstance(w, QLineEdit) and isinstance(w.parent(), (QComboBox, QAbstractSpinBox)):
            continue                                   # the box's own editor: the box is named
        if not _name(w):
            out.append(f"{type(w).__name__} tooltip={w.toolTip()!r}")
    return out


def test_every_setting_has_a_name():
    from gui2.dialogs.settings import SettingsDialogV2
    QApplication.instance() or QApplication([])
    d = SettingsDialogV2(None, extras={"settings_show_all": True}, **COMMON)
    try:
        pages = [d.stack.widget(i) for i in range(d.stack.count())]
        assert [(i, _unnamed(p)) for i, p in enumerate(pages) if _unnamed(p)] == []
        assert _unnamed(d) == []                           # the frame: sections, search, switch
        # a row's control takes the row's label, a loose line its own word too
        assert d.font_size.accessibleName() == "Font Size"
        assert d.t_start.accessibleName().startswith("Scheduler")
    finally:
        d.deleteLater()


def test_a_card_and_its_buttons_name_the_file():
    import task as T
    from gui2.download_card import DownloadCardWidget
    QApplication.instance() or QApplication([])
    t = T.DownloadTask("https://example.invalid/a.zip", "a.zip", filename="a.zip")
    t.status = T.PAUSED
    card = DownloadCardWidget(t, 1)
    card.update_task(t, 0.0)
    assert _unnamed(card) == []
    assert card.accessibleName() == "a.zip"
    assert card.chk.accessibleName() == "Select a.zip"
    assert card.btn_primary.accessibleName() == "Resume a.zip"
    t.status = T.DOWNLOADING
    card.update_task(t, 0.0)
    assert card.btn_primary.accessibleName() == "Pause a.zip"


def test_the_sidebar_and_status_bar_buttons_have_names():
    from gui2.sidebar import Sidebar
    from gui2.status_bar import StatusBar
    QApplication.instance() or QApplication([])
    side, bar = Sidebar(), StatusBar()
    side.set_collapsed(True)                           # collapsed, the buttons lose their words
    assert _unnamed(side) == [] and _unnamed(bar) == []
