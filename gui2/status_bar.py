"""The thin bar along the bottom of the window (asked 2026-10-29): what this
session has downloaded and uploaded, the version, and a button that
switches between dark and light (the window is built again in the other
palette, DownloadAppV2._reskin; nothing else stops).
"""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton

import feedback
import task as T
from gui.icons import themed_icon
from gui.theme import APP_VERSION, human_size
from gui2.palette import COLORS, active_theme, fpx

class SessionCount:
    """Bytes downloaded since the app opened: what each download gained while
    it ran, every kind of download alike. A drop - a video starting on its
    sound, a recheck - is not taken off, and what a recheck finds on disk is
    not counted. A download removed from the list keeps what it brought."""

    def __init__(self, start=0):
        self.down = start
        self._seen = {}                 # task id -> its bytes at the last tick
        self._checking = set()          # ids that were being checked then

    def tick(self, tasks):
        seen, checking = {}, set()
        for t in tasks:
            now = int(t.downloaded or 0)
            was = self._seen.get(t.id)
            if getattr(t, "verifying", False):
                checking.add(t.id)
            elif (was is not None and now > was and t.status == T.DOWNLOADING
                  and t.id not in self._checking):
                self.down += now - was
            seen[t.id] = now
        self._seen, self._checking = seen, checking


class StatusBar(QFrame):
    themeClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusBar")
        self.setFixedHeight(24)
        self.setStyleSheet(
            f"#statusBar {{ background: {COLORS['surface']}; border-top: 1px solid {COLORS['border']}; }}"
            f"QLabel {{ color: {COLORS['muted']}; font-size: {fpx(11)}; background: transparent; }}")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 0, 6, 0)
        h.setSpacing(12)
        self.totals = QLabel()
        self.totals.setToolTip("Downloaded and uploaded since HyperFetch was opened")
        h.addWidget(self.totals)
        h.addStretch(1)
        self.feedback = None
        if feedback.available():                # no form set: no link
            self.feedback = QLabel(f'<a href="#" style="color:{COLORS["muted"]};">Send feedback</a>')
            self.feedback.setCursor(Qt.PointingHandCursor)
            self.feedback.setToolTip("Opens a short, anonymous form in your browser")
            self.feedback.linkActivated.connect(lambda _href: feedback.open_form(APP_VERSION))
            h.addWidget(self.feedback)
        h.addWidget(QLabel(f"v{APP_VERSION}"))
        to = "light" if active_theme() == "dark" else "dark"
        self.theme_btn = QToolButton()
        self.theme_btn.setAutoRaise(True)
        self.theme_btn.setFixedSize(20, 20)
        self.theme_btn.setIconSize(QSize(14, 14))
        self.theme_btn.setCursor(Qt.PointingHandCursor)
        self.theme_btn.setStyleSheet(
            "QToolButton { border: 1px solid transparent; border-radius: 4px; background: transparent; }"
            f"QToolButton:focus {{ border-color: {COLORS['text']}; }}")
        self.theme_btn.setIcon(themed_icon("sun" if to == "light" else "moon", "muted"))
        self.theme_btn.setToolTip(f"Switch to the {to} theme")
        self.theme_btn.setAccessibleName(self.theme_btn.toolTip())
        self.theme_btn.clicked.connect(self.themeClicked)
        h.addWidget(self.theme_btn)
        self.set_totals(0, 0)

    def set_totals(self, down, up):
        size = lambda n: human_size(n) if n else "0 B"
        self.totals.setText(f"↓ {size(down)}    ↑ {size(up)}")
