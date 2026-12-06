"""The sidebar's categories work from the keyboard.

Until 2026-12-06 a category row (All, Compressed, Programs, Videos...) took
no focus and had no name: a mouse click was the only way to filter by
category (WCAG 2.1.1), and a screen reader never heard of them.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget


def test_a_category_is_reached_by_tab_named_and_picked_with_space_or_enter():
    from gui2.sidebar import NavRow
    app = QApplication.instance() or QApplication([])
    row = NavRow("folder", "Videos", "Videos")
    row.set_count(3)
    assert row.focusPolicy() & Qt.TabFocus
    assert row.accessibleName() == "Videos, 3"
    picked = []
    row.clicked.connect(picked.append)
    host = QWidget(); lay = QVBoxLayout(host)
    park = QLineEdit(); lay.addWidget(park); lay.addWidget(row)
    host.show(); host.activateWindow(); app.processEvents()
    park.setFocus(); app.processEvents()
    before = row.grab().toImage()
    row.setFocus(Qt.TabFocusReason); app.processEvents()
    assert row.grab().toImage() != before                  # the ring shows
    QTest.keyClick(row, Qt.Key_Space)
    QTest.keyClick(row, Qt.Key_Return)
    assert picked == ["Videos", "Videos"]
    row.set_active(True)
    assert row.accessibleDescription() == "Shown now"
    host.close(); host.deleteLater()
