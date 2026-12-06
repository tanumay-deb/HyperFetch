"""Toasts are said to a screen reader, and an error stays until it is closed.

A toast was only drawn - Narrator never said it - and every toast left after a
few seconds, errors too, whether or not it had been read (2026-12-06; WCAG
4.1.3 status messages, 2.2.1 timing).
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

import gui2.toast as toast


def _host(monkeypatch):
    QApplication.instance() or QApplication([])
    said = []
    monkeypatch.setattr(toast, "announce", lambda w, text, urgent=False: said.append((text, urgent)))
    host = QWidget(); host.resize(800, 600)
    return host, toast.ToastManager(host), said


def _timed(t):
    return any(tm.isActive() for tm in t.findChildren(QTimer))


def test_an_error_stays_and_is_said_urgently(monkeypatch):
    host, m, said = _host(monkeypatch)
    m.show("error", "Download failed", "a.zip: disk full")
    m.show("info", "Added", "b.zip")
    err, info = m.items
    assert not _timed(err) and _timed(info)
    assert said == [("Download failed. a.zip: disk full", True), ("Added. b.zip", False)]
    assert err.findChildren(toast.QPushButton)[0].accessibleName() == "Close message"
    host.deleteLater()


def test_errors_do_not_pile_up(monkeypatch):
    host, m, said = _host(monkeypatch)
    m.show("error", "Same", "words")
    m.show("error", "Same", "words")                 # already on screen: not again
    assert len(m.items) == 1
    for i in range(toast.KEPT_MAX + 2):
        m.show("error", "Failed", str(i))
    open_ = [t for t in m.items if not t._closing]
    assert len(open_) == toast.KEPT_MAX
    assert [t.said[2] for t in open_] == [str(i) for i in range(2, toast.KEPT_MAX + 2)]
    host.deleteLater()


def test_announce_hands_qt_an_announcement():
    QApplication.instance() or QApplication([])
    w = QWidget()
    toast.announce(w, "hello", urgent=True)          # must not raise without a reader
    w.deleteLater()
