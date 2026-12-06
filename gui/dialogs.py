"""The animated on/off switch Settings uses (AnimatedToggle). It paints with
gui2.palette's colours, read as it paints."""
from PySide6.QtWidgets import QCheckBox
from PySide6.QtCore import Qt, QPropertyAnimation, QEasingCurve, Property, QRect
from PySide6.QtGui import QColor, QPainter, QPen


class AnimatedToggle(QCheckBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)          # the ring below is the keyboard's, not a click's
        self._thumb_pos = 2

        self.anim = QPropertyAnimation(self, b"thumb_pos", self)
        self.anim.setEasingCurve(QEasingCurve.InOutCirc)
        from gui2.palette import motion
        self.anim.setDuration(motion(200))      # 0: Windows' Animation effects is off

        self.stateChanged.connect(self._on_state_change)

    def get_thumb_pos(self):
        return self._thumb_pos

    def set_thumb_pos(self, pos):
        self._thumb_pos = pos
        self.update()

    thumb_pos = Property(float, get_thumb_pos, set_thumb_pos)

    def _on_state_change(self, state):
        self.anim.stop()
        if state:
            self.anim.setEndValue(self.width() - 20)
        else:
            self.anim.setEndValue(2)
        self.anim.start()

    def hitButton(self, pos):
        return self.contentsRect().contains(pos)

    def paintEvent(self, e):
        # the window's palette, read as it paints: it follows the accent, the
        # text that reads on it, and a Windows contrast theme (2026-12-06)
        from gui2.palette import COLORS as C
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        track_rect = QRect(0, 0, self.width(), self.height())
        if self.isChecked():
            p.setBrush(QColor(C["accent_fill"]))
            p.setPen(Qt.NoPen)
        else:
            p.setBrush(QColor(C["surface"]))
            p.setPen(QColor(C["border2"]))
        p.drawRoundedRect(track_rect, 11, 11)

        p.setBrush(QColor(C["on_accent"] if self.isChecked() else C["muted"]))
        p.setPen(Qt.NoPen)
        p.drawEllipse(self._thumb_pos, 2, 18, 18)
        if self.hasFocus():                       # keyboard focus, seen (WCAG 2.4.7)
            p.setPen(QPen(QColor(C["text"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRect(1, 1, self.width() - 2, self.height() - 2), 10, 10)
        p.end()
