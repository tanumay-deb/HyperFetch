"""Lightweight notification toasts (mockup #15) stacked bottom-right.
ToastManager.show(kind, title, msg) — kind in success/error/info. Toasts slide
in from the right with a fade, and fade out on dismiss/timeout. An error stays
until it is closed, and every toast is said to a screen reader.
"""
import weakref

from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QGraphicsOpacityEffect
)
from PySide6.QtCore import Qt, QTimer, QPropertyAnimation, QEasingCurve, QPoint
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent

from gui2.palette import COLORS, fpx, motion
from gui.icons import themed_icon

_KIND = {"success": "check", "error": "alert", "info": "info"}    # kind -> icon
KEPT_MAX = 5          # errors stay until closed; past this many the oldest goes


def announce(widget, text, urgent=False):
    """Have a screen reader say `text` (UIA's notification on Windows). A toast
    was only drawn: Narrator never said it, and an error was gone in seconds
    (2026-12-06)."""
    ev = QAccessibleAnnouncementEvent(widget, text)
    ev.setPoliteness(QAccessible.AnnouncementPoliteness.Assertive if urgent
                     else QAccessible.AnnouncementPoliteness.Polite)
    QAccessible.updateAccessibility(ev)


class Toast(QFrame):
    def __init__(self, parent, kind, title, msg, on_close):
        super().__init__(parent)
        self.setFixedWidth(330)
        kind = kind if kind in _KIND else "info"
        # read now, not at import: the theme can change while the app runs
        icon_name, color = _KIND[kind], COLORS[kind]
        self.setObjectName("toast")
        self.setStyleSheet(
            f"#toast {{ background:{COLORS['surface2']}; border:1px solid {COLORS['border']}; "
            f"border-left:4px solid {color}; border-radius:8px; }}"
        )
        h = QHBoxLayout(self); h.setContentsMargins(14, 12, 12, 12); h.setSpacing(12)
        ic = QLabel(); ic.setFixedSize(22, 22); ic.setAlignment(Qt.AlignCenter)
        ic.setPixmap(themed_icon(icon_name, color).pixmap(15, 15))
        ic.setStyleSheet(f"background:{color}33;border-radius:11px;")
        col = QVBoxLayout(); col.setSpacing(1)
        t = QLabel(title); t.setStyleSheet("font-weight:700;background:transparent;")
        m = QLabel(msg); m.setWordWrap(True)
        # names in it are text: a torrent's is the page's to write (B11)
        t.setTextFormat(Qt.PlainText); m.setTextFormat(Qt.PlainText)
        m.setStyleSheet(f"color:{COLORS['muted']};font-size: {fpx(11)};background:transparent;")
        col.addWidget(t); col.addWidget(m)
        x = QPushButton(); x.setIcon(themed_icon("close", "muted")); x.setObjectName("iconbtn"); x.setFixedSize(22, 22)
        x.setAccessibleName("Close message"); x.setToolTip("Close")
        self.setAccessibleName(title); self.setAccessibleDescription(msg)
        self.said = (kind, title, msg)
        x.setCursor(Qt.PointingHandCursor); x.clicked.connect(on_close)
        h.addWidget(ic); h.addLayout(col, 1); h.addWidget(x, 0, Qt.AlignTop)

        self._closing = False
        self._eff = QGraphicsOpacityEffect(self); self.setGraphicsEffect(self._eff); self._eff.setOpacity(0.0)
        self._pos_anim = QPropertyAnimation(self, b"pos", self)
        self._pos_anim.setDuration(motion(240)); self._pos_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._op_anim = QPropertyAnimation(self._eff, b"opacity", self)
        self._op_anim.setDuration(motion(240)); self._op_anim.setEasingCurve(QEasingCurve.OutCubic)

    def slide_in(self, final):
        self.move(final.x() + 40, final.y())             # start a touch to the right
        for a, s, e in ((self._pos_anim, self.pos(), final), (self._op_anim, 0.0, 1.0)):
            a.stop(); a.setStartValue(s); a.setEndValue(e); a.start()

    def slide_out(self, done):
        if self._closing:
            return
        self._closing = True
        self._pos_anim.stop(); self._pos_anim.setStartValue(self.pos())
        self._pos_anim.setEndValue(QPoint(self.x() + 40, self.y())); self._pos_anim.start()
        self._op_anim.stop(); self._op_anim.setStartValue(self._eff.opacity())
        self._op_anim.setEndValue(0.0); self._op_anim.finished.connect(done); self._op_anim.start()


class ToastManager:
    def __init__(self, parent):
        # Weak: a Toast's close button and timer hold callbacks that capture
        # `self`. If `self` held a strong reference to `parent`, a parentless
        # host QWidget that went out of scope would be kept alive by its child
        # Toast and then destroyed from inside ~Toast() when t.deleteLater()
        # ran, double-freeing the child in ~QWidget() (B3).
        self._parent = weakref.ref(parent) if parent is not None else lambda: None
        self.items = []

    @property
    def parent(self):
        return self._parent()

    def show(self, kind, title, msg, secs=5):
        """`secs` for success and info; an error stays until it is closed - gone
        in seconds, it could not be read in time (WCAG 2.2.1)."""
        parent = self.parent
        if parent is None:
            return
        kind = kind if kind in _KIND else "info"
        if any(x.said == (kind, title, msg) and not x._closing for x in self.items):
            return                         # the same words are on screen already
        t = Toast(parent, kind, title, msg, lambda: self._close(t))
        self.items.append(t)
        t.show()
        self.reposition(animate_new=t)
        announce(t, f"{title}. {msg}", urgent=kind == "error")
        if kind != "error":
            tm = QTimer(t)
            tm.setSingleShot(True)
            tm.timeout.connect(lambda: self._close(t))
            tm.start(int(secs * 1000))
        open_ = [x for x in self.items if not x._closing]
        for old in open_[:-KEPT_MAX]:      # kept ones pile up: the oldest go
            self._close(old)

    def _close(self, t):
        if self.parent is None:
            return
        if t in self.items and not t._closing:
            t.slide_out(lambda: self._finish(t))

    def _finish(self, t):
        if t in self.items:
            self.items.remove(t)
        if self.parent is not None:
            t.deleteLater()
            self.reposition()

    def reposition(self, animate_new=None):
        parent = self.parent
        if parent is None:
            return
        m = 16
        bar = getattr(parent, "status_bar", None)            # stays in sight
        y = parent.height() - m - (bar.height() if bar else 0)
        for t in reversed(self.items):
            t.adjustSize()
            y -= t.height()
            final = QPoint(parent.width() - t.width() - m, y)
            if t is animate_new:
                t.slide_in(final)
            else:
                t.move(final)
            y -= 10
            t.raise_()
