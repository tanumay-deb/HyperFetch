"""Keyboard focus can be seen.

Measured 2026-12-06 in the real window: 0 pixels changed when Tab put focus
on a button, a filter pill, a card, a card's checkbox or a Settings switch -
only text boxes and drop-downs showed it (WCAG 2.4.7). The ring is the text
colour; a click on a card or its buttons shows none (the card is selected).
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QHBoxLayout, QLineEdit, QPushButton, QWidget


@pytest.fixture
def styled():
    from gui2 import palette
    app = QApplication.instance() or QApplication([])
    old = app.styleSheet()
    app.setStyleSheet(palette.qss())
    host = QWidget(); lay = QHBoxLayout(host)
    park = QLineEdit(); lay.addWidget(park)
    yield app, host, lay, park
    host.close(); host.deleteLater()
    app.setStyleSheet(old)


def _changes(app, w, park, reason=Qt.TabFocusReason):
    park.setFocus(Qt.TabFocusReason); app.processEvents()
    before = w.grab().toImage()
    w.setFocus(reason); app.processEvents()
    assert w.hasFocus()
    after = w.grab().toImage()
    return sum(1 for x in range(before.width()) for y in range(before.height())
               if before.pixel(x, y) != after.pixel(x, y))


def test_tab_focus_shows_on_every_kind_of_control(styled):
    from gui.dialogs import AnimatedToggle
    app, host, lay, park = styled
    plain = QPushButton("Plain")
    kinds = {"plain": plain}
    for obj in ("primary", "ghost", "iconbtn", "navItem", "pill"):
        b = QPushButton(obj); b.setObjectName(obj); kinds[obj] = b
    kinds["pill"].setCheckable(True); kinds["pill"].setChecked(True)   # accent-filled
    kinds["checkbox"] = QCheckBox()
    kinds["switch"] = AnimatedToggle()
    for w in kinds.values():
        lay.addWidget(w)
    host.show(); host.activateWindow(); app.processEvents()
    unseen = [k for k, w in kinds.items() if _changes(app, w, park) == 0]
    assert unseen == []


def test_a_card_rings_for_the_keyboard_not_for_a_click(styled):
    import task as T
    from gui2.download_card import DownloadCardWidget
    app, host, lay, park = styled
    t = T.DownloadTask("https://example.invalid/a.zip", "a.zip", filename="a.zip")
    t.status = T.PAUSED
    card = DownloadCardWidget(t, 1); card.update_task(t, 0.0)
    lay.addWidget(card)
    host.show(); host.activateWindow(); app.processEvents()
    assert _changes(app, card, park, Qt.MouseFocusReason) == 0
    assert _changes(app, card, park, Qt.TabFocusReason) > 0
    assert _changes(app, card.btn_primary, park) > 0
    # a click on a card's button gives the card focus, so the list's keys work
    park.setFocus(); app.processEvents()
    card.btn_primary.pressed.emit(); app.processEvents()
    assert card.hasFocus() and not card._kb
