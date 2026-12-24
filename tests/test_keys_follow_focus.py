"""The list's Delete, Space and Return act on what the keyboard is on (B27).

They were shortcuts on the list that acted on the selection: a shortcut
fires before the focused widget sees the key, and Tab moves the focus ring
from card to card without selecting. Delete with the ring on b.zip removed
a.zip - the selected one - and with "delete files" ticked it was gone; Space
on b's checkbox paused a; Return on b's button opened a's file."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout

import task as T
from gui2.app_shortcuts import ShortcutsMixin
from gui2.download_list import DownloadList


class _Queue:
    def __init__(self, tasks):
        self.tasks, self.paused, self.resumed = tasks, [], []

    def get_task(self, i):
        return next((t for t in self.tasks if t.id == i), None)

    def pause_task(self, t):
        self.paused.append(t.filename)

    def resume_task(self, t):
        self.resumed.append(t.filename)


class _Win(ShortcutsMixin):
    def __init__(self, lst, queue):
        self.list, self.queue = lst, queue
        self.deleted, self.opened, self.drawn = [], [], []
        self.drawer = type("D", (), {"open_for": lambda _s, t: self.drawn.append(t.filename)})()

    def _delete_tasks(self, ts):
        self.deleted.append([t.filename for t in ts])

    def _open_file(self, t):
        self.opened.append(t.filename)

    def _save_state(self):
        pass

    def refresh(self):
        pass


@pytest.fixture
def setup():
    QApplication.instance() or QApplication([])
    a = T.DownloadTask("https://x.test/a.zip", "C:/D/a.zip", filename="a.zip")
    b = T.DownloadTask("https://x.test/b.zip", "C:/D/b.zip", filename="b.zip")
    a.status = b.status = T.COMPLETED
    top = QWidget()
    QVBoxLayout(top).addWidget(lst := DownloadList(top))
    lst.set_tasks([a, b], {})
    top.resize(900, 600)
    top.show()
    top.activateWindow()
    QApplication.processEvents()
    lst.set_selection({a.id})
    win = _Win(lst, _Queue([a, b]))
    yield win, lst, a, b
    top.close()


def _focus(w):
    w.setFocus(Qt.TabFocusReason)
    QApplication.processEvents()


def test_delete_takes_the_card_the_keyboard_is_on(setup):
    win, lst, a, b = setup
    _focus(lst._cards[b.id])
    win._del_selected()
    assert win.deleted == [["b.zip"]]


def test_space_on_a_cards_box_ticks_it(setup):
    win, lst, a, b = setup
    box = lst._cards[b.id].chk
    _focus(box)
    win._space_selected()
    assert box.isChecked() and win.queue.paused == win.queue.resumed == []


def test_return_on_a_cards_button_presses_it(setup):
    win, lst, a, b = setup
    pressed = []
    btn = lst._cards[b.id].btn_more
    btn.clicked.connect(lambda: pressed.append(1))
    _focus(btn)
    win._enter_selected()
    assert pressed == [1] and win.opened == []


def test_on_a_selected_card_the_keys_take_the_selection(setup):
    win, lst, a, b = setup
    lst.set_selection({a.id, b.id})
    _focus(lst._cards[b.id])
    win._del_selected()
    assert sorted(win.deleted[0]) == ["a.zip", "b.zip"]
