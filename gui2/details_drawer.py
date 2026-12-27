"""DetailsDrawer — a slide-in panel on the right with tabs:
Overview / Files / Connections / Headers / Logs.

It overlays the main pane and animates in/out. The app calls update_live()
each tick while it's open so the Overview stats, speed graph and Connections
tab stay current.

Overview layout (mockup redesign): big % + Speed/ETA/Downloaded stat row,
linear progress bar, live speed graph, quick-action row (Open Folder /
Copy Link / Delete), then collapsible General / Network / Integrity sections.
"""
import math
import os
import time
from collections import deque

from PySide6.QtWidgets import (
    QFrame, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QProgressBar,
    QTabWidget, QWidget, QScrollArea, QToolButton, QSizePolicy, QApplication,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QComboBox, QLineEdit, QFileDialog,
    QCheckBox, QMenu
)
from PySide6.QtCore import Qt, Signal, QPropertyAnimation, QEasingCurve, QPoint, QSize, QTimer, QEvent
from PySide6.QtGui import QPainter, QPen, QColor, QPainterPath

import lines
import task as T
import utils
import torrent as _torrent

# Ceiling on any RPC issued from the GUI thread. Anything slower than this is
# not worth freezing the window for; the next tick will try again.
GUI_RPC_TIMEOUT = 1.5
from gui.theme import human_size, human_speed, fmt_eta, humanize_age, plain_tip
from gui.icons import themed_icon
from gui2.palette import COLORS, fpx, motion
from gui2 import play

WIDTH = 440

# status → accent colour (matches the download card's bar colours)
_STATE_COLOR = {
    T.DOWNLOADING: COLORS["accent"], T.PAUSED: COLORS["warning"],
    T.ERROR: COLORS["error"], T.QUEUED: COLORS["muted"],
    T.SCHEDULED: COLORS["info"], T.COMPLETED: COLORS["success"],
    T.CANCELLED: COLORS["muted"],
}
# timeline events carry plain strings — str-keyed view of the same map
_STATE_COLOR_S = {str(k): v for k, v in _STATE_COLOR.items()}


class SpeedGraph(QWidget):
    def __init__(self, parent=None, history=80):
        super().__init__(parent)
        self._hist = deque([0.0] * history, maxlen=history)
        self._max = 1.0
        self.setMinimumHeight(110)

    def push(self, bps):
        self._hist.append(max(0.0, float(bps)))
        self._max = max(1.0, max(self._hist))
        self.update()

    def reset(self):
        self._hist = deque([0.0] * self._hist.maxlen, maxlen=self._hist.maxlen)
        self._max = 1.0
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        c = COLORS
        w, h = self.width(), self.height()
        p.setPen(QPen(QColor(c["border"]), 1))
        for i in range(1, 4):                       # faint gridlines
            y = h * i / 4
            p.drawLine(0, int(y), w, int(y))
        n = len(self._hist)
        if n >= 2:
            from gui2.graphing import moving_avg, smooth_path
            vals = moving_avg(list(self._hist), 5)
            pts = [QPoint(int(w * i / (n - 1)), int(h - (v / self._max) * (h - 6) - 3))
                   for i, v in enumerate(vals)]
            from PySide6.QtCore import QPointF
            ptsf = [QPointF(pt) for pt in pts]
            path = smooth_path(ptsf)
            fill = QPainterPath(path)
            fill.lineTo(ptsf[-1].x(), h); fill.lineTo(ptsf[0].x(), h); fill.closeSubpath()
            from PySide6.QtGui import QLinearGradient
            grad = QLinearGradient(0, 0, 0, h)
            c_top = QColor(c["accent"]); c_top.setAlpha(120)
            c_bot = QColor(c["accent"]); c_bot.setAlpha(0)
            grad.setColorAt(0, c_top); grad.setColorAt(1, c_bot)
            p.fillPath(fill, grad)
            p.setPen(QPen(QColor(c["accent"]), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
        p.end()


def _kv(label, value):
    row = QHBoxLayout()
    l = QLabel(label); l.setStyleSheet(f"color: {COLORS['muted']}; background: transparent;")
    v = QLabel(value); v.setTextFormat(Qt.PlainText)
    v.setStyleSheet(f"color: {COLORS['text']}; font-weight: 600; background: transparent;")
    v.setWordWrap(True); v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    row.addWidget(l); row.addStretch(); row.addWidget(v)
    return row, v


class _Section(QFrame):
    """Collapsible card: icon + title header with a chevron; clicking the
    header (anywhere) folds/unfolds the body. Mirrors the mockup's
    General / Network / Integrity groups."""

    def __init__(self, icon, title, parent=None):
        super().__init__(parent)
        self.setObjectName("dsec")
        self.setStyleSheet(
            f"#dsec {{ background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
            f" border-radius: 12px; }}")
        v = QVBoxLayout(self); v.setContentsMargins(14, 11, 14, 11); v.setSpacing(10)

        self._head = QWidget(); self._head.setCursor(Qt.PointingHandCursor)
        self._head.setStyleSheet("background: transparent;")
        h = QHBoxLayout(self._head); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(8)
        ic = QLabel(); ic.setPixmap(themed_icon(icon, "muted").pixmap(15, 15))
        ic.setStyleSheet("background: transparent;")
        tl = QLabel(title)
        tl.setStyleSheet(f"color: {COLORS['text']}; font-weight: 800; font-size: {fpx(12)}; background: transparent;")
        self._chev = QLabel(); self._chev.setStyleSheet("background: transparent;")
        h.addWidget(ic); h.addWidget(tl); h.addStretch(); h.addWidget(self._chev)
        v.addWidget(self._head)

        self.body = QWidget(); self.body.setStyleSheet("background: transparent;")
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(0, 0, 0, 0); self.body_lay.setSpacing(9)
        v.addWidget(self.body)

        self._open = True
        self._set_chev()
        self._head.mousePressEvent = lambda _e: self.toggle()

    def _set_chev(self):
        self._chev.setPixmap(
            themed_icon("chevron-down" if self._open else "chevron-right", "muted").pixmap(14, 14))

    def toggle(self):
        self._open = not self._open
        self.body.setVisible(self._open)
        self._set_chev()

    def add_kv(self, label, value="—"):
        row, val = _kv(label, value)
        self.body_lay.addLayout(row)
        return val



class _FileRow(QWidget):
    def __init__(self, name, size, priority="Normal", is_folder=False, indent=0, parent=None):
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setStyleSheet(f"QWidget {{ border-bottom: 1px solid {COLORS['border']}; background: transparent; }} QWidget:hover {{ background: {COLORS['surface2']}; }}")
        h = QHBoxLayout(self); h.setContentsMargins(8 + indent*16, 2, 8, 2); h.setSpacing(12)
        
        from PySide6.QtWidgets import QCheckBox, QProgressBar, QMenu
        self.cb = QCheckBox(); self.cb.setChecked(True)
        h.addWidget(self.cb)
        
        ic_name = "folder" if is_folder else "document"
        ic_color = "warning" if is_folder else "muted"
        self.icon = QLabel(); self.icon.setPixmap(themed_icon(ic_name, ic_color).pixmap(16, 16))
        self.icon.setStyleSheet("background: transparent; border: none;")
        h.addWidget(self.icon)
        
        self.lbl_name = QLabel(name); self.lbl_name.setStyleSheet(f"color: {COLORS['text']}; font-weight: 600; font-size: {fpx(12)}; background: transparent; border: none;")
        self.lbl_name.setTextFormat(Qt.PlainText)
        self.lbl_name.setMinimumWidth(150); self.lbl_name.setWordWrap(False)
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(self.lbl_name.font())
        elided = fm.elidedText(name, Qt.ElideMiddle, 300)
        self.lbl_name.setText(elided)
        self.lbl_name.setToolTip(plain_tip(name))
        h.addWidget(self.lbl_name, 1)
        
        self.lbl_size = QLabel(size); self.lbl_size.setFixedWidth(60)
        self.lbl_size.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(11)}; background: transparent; border: none;")
        h.addWidget(self.lbl_size)
        
        self.lbl_status = QLabel("Idle"); self.lbl_status.setFixedWidth(60)
        self.lbl_status.setStyleSheet(f"color: {COLORS['accent_text']}; font-size: {fpx(11)}; background: transparent; border: none;")
        h.addWidget(self.lbl_status)
        
        pc = QHBoxLayout(); pc.setSpacing(6)
        self.lbl_pct = QLabel("0%"); self.lbl_pct.setStyleSheet(f"color: {COLORS['success']}; font-weight: 700; font-size: {fpx(11)}; background: transparent; border: none;")
        self.lbl_pct.setFixedWidth(35)
        self.bar = QProgressBar(); self.bar.setTextVisible(False); self.bar.setRange(0, 100); self.bar.setFixedHeight(4); self.bar.setFixedWidth(60)
        self.bar.setStyleSheet(f"QProgressBar{{background:{COLORS['surface']};border:none;border-radius:2px;}} QProgressBar::chunk{{background:{COLORS['accent']};border-radius:2px;}}")
        pc.addWidget(self.lbl_pct); pc.addWidget(self.bar)
        w_pc = QWidget(); w_pc.setLayout(pc); w_pc.setFixedWidth(100); w_pc.setStyleSheet("background: transparent; border: none;")
        h.addWidget(w_pc)
        
        self.lbl_added = QLabel("Today"); self.lbl_added.setFixedWidth(70)
        self.lbl_added.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(11)}; background: transparent; border: none;")
        h.addWidget(self.lbl_added)
        


    def set_progress(self, pct, status="Idle"):
        self.bar.setValue(pct)
        self.lbl_pct.setText(f"{pct}%")
        if pct == 100:
            self.lbl_pct.setStyleSheet(f"color: {COLORS['success']}; font-weight: 700; font-size: {fpx(11)}; background: transparent; border: none;")
            status = "Completed"
        
        self.lbl_status.setText(status)
        if status == "Completed":
            self.lbl_status.setStyleSheet(f"color: {COLORS['success']}; font-size: {fpx(11)}; background: transparent; border: none;")
        elif status == "Downloading":
            self.lbl_status.setStyleSheet(f"color: {COLORS['accent_text']}; font-size: {fpx(11)}; background: transparent; border: none;")
        elif status == "Waiting":
            self.lbl_status.setStyleSheet(f"color: {COLORS['warning']}; font-size: {fpx(11)}; background: transparent; border: none;")
        else:
            self.lbl_status.setStyleSheet(f"color: {COLORS['accent_text']}; font-size: {fpx(11)}; background: transparent; border: none;")

class DetailsDrawer(QFrame):

    action = Signal(str, str)        # (action, task_id)

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("drawer")
        self.setStyleSheet(f"#drawer {{ background: {COLORS['surface']}; border-left: 1px solid {COLORS['border']}; }}")
        # Width is a preference, not a constant: the Files tab lists real
        # release names, and no fixed width suits both a short filename and a
        # season pack. Drag the left edge; the size is remembered.
        self._user_width = int(utils.load_json(
            os.path.join(utils.app_data_dir(), "settings.json"), {}
        ).get("drawer_width", 0) or 0)
        self.setFixedWidth(self._clamp_width(self._user_width or WIDTH))
        self._drag_from = None
        self._drag_w0 = 0
        self.setMouseTracking(True)
        self._tid = None
        self._folds = {}               # task id -> folders folded in its Files tab
        self.hide()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        head = QHBoxLayout()
        self.h_icon = QLabel(); self.h_icon.setStyleSheet("background: transparent;")
        self.h_icon.setPixmap(themed_icon("document", "text").pixmap(18, 18))
        self.h_name = QLabel(""); self.h_name.setStyleSheet(f"font-weight: 800; font-size: {fpx(14)}; background: transparent;")
        self.h_name.setWordWrap(True); self.h_name.setTextFormat(Qt.PlainText)
        self.h_name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._pinned = False
        self.pin_btn = QPushButton("📌"); self.pin_btn.setFixedSize(28, 28)
        self.pin_btn.setCursor(Qt.PointingHandCursor)
        self.pin_btn.setToolTip("Pin: keep this download in the panel while selecting others")
        self.pin_btn.clicked.connect(self._toggle_pin)
        self._style_pin()
        close = QPushButton(); close.setIcon(themed_icon("close", "muted")); close.setObjectName("iconbtn"); close.setFixedSize(28, 28)
        close.setCursor(Qt.PointingHandCursor); close.clicked.connect(self.close_drawer)
        head.addWidget(self.h_icon); head.addWidget(self.h_name, 1)
        head.addWidget(self.pin_btn); head.addWidget(close)
        lay.addLayout(head)

        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(f"""
            QTabWidget::pane {{ border: none; top: -1px; }}
            QTabBar::tab {{
                background: transparent; color: {COLORS['muted']};
                padding: 6px 11px; margin: 0 3px 12px 0; border-radius: 12px; font-weight: 700;
            }}
            QTabBar::tab:hover {{ background: {COLORS['surface2']}; color: {COLORS['text']}; }}
            QTabBar::tab:selected {{ background: {COLORS['accent_fill']}; color: {COLORS['on_accent']}; }}
            QTabBar QToolButton {{
                background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};
                border-radius: 6px; margin-bottom: 12px;
            }}
        """)
        self.tabs.addTab(self._overview_tab(), "Overview")
        self.tabs.addTab(self._files_tab(), "Files")
        self.tabs.addTab(self._conns_tab(), "Connections")
        
        from PySide6.QtWidgets import QStackedWidget
        self.headers_stack = QStackedWidget()
        self.headers_stack.addWidget(self._headers_tab())
        self.headers_stack.addWidget(self._trackers_tab())
        # label is swapped per task type in _populate_static — the same slot
        # shows request headers for an HTTP download and trackers for a torrent
        self._hdr_tab_index = self.tabs.addTab(self.headers_stack, "Headers")
        
        self.tabs.addTab(self._logs_tab(), "Logs")
        self.tabs.currentChanged.connect(self._tab_shown)
        lay.addWidget(self.tabs, 1)

        foot = QHBoxLayout()
        self.btn_primary = QPushButton(" Pause"); self.btn_primary.setIcon(themed_icon("pause", "text"))
        self.btn_primary.setStyleSheet(f"QPushButton {{ padding: 8px 16px; font-weight: 600; background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 8px; }} QPushButton:hover {{ background: {COLORS['card_hover']}; }}")
        self.btn_primary.clicked.connect(self._primary)
        self.btn_more = QPushButton(" More"); self.btn_more.setIcon(themed_icon("chevron-down", "text"))
        self.btn_more.setStyleSheet(f"QPushButton {{ padding: 8px 16px; font-weight: 600; background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 8px; }} QPushButton:hover {{ background: {COLORS['card_hover']}; }}")
        self.btn_more.clicked.connect(lambda: self.action.emit("more", self._tid))
        foot.addWidget(self.btn_primary); foot.addStretch(); foot.addWidget(self.btn_more)
        lay.addLayout(foot)

        self.anim = QPropertyAnimation(self, b"pos")
        self.anim.setDuration(motion(200))          # 0: Windows' Animation effects is off
        self.anim.setEasingCurve(QEasingCurve.OutCubic)

    # ---- tab builders ----
    def _stat_col(self, label):
        col = QVBoxLayout(); col.setSpacing(1)
        val = QLabel("—")
        val.setStyleSheet(f"color: {COLORS['text']}; font-weight: 800; font-size: {fpx(13)}; background: transparent;")
        val.setAlignment(Qt.AlignHCenter)
        lab = QLabel(label)
        lab.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(10)}; background: transparent;")
        lab.setAlignment(Qt.AlignHCenter)
        col.addWidget(val); col.addWidget(lab)
        return col, val

    def _qa_btn(self, icon, label, cb):
        b = QToolButton()
        b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        b.setIcon(themed_icon(icon, "text")); b.setIconSize(QSize(17, 17))
        b.setText(label)
        b.setCursor(Qt.PointingHandCursor)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        b.setStyleSheet(
            f"QToolButton {{ background: {COLORS['surface2']}; border: 1px solid {COLORS['border']};"
            f" border-radius: 10px; padding: 8px 4px 6px; color: {COLORS['text']};"
            f" font-weight: 600; font-size: {fpx(11)}; }}"
            f"QToolButton:hover {{ background: {COLORS['card_hover']}; }}")
        b.clicked.connect(cb)
        return b

    def _overview_tab(self):
        outer = QScrollArea(); outer.setWidgetResizable(True)
        outer.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        w = QWidget(); w.setStyleSheet("background: transparent;")
        v = QVBoxLayout(w); v.setContentsMargins(2, 14, 6, 2); v.setSpacing(14)

        from PySide6.QtWidgets import QGraphicsOpacityEffect
        self.op_effect = QGraphicsOpacityEffect(w)
        w.setGraphicsEffect(self.op_effect)
        self.op_anim = QPropertyAnimation(self.op_effect, b"opacity")
        self.op_anim.setDuration(motion(400))
        self.op_anim.setEasingCurve(QEasingCurve.OutCubic)

        # ---- stat row: big % + Speed / ETA / Downloaded columns ----
        stats = QHBoxLayout(); stats.setSpacing(10)
        self.ov_pct = QLabel("0%")
        self.ov_pct.setStyleSheet(f"color: {COLORS['text']}; font-weight: 800; font-size: {fpx(34)}; background: transparent;")
        stats.addWidget(self.ov_pct)
        stats.addStretch()
        c1, self.ov_speed = self._stat_col("Speed");      stats.addLayout(c1)
        stats.addSpacing(8)
        c2, self.ov_eta = self._stat_col("ETA");          stats.addLayout(c2)
        stats.addSpacing(8)
        c3, self.ov_done = self._stat_col("Downloaded");  stats.addLayout(c3)
        v.addLayout(stats)

        # ---- linear progress bar + status line ----
        self.bar = QProgressBar(); self.bar.setTextVisible(False); self.bar.setRange(0, 100)
        self.bar.setFixedHeight(6)
        self._bar_color = None
        self._style_bar(COLORS["accent"])
        v.addWidget(self.bar)
        self.ov_status = QLabel("")
        self.ov_status.setStyleSheet(f"color: {COLORS['muted']}; font-weight: 700; font-size: {fpx(12)}; background: transparent;")
        v.addWidget(self.ov_status)

        # a torrent's pieces, and how many connected peers have each (uTorrent)
        from gui2.pieces_bar import PiecesBar
        self.pieces = PiecesBar(); self.pieces.hide()
        v.addWidget(self.pieces)
        self.in_order = QCheckBox("Download in order")
        self.in_order.setToolTip(self._TORRENT_ORDER_TIP)
        self.in_order.setStyleSheet(f"color: {COLORS['text']}; background: transparent;")
        self.in_order.toggled.connect(self._set_in_order)
        self.in_order.hide()
        v.addWidget(self.in_order)
        self._avail = (None, 0.0, None)        # (task id, when, counts) - getPeers is a round trip

        self.graph = SpeedGraph(); v.addWidget(self.graph)

        # ---- quick actions ----
        qa = QHBoxLayout(); qa.setSpacing(8)
        qa.addWidget(self._qa_btn("folder", "Open Folder", lambda: self._emit("folder")))
        self._copy_btn = self._qa_btn("link", "Copy Link", self._copy_link)
        qa.addWidget(self._copy_btn)
        qa.addWidget(self._qa_btn("trash", "Delete", lambda: self._emit("delete")))
        v.addLayout(qa)

        # ---- General / Network / Integrity ----
        gen = _Section("folder", "General")
        self.ov_path = gen.add_kv("Save Location")
        self._path_copy = QPushButton(); self._path_copy.setIcon(themed_icon("clipboard", "muted"))
        self._path_copy.setFixedSize(22, 22); self._path_copy.setCursor(Qt.PointingHandCursor)
        self._path_copy.setToolTip("Copy path")
        self._path_copy.setStyleSheet("QPushButton { background: transparent; border: none; }")
        self._path_copy.clicked.connect(self._copy_path)
        # append the copy button onto the Save Location row (last layout added)
        gen.body_lay.itemAt(gen.body_lay.count() - 1).layout().addWidget(self._path_copy)
        self.ov_created = gen.add_kv("Created")
        self.ov_fsize = gen.add_kv("File Size")
        v.addWidget(gen)

        net = _Section("bolt", "Network")
        self.ov_conns = net.add_kv("Connections")
        self.ov_proto = net.add_kv("Protocol")
        self.ov_range = net.add_kv("Resume Supported")
        # a plain video in order: how much of it a player can read
        row, self.ov_watch = _kv("Ready to watch", "—")
        net.body_lay.addLayout(row)
        self._watch_key = row.itemAt(0).widget()
        self._watch_key.hide()
        self.ov_watch.hide()
        v.addWidget(net)

        integ = _Section("check", "Integrity")
        self.ov_hash = integ.add_kv("Status")
        self.ov_digest = integ.add_kv("SHA-256")
        self.ov_digest.setCursor(Qt.IBeamCursor)
        self.ov_digest.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(integ)

        v.addStretch()
        outer.setWidget(w)
        return outer

    def _trackers_tab(self):
        """Announce list + a way to add more.

        Presented as a list, not a status table: aria2 exposes no per-tracker
        statistics and no reannounce, so peers/seeds/last-update columns would
        be invented.
        """
        w = QWidget(); v = QVBoxLayout(w)
        v.setContentsMargins(14, 14, 14, 14); v.setSpacing(10)

        sa = QScrollArea(); sa.setWidgetResizable(True)
        sa.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        inner = QWidget(); lay = QVBoxLayout(inner)
        lay.setContentsMargins(2, 2, 2, 2); lay.setSpacing(6)
        lay.addStretch()
        sa.setWidget(inner)
        self._trackers_lay = lay
        v.addWidget(sa, 1)

        add_row = QHBoxLayout(); add_row.setSpacing(8)
        self.tracker_input = QLineEdit()
        self.tracker_input.setPlaceholderText("udp://tracker.example:80/announce, udp://other:6969")
        self.tracker_input.setToolTip("One or more tracker URLs, separated by commas")
        self.tracker_input.setStyleSheet(
            f"QLineEdit {{ background:{COLORS['surface2']}; color:{COLORS['text']};"
            f" border:1px solid {COLORS['border']}; border-radius:6px; padding:6px; }}")
        self.tracker_input.returnPressed.connect(self._add_trackers)
        btn = QPushButton(" Add"); btn.setIcon(themed_icon("plus", "text"))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setStyleSheet(
            f"QPushButton {{ padding:6px 14px; font-weight:600; background:{COLORS['surface2']};"
            f" border:1px solid {COLORS['border']}; border-radius:7px; }}"
            f"QPushButton:hover {{ background:{COLORS['card_hover']}; }}")
        btn.clicked.connect(self._add_trackers)
        add_row.addWidget(self.tracker_input, 1); add_row.addWidget(btn)
        v.addLayout(add_row)

        self.tracker_msg = QLabel("")
        self.tracker_msg.setWordWrap(True)
        self.tracker_msg.setStyleSheet(
            f"color:{COLORS['muted']}; font-size:{fpx(11)}; background:transparent;")
        v.addWidget(self.tracker_msg)
        return w

    def _add_trackers(self):
        """Add comma-separated trackers to this torrent, ahead of the ones it
        has - a magnet or a .torrent (torrent.add_trackers).

        aria2 cannot be handed trackers for a download it already holds, so the
        engine adds the torrent again with them: at once if it is downloading,
        else when it next starts - and the message says which."""
        raw = self.tracker_input.text()
        entries = [s.strip() for s in raw.split(",") if s.strip()]
        if not entries:
            return
        win = self._window()
        t = next((x for x in win.queue.tasks if x.id == self._tid), None) if win else None
        if not t:
            return
        if not _torrent.is_torrent_task(t.url, t.filename):
            return
        if _torrent.is_private_task(t):
            self.tracker_msg.setText(
                "A private torrent talks only to its own trackers.")
            return

        bad = [e for e in entries if "://" not in e]
        if bad:
            self.tracker_msg.setText(f"Not a tracker URL: {bad[0]}")
            return

        added, now = _torrent.add_trackers(t, entries)
        if not added:
            self.tracker_msg.setText("Already in this torrent's tracker list.")
            return
        t.log_event(f"Added {len(added)} tracker(s)")
        self.tracker_input.clear()
        self.tracker_msg.setText(
            f"Added {len(added)} tracker(s). "
            + ("Reconnecting to use them." if now
               else "They will be used the next time this torrent starts."))
        if win:
            win._save_state()
        self._render_trackers(t)

    def _render_trackers(self, t):
        lay = self._trackers_lay
        while lay.count():
            it = lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        urls = _torrent.trackers_of(t)       # a magnet's, or a .torrent's own
        if not urls:
            urls = [u for u in getattr(self, "_static_trackers", []) or []]
        for u in urls:
            l = QLabel(str(u)); l.setWordWrap(True); l.setTextFormat(Qt.PlainText)
            l.setTextInteractionFlags(Qt.TextSelectableByMouse)
            l.setStyleSheet(f"color:{COLORS['text']}; font-size:{fpx(11)};"
                            " font-family: Consolas, monospace; background:transparent;")
            lay.addWidget(l)
        if not urls:
            e = QLabel("No trackers — this torrent relies on DHT.")
            e.setStyleSheet(f"color:{COLORS['muted']}; background:transparent;")
            lay.addWidget(e)
        lay.addStretch()

    def _conns_tab(self):
        """Live connections. For torrents these are swarm peers (aria2.getPeers);
        for an HTTP download they are the byte-range segments.

        Only columns aria2 actually reports are shown. Per-peer cumulative bytes
        and the uTP/TCP transport are deliberately absent — aria2 does not
        expose either, and inventing them on the screen people open to diagnose
        a slow download would be worse than leaving them out.
        """
        w = QWidget(); v = QVBoxLayout(w)
        v.setContentsMargins(14, 14, 14, 14); v.setSpacing(10)

        row = QHBoxLayout(); row.setSpacing(10)
        self.conn_summary = QLabel("—")
        self.conn_summary.setStyleSheet(
            f"color:{COLORS['muted']}; font-size:{fpx(12)}; background:transparent;")
        row.addWidget(self.conn_summary); row.addStretch()
        v.addLayout(row)

        self.conns_table = QTableWidget(0, 4)
        self.conns_table.setHorizontalHeaderLabels(["Peer", "Progress", "Down", "Up"])
        # from your side - a seed's upload to you is your Down (asked 2026-10-29)
        self.conns_table.horizontalHeaderItem(2).setToolTip("How fast you get data from this peer")
        self.conns_table.horizontalHeaderItem(3).setToolTip(
            "How fast you send data to this peer - a seed has it all and takes none")
        self.conns_table.verticalHeader().setVisible(False)
        self.conns_table.setShowGrid(False)
        self.conns_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.conns_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.conns_table.setStyleSheet(
            f"QTableWidget {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']}; border-radius: 6px; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {COLORS['border']}; padding: 4px; }}"
            f"QHeaderView::section {{ background: {COLORS['surface2']}; color: {COLORS['muted']};"
            f" border: none; padding: 6px; font-weight: bold;"
            f" border-bottom: 1px solid {COLORS['border']}; }}")
        hh = self.conns_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        v.addWidget(self.conns_table, 1)

        self.conn_empty = QLabel()
        self.conn_empty.setAlignment(Qt.AlignCenter); self.conn_empty.setWordWrap(True)
        self.conn_empty.setStyleSheet(
            f"color:{COLORS['muted']}; font-size:{fpx(13)}; background:transparent;")
        self.conn_empty.hide()
        v.addWidget(self.conn_empty)
        return w

    @staticmethod
    def _peer_has(bits, pieces):
        """(pieces a peer holds, pieces counted) from aria2's hex bitfield.
        Only the torrent's own `pieces` bits count: the field is padded to
        whole bytes, and counting the padding as missing pieces read 99% for
        a peer that has all of it (2026-10-29)."""
        try:
            n = int(bits, 16)
        except (TypeError, ValueError):
            return 0, 0
        width = len(bits) * 4                      # 4 bits per hex char
        if not 0 < pieces <= width:
            pieces = width                         # not known: the padding counts
        return bin(n >> (width - pieces)).count("1"), pieces

    def _peer_rows(self, t):
        """[(label, pct, down_bps, up_bps)] from the daemon, or [] if the RPC
        engine is not driving this task."""
        gid = getattr(t, "gid", None)
        if not gid:
            return []
        try:
            import aria2d
            # Short timeout ON PURPOSE: this runs on the GUI thread from the
            # 500ms tick. aria2 answers RPC from the same single thread that
            # does metadata and allocation, so a busy daemon would otherwise
            # freeze the whole window for the full 15s CALL_TIMEOUT — the app
            # went "(Not Responding)" whenever the Connections tab was open and
            # the daemon was working. Missing one refresh costs nothing.
            peers = aria2d.DAEMON.quick_call("aria2.getPeers", gid,
                                             timeout=GUI_RPC_TIMEOUT) or []
        except Exception:
            return []
        count, plen = getattr(t, "tor_pieces", (0, 0))
        whole = sum(int(size) for _rel, size in getattr(t, "files", None) or [])
        out = []
        for p in peers:
            ip = str(p.get("ip", "?"))
            port = p.get("port")
            label = f"{ip}:{port}" if port else ip
            seed = str(p.get("seeder", "")).lower() == "true"
            if seed:
                label += "  · seed"
            have, of = self._peer_has(p.get("bitfield"), count)
            if seed:
                have = of = of or count            # a seed has every piece
            # what it holds, in bytes (asked 2026-09-30): the last piece is
            # short, so all of them is the torrent's own size
            held = min(have * plen, whole) if whole else have * plen
            out.append((label, 100 if seed else have * 100 // of if of else 0,
                        int(p.get("downloadSpeed") or 0),
                        int(p.get("uploadSpeed") or 0), held))
        out.sort(key=lambda r: r[2], reverse=True)        # fastest first
        return out

    def _fill_conns(self, t, is_tor):
        rows = self._peer_rows(t) if is_tor else []
        if not is_tor:
            # HTTP: the "connections" are this download's byte-range segments
            for s in t.segments:
                total = (s.end - s.start + 1) if s.end >= s.start else 0
                pct = int(s.downloaded * 100 / total) if total else (100 if s.complete else 0)
                rows.append((f"Segment {s.index + 1}", pct, 0, 0, 0))

        self.conns_table.setRowCount(len(rows))
        for i, (label, pct, down, up, held) in enumerate(rows):
            self.conns_table.setItem(i, 0, QTableWidgetItem(label))
            self.conns_table.setItem(i, 1, QTableWidgetItem(
                f"{pct}% · {human_size(held)}" if held else f"{pct}%"))
            self.conns_table.setItem(i, 2, QTableWidgetItem(human_speed(down) if down else "—"))
            self.conns_table.setItem(i, 3, QTableWidgetItem(human_speed(up) if up else "—"))

        if rows:
            self.conns_table.show(); self.conn_empty.hide()
            if is_tor:
                seeds = getattr(t, "tor_seeds", 0)
                self.conn_summary.setText(
                    f"{seeds} seed(s) · {max(0, len(rows) - seeds)} peer(s)")
            else:
                self.conn_summary.setText(f"{len(rows)} segment(s) · {getattr(t, 'http_conns', 0)} active")
        else:
            self.conns_table.hide(); self.conn_empty.show()
            if is_tor and t.status == T.DOWNLOADING and not getattr(t, "gid", None):
                # No gid means the daemon is not holding this torrent yet — it
                # is starting up, or between retries after a stall.
                self.conn_summary.setText("")
                self.conn_empty.setText(
                    "Waiting for the torrent engine…\n"
                    "Peer details appear once it picks this download up.")
            elif t.status == T.DOWNLOADING:
                self.conn_summary.setText("")
                self.conn_empty.setText("Connecting…")
            elif getattr(t, "seeding", False):
                # it said "Resume the download" (2026-10-30)
                self.conn_summary.setText("")
                self.conn_empty.setText(
                    "Seeding — nobody is downloading from you right now.\n"
                    "Peers that still need pieces show here, with how fast you send to them.")
            elif t.status == T.COMPLETED:
                self.conn_summary.setText("")
                self.conn_empty.setText("Finished — not connected to anyone.")
            else:
                self.conn_summary.setText("")
                self.conn_empty.setText("Resume the download to see connections.")

    def _headers_tab(self):
        """Request headers as a real Name/Value table rather than 'k: v' text —
        values (cookies stripped, long UA strings) are selectable per cell and
        the name column stays readable when a value is huge."""
        self.h_table = QTableWidget(0, 2)
        self.h_table.setHorizontalHeaderLabels(["Header", "Value"])
        self.h_table.verticalHeader().setVisible(False)
        self.h_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.h_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.h_table.setAlternatingRowColors(True)
        hh = self.h_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        return self.h_table

    def _fill_headers(self, t):
        """Request headers we sent, then what the server answered.

        Cookies/auth are stripped from the request side and Set-Cookie never
        reaches the response side — this panel is the one place a screenshot
        could leak a session.
        """
        req = utils.strip_sensitive(getattr(t, "headers", {}) or {})
        resp = getattr(t, "response_headers", {}) or {}
        status = getattr(t, "response_status", 0)
        remote = getattr(t, "remote_address", "")

        rows = []
        rows.append(("— Request —", ""))
        rows += sorted(req.items()) or [("(none sent)", "")]
        rows.append(("", ""))
        if resp:
            label = f"— Response —   HTTP {status}" if status else "— Response —"
            if remote:
                label += f"   ·   {remote}"
            rows.append((label, ""))
            rows += sorted(resp.items())
        else:
            rows.append(("— Response —", ""))
            rows.append(("(captured once the download connects)", ""))

        self.h_table.setRowCount(len(rows))
        for i, (k, v) in enumerate(rows):
            name = QTableWidgetItem(str(k))
            if str(k).startswith("—"):          # section marker, not a header
                f = name.font(); f.setBold(True); name.setFont(f)
                name.setForeground(QColor(COLORS["accent"]))
            val = QTableWidgetItem(str(v))
            val.setToolTip(plain_tip(v))
            self.h_table.setItem(i, 0, name)
            self.h_table.setItem(i, 1, val)

    def _scroll_tab(self, key):
        sa = QScrollArea(); sa.setWidgetResizable(True)
        inner = QWidget(); lay = QVBoxLayout(inner); lay.setContentsMargins(2, 12, 2, 2); lay.setSpacing(6)
        lay.addStretch()
        sa.setWidget(inner)
        setattr(self, f"_{key}_lay", lay)
        return sa

    def _fstat_card(self, icon, label):
        """One summary tile above the file list. Returns (card, value_label) so
        the value can be refreshed live without rebuilding the tile."""
        c = QFrame()
        # Scoped to this frame by object name. A bare "QFrame" selector also
        # matches every QLabel inside it — QLabel INHERITS QFrame in Qt — so the
        # caption and value each drew their own 1px rounded border, which read
        # as a stray light outline inside every tile.
        c.setObjectName("fstatCard")
        c.setStyleSheet(
            f"QFrame#fstatCard {{ background: {COLORS['surface2']}; "
            f"border: 1px solid {COLORS['border']}; border-radius: 8px; }}")
        v = QVBoxLayout(c); v.setContentsMargins(8, 7, 8, 7); v.setSpacing(2)
        top = QHBoxLayout(); top.setSpacing(4)
        ic = QLabel(); ic.setPixmap(themed_icon(icon, "accent").pixmap(12, 12))
        ic.setStyleSheet("background: transparent;")
        ic.setFixedWidth(12)
        lb = QLabel(label)
        # four tiles share a narrow drawer, so the longest label ("Downloading")
        # is what decides the font size — at fpx(10) it clipped mid-word
        lb.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(9)}; "
                         f"background: transparent;")
        lb.setMinimumWidth(0)
        top.addWidget(ic); top.addWidget(lb, 1)
        val = QLabel("—")
        val.setStyleSheet(f"color: {COLORS['text']}; font-size: {fpx(13)}; "
                          f"font-weight: 700; background: transparent;")
        v.addLayout(top); v.addWidget(val)
        return c, val

    def _files_tab(self):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(14, 14, 14, 14); v.setSpacing(12)

        # Summary tiles
        cards = QHBoxLayout(); cards.setSpacing(8)
        # "Total Size" counts only what is actually going to be fetched, so
        # unticking a file makes it drop — the number has to answer "how much
        # will this cost me", which is the reason to untick anything.
        c1, self.fs_size = self._fstat_card("archive", "Total Size")
        c2, self.fs_sel = self._fstat_card("check-square", "Selected")
        c3, self.fs_active = self._fstat_card("download", "Downloading")
        c4, self.fs_count = self._fstat_card("document", "Files")
        for c in (c1, c2, c3, c4):
            cards.addWidget(c, 1)
        # how fresh the numbers are, small in the corner above the tiles
        # (asked 2026-10-29); its height kept so the tiles do not jump
        head = QVBoxLayout(); head.setSpacing(2)
        self.files_fresh = QLabel("")
        self.files_fresh.setStyleSheet(
            f"color: {COLORS['muted']}; font-size: {fpx(9)}; background: transparent;")
        self.files_fresh.setFixedHeight(self.files_fresh.fontMetrics().height())
        head.addWidget(self.files_fresh, 0, Qt.AlignRight)
        head.addLayout(cards)
        v.setContentsMargins(14, 4, 14, 14)
        v.addLayout(head)

        # Top toolbar
        top_bar = QHBoxLayout()
        
        self.file_search = QLineEdit()
        self.file_search.setPlaceholderText("Search files...")
        self.file_search.textChanged.connect(self._filter_files)
        self.file_search.addAction(themed_icon("search", "muted"), QLineEdit.LeadingPosition)
        self.file_search.setStyleSheet(f"QLineEdit {{ background: {COLORS['surface2']}; color: {COLORS['text']}; border: 1px solid {COLORS['border']}; border-radius: 6px; padding: 4px; }}")
        
        self.btn_select_all = QPushButton(" Select All")
        self.btn_select_all.setIcon(themed_icon("check-square", "text"))
        self.btn_select_all.setStyleSheet(f"QPushButton {{ padding: 4px 12px; font-weight: 600; background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 7px; }} QPushButton:hover {{ background: {COLORS['card_hover']}; }}")
        self.btn_select_all.clicked.connect(lambda: self._set_all_files(True))
        
        self.btn_select_none = QPushButton(" Select None")
        self.btn_select_none.setIcon(themed_icon("square", "text"))
        self.btn_select_none.setStyleSheet(f"QPushButton {{ padding: 4px 12px; font-weight: 600; background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 7px; }} QPushButton:hover {{ background: {COLORS['card_hover']}; }}")
        self.btn_select_none.clicked.connect(lambda: self._set_all_files(False))

        # while a search shows some files: keep those, drop the rest - "only
        # the .jpg" is type .jpg, click this
        self.btn_only = QPushButton(" Only these")
        self.btn_only.setIcon(themed_icon("check", "text"))
        self.btn_only.setStyleSheet(self.btn_select_all.styleSheet())
        self.btn_only.setToolTip("Download only the files the search shows")
        self.btn_only.clicked.connect(lambda: self._set_files(lambda shown, _path: shown))
        self.btn_only.hide()

        top_bar.addWidget(self.file_search, 1)
        top_bar.addWidget(self.btn_only)
        top_bar.addWidget(self.btn_select_all)
        top_bar.addWidget(self.btn_select_none)
        v.addLayout(top_bar)
        
        # Table
        self.files_table = QTableWidget()
        self.files_table.setColumnCount(3)
        self.files_table.setHorizontalHeaderLabels(["Name", "Size", "Progress"])
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.setShowGrid(False)
        self.files_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        # rows are picked as in a file list - click, Ctrl/Shift+click,
        # Shift+arrows, Ctrl+A - and Space or the right-click menu ticks or
        # unticks them (asked 2026-10-30)
        self.files_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.files_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.files_table.installEventFilter(self)
        self.files_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files_table.customContextMenuRequested.connect(self._files_menu)
        # a picked row: the accent a quarter of the way over the surface,
        # worked out - Qt paints its own blue under a see-through colour, and
        # the app's solid accent hid the ticked boxes
        acc, base = QColor(COLORS['accent']), QColor(COLORS['surface'])
        tint = QColor(*(round(b + (a - b) * 0.24) for a, b in
                        zip(acc.getRgb()[:3], base.getRgb()[:3]))).name()
        # Name stretches, so there is nothing to scroll to sideways — the bar
        # only ever appeared as a stray strip under the last row.
        self.files_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.files_table.setStyleSheet(
            f"QTableWidget {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']}; border-radius: 6px; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {COLORS['border']}; padding: 4px; }}"
            f"QTableWidget::item:selected {{ background: {tint}; color: {COLORS['text']}; }}"
            f"QHeaderView::section {{ background: {COLORS['surface2']}; color: {COLORS['muted']}; border: none; padding: 6px; font-weight: bold; border-bottom: 1px solid {COLORS['border']}; }}"
        )

        header = self.files_table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._sort_files)
        self._sort_col = None
        self._sort_desc = False
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.files_table.setColumnWidth(1, 80)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.files_table.setColumnWidth(2, 110)
        
        v.addWidget(self.files_table, 1)
        return w

    def _style_file_bar(self, bar, pct, skipped=False):
        look = "skipped" if skipped else "done" if pct >= 100 else "partial"
        if bar.property("hf_look") == look:
            return                      # a style sheet set again re-polishes it (B33)
        bar.setProperty("hf_look", look)
        col = (COLORS['muted'] if skipped else
               COLORS['success'] if pct >= 100 else COLORS['accent'])
        bar.setStyleSheet(
            f"QProgressBar {{ background: {COLORS['surface2']}; border: 1px solid "
            f"{COLORS['border']}; border-radius: 4px; text-align: center; "
            f"color: {COLORS['text']}; font-size: {fpx(9)}; }}"
            f"QProgressBar::chunk {{ background: {col}; border-radius: 3px; }}")

    @staticmethod
    def _live_file_entries(t):
        """(rel_path, length, completed, selected) per file, from aria2's live
        numbers. Empty when the engine has not reported yet — the caller then
        falls back to the static .torrent listing, which has sizes but no
        progress.

        Deriving progress from the size of each file on disk (what this tab used
        to do) does not work: aria2 preallocates, so every file measures full
        size the instant the download starts, and BitTorrent fetches pieces out
        of order anyway, so a file reaches full size when its LAST piece lands.
        """
        rows = getattr(t, "file_progress", None) or []
        # where aria2 writes it: its folder, or the unfinished-downloads one
        base = (getattr(t, "unfinished_in", "") or os.path.dirname(t.save_path or "")) or "."
        # Finished, it has every file it was asked for. The numbers are fetched
        # only while this tab is open, so they can be from long before it ended:
        # a completed torrent read 7-34% a file and "Downloading 95" (2026-10-29).
        done = t.status == T.COMPLETED
        # ticked as the user chose, not as aria2 last said: that is read once
        # a minute, a paused torrent's not at all - unticked files came back
        # ticked when the drawer opened again (2026-10-29)
        keep = _torrent.picked(getattr(t, "selected_files", ""), len(rows))
        out = []
        for n, f in enumerate(rows, 1):
            p = (f.get("path") or "").replace("\\", "/")
            try:
                rel = os.path.relpath(p, base).replace("\\", "/")
            except ValueError:                       # different drive
                rel = os.path.basename(p)
            if rel.startswith(".."):                 # outside out_dir
                rel = os.path.basename(p)
            length, selected = int(f.get("length") or 0), n in keep
            out.append((rel, length,
                        length if done and selected else int(f.get("completed") or 0),
                        selected))
        return out

    def _files_freshness(self, t):
        """The Files tab's corner: while it downloads, when the engine reads
        the numbers next (every FILES_POLL); once it stops, how old the last
        ones are. Nothing for a finished torrent: all done."""
        if (not _torrent.is_torrent_task(t.url, t.filename) or t.status == T.COMPLETED
                or not getattr(t, "file_progress", None)):
            return ""
        at = getattr(t, "files_at", 0)
        if t.status == T.DOWNLOADING:
            left = math.ceil(_torrent.FILES_POLL - (time.time() - at))
            return "Refreshing in %d s" % left if left > 0 else "Refreshing…"
        return "Updated " + humanize_age(at) if at else ""

    @staticmethod
    def _file_pct(size, completed):
        if completed is None:
            return 0
        if size <= 0:
            return 100 if completed else 0
        return max(0, min(100, int(completed * 100 / size)))

    def _set_file_cards(self, total_sz, total_files, selected, active):
        self.fs_size.setText(human_size(total_sz) if total_sz else "—")
        self.fs_sel.setText(f"{selected} of {total_files}" if total_files else "—")
        self.fs_active.setText(str(active))
        self.fs_count.setText(str(total_files))

    def _tally(self):
        """Recompute the tiles from the CHECKBOXES, not from aria2.

        Unticking a file has to change the totals straight away: aria2 is not
        told until the selection is applied, and a size that only updates after
        a round trip reads as the click not having worked.
        """
        rows = getattr(self, "_file_row_widgets", None) or []
        bars = getattr(self, "_file_bars", None) or []
        size = sum(sz for _idx, cb, sz in rows if cb.isChecked())
        selected = sum(1 for _idx, cb, _sz in rows if cb.isChecked())
        active = 0
        for (_idx, cb, _sz), bar in zip(rows, bars):
            # NOT `bar.value() > 0`: a file with a handful of bytes rounds to 0,
            # and inferring "has data" from the rounded bar is what made the
            # tile disagree with the rows in the first place.
            if cb.isChecked() and bar.property("hf_partial"):
                active += 1
        self._set_file_cards(size, len(rows), selected, active)
        # each folder's box as its files are - one pass, so a big torrent stays quick
        counts = {}
        for (_r, path), (_i, cb, _s) in zip(getattr(self, "_file_places", []), rows):
            parts = path.split("/")
            for n in range(1, len(parts)):
                c = counts.setdefault("/".join(parts[:n]), [0, 0])
                c[0] += cb.isChecked()
                c[1] += 1
        for _row, folder, box in getattr(self, "_folder_rows", None) or []:
            on, of = counts.get(folder, (0, 0))
            box.setCheckState(Qt.Checked if on == of else
                              Qt.Unchecked if not on else Qt.PartiallyChecked)

    def _refresh_files(self, t):
        """Update the per-file bars and the summary tiles in place. Rebuilding
        the table each tick would drop the user's checkbox edits and scroll
        position, so only the values move."""
        if not _torrent.is_torrent_task(t.url, t.filename):
            return
        live = self._live_file_entries(t)
        entries = getattr(self, "_file_entries", None) or []
        if live and len(live) != len(self._file_bars):
            self._populate_static(t)      # metadata arrived, file list changed
            return
        if not live and not entries:
            return
        # Look each row up by its aria2 INDEX, not by position. Once the table
        # is sorted the on-screen order is no longer the engine's, and a zip()
        # would paint every file's progress onto somebody else's row.
        for row, bar in enumerate(self._file_bars):
            if row < len(self._file_row_widgets):
                idx, cb, size = self._file_row_widgets[row]
                selected = cb.isChecked()
            else:
                idx, selected = row, True
            if live:
                if not 0 <= idx < len(live):
                    continue
                _rel, size, completed, _sel = live[idx]
            else:
                if not 0 <= idx < len(entries):
                    continue
                size = entries[idx]["size"]
                completed = entries[idx]["completed"]
            if 0 <= idx < len(entries):
                entries[idx]["completed"] = completed
                entries[idx]["selected"] = selected
            pct = self._file_pct(size, completed)
            partial = bool(completed and pct < 100)
            bar.setProperty("hf_partial", partial)
            if not selected:
                bar.setFormat("Skipped")
            elif completed is None:
                bar.setFormat("—")
            else:
                # A file with a few bytes rounds to "0%", which made the
                # Downloading tile count rows that all read zero. Say <1%.
                bar.setFormat("<1%" if pct == 0 and completed > 0 else f"{pct}%")
            bar.setValue(pct)
            self._style_file_bar(bar, pct, skipped=not selected)
        self._tally()

    def _add_sorted_file_rows(self, add_row):
        """Emit the file rows in the current sort order. By path - the
        default - each folder's row comes before what is in it: a folder had
        no row at all, its files were only indented (reported 2026-10-29).
        Sorted by size or progress the files are listed flat, each with its
        folder in its name.

        `add_row` is _populate_static's row builder, passed in so this can be
        reused for a re-sort without rebuilding the whole drawer.
        """
        tree = getattr(self, "_sort_col", None) in (None, 0)
        sizes = {}                                 # folder path -> what is in it
        for e in self._file_entries:
            parts = e["rel"].split("/")
            for n in range(1, len(parts)):
                folder = "/".join(parts[:n])
                sizes[folder] = sizes.get(folder, 0) + e["size"]
        for e in self._sorted_entries():
            rel, size = e["rel"], e["size"]
            completed, selected = e["completed"], e["selected"]
            parts = rel.split("/")
            if tree:
                for n in range(1, len(parts)):
                    folder = "/".join(parts[:n])
                    if folder in sizes:             # its row once, before its first file
                        self._add_folder_row(folder, parts[n - 1], n - 1, sizes.pop(folder))
            name, depth = (parts[-1], len(parts) - 1) if tree else (rel, 0)
            pct = self._file_pct(size, completed)
            if not selected:
                status = "Skipped"
            elif pct >= 100:
                status = "Completed"
            elif completed:
                status = "Downloading"
            elif completed is None:
                status = "Progress unknown until this download runs again"
            else:
                status = "Downloading" if getattr(self, "_downloading", False) else "Idle"
            add_row(e["index"], name, size, False, pct, status, depth,
                    selected, partial=bool(completed and pct < 100),
                    unknown=completed is None, key=rel, in_tree=tree)

    def _add_folder_row(self, key, name, depth, size):
        """A folder's row: its name, its size, and one box for all of it
        (_tick_folder) - ticked, unticked or part, as its files are."""
        r = self.files_table.rowCount()
        self.files_table.insertRow(r)
        w = QWidget()
        h = QHBoxLayout(w); h.setContentsMargins(4 + depth * 16, 2, 4, 2); h.setSpacing(8)
        arrow = QToolButton()
        arrow.setAutoRaise(True)
        arrow.setFixedSize(16, 16)
        arrow.setIconSize(QSize(12, 12))
        arrow.setCursor(Qt.PointingHandCursor)
        arrow.setStyleSheet("QToolButton { border: none; background: transparent; }")
        arrow.setFocusPolicy(Qt.NoFocus)
        arrow.clicked.connect(lambda _=False, k=key: self._fold(k))
        self._fold_arrows[key] = arrow
        self._style_arrow(key)
        cb = QCheckBox()
        cb.setFocusPolicy(Qt.NoFocus)
        cb.setTristate(True)
        cb.clicked.connect(lambda _=False, k=key: self._tick_folder(k))
        icon = QLabel(); icon.setPixmap(themed_icon("folder", COLORS["warning"]).pixmap(16, 16))
        from gui2.download_card import ElideLabel
        lbl = ElideLabel(name); lbl.setStyleSheet("background: transparent;")
        lbl.setToolTip(plain_tip(name))
        h.addWidget(arrow)
        h.addWidget(cb)
        h.addWidget(icon)
        h.addWidget(lbl, 1)
        item = QTableWidgetItem()
        item.setData(Qt.UserRole, key)
        self.files_table.setItem(r, 0, item)
        self.files_table.setCellWidget(r, 0, w)
        sz = QTableWidgetItem(human_size(size))
        sz.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sz.setForeground(QColor(COLORS['muted']))
        self.files_table.setItem(r, 1, sz)
        self._folder_rows.append((r, key, cb))

    def _fold(self, folder):
        """A folder's arrow: hide what is in it, or show it again. Kept for
        the torrent while the app runs, through re-sorts and reopening."""
        self._collapsed ^= {folder}
        self._style_arrow(folder)
        self._filter_files()

    def _style_arrow(self, folder):
        folded = folder in self._collapsed
        arrow = self._fold_arrows[folder]
        arrow.setIcon(themed_icon("chevron-right" if folded else "chevron-down", "muted"))
        arrow.setToolTip("Show what is in it" if folded else "Hide what is in it")

    def _tick_folder(self, folder):
        """A folder's box: all of it on - or off, when all of it is on - as
        one change for aria2 (_set_files)."""
        inside = folder + "/"
        boxes = [cb for (_r, path), (_i, cb, _s) in zip(self._file_places, self._file_row_widgets)
                 if path.startswith(inside)]
        on = not all(cb.isChecked() for cb in boxes)
        row = next((r for r, k, _b in self._folder_rows if k == folder), -1)
        picked = self._picked_files() if self._spreads(row) else set()
        self._set_files(lambda shown, path: on if path.startswith(inside) or path in picked
                        else None)

    def _spreads(self, row):
        """A box on one of several selected rows ticks them all (asked
        2026-10-31), as in a file list; on a row not selected, only its own."""
        t = self.files_table
        return (row >= 0 and t.selectionModel().isRowSelected(row)
                and len(self._picked_files()) > 1)

    def _box_changed(self, row, cb):
        if self._spreads(row):
            on, picked = cb.isChecked(), self._picked_files()
            self._set_files(lambda _shown, path: on if path in picked else None)
        else:
            self._apply_file_selection()

    def _sorted_entries(self):
        """File rows in display order.

        Size and progress sort by VALUE, not by the text in the cell: "1.2 GB"
        must come after "900 MB", and "<1%" is not a number at all.
        """
        rows = list(getattr(self, "_file_entries", []) or [])
        col = getattr(self, "_sort_col", None)
        if col == 1:
            key = lambda e: e["size"]
        elif col == 2:
            key = lambda e: (e["selected"],
                             self._file_pct(e["size"], e["completed"]))
        else:
            # by path, a part at a time: a folder's files together, its
            # folders before its files, as Explorer lists them
            def key(e):
                parts = e["rel"].split("/")
                return [(i == len(parts) - 1, p.lower(), p) for i, p in enumerate(parts)]
        return sorted(rows, key=key, reverse=bool(getattr(self, "_sort_desc", False)))

    def _sort_files(self, col):
        """Click a header to sort: first click ascending, again for descending.

        Rebuilt rather than handed to QTableWidget.setSortingEnabled, because
        the Name and Progress cells are WIDGETS — Qt's own sort reorders items
        and leaves cell widgets pinned to their row, so every checkbox and
        progress bar would end up against the wrong file.
        """
        if not getattr(self, "_file_entries", None):
            return
        if col == getattr(self, "_sort_col", None):
            self._sort_desc = not getattr(self, "_sort_desc", False)
        else:
            self._sort_col, self._sort_desc = col, False
        self.files_table.horizontalHeader().setSortIndicator(
            col, Qt.DescendingOrder if self._sort_desc else Qt.AscendingOrder)
        # the task the drawer is already showing — not a fresh lookup through
        # the parent window, which is not always reachable and would make a
        # header click silently do nothing
        t = getattr(self, "_task_ref", None)
        if t is not None:
            self._populate_static(t)

    def _filter_files(self):
        query = self.file_search.text().lower()
        folders = getattr(self, "_folder_rows", None) or []
        at = {r for r, _k, _b in folders}
        # folded folders that have a row: sorted flat, nothing could unfold them
        folded = getattr(self, "_collapsed", set()) & {k for _r, k, _b in folders}

        def tucked(path):
            parts = path.split("/")
            return any("/".join(parts[:n]) in folded for n in range(1, len(parts)))

        within = set()                         # folders of the files shown
        for row in range(self.files_table.rowCount()):
            item = self.files_table.item(row, 0)
            if item and row not in at:
                path = item.data(Qt.UserRole) or ""
                # a search shows what it finds, folded or not
                self.files_table.setRowHidden(
                    row, query not in path.lower() if query else tucked(path))
                if query in path.lower():
                    parts = path.split("/")
                    within.update("/".join(parts[:n]) for n in range(1, len(parts)))
        for row, folder, _box in folders:      # a folder shows while something in it does
            self.files_table.setRowHidden(
                row, folder not in within if query else tucked(folder))
        for arrow in getattr(self, "_fold_arrows", {}).values():
            arrow.setEnabled(not query)
        # with a search, the buttons act on what it shows - and say so
        self.btn_only.setVisible(bool(query))
        self.btn_select_all.setText(" Select these" if query else " Select All")
        self.btn_select_none.setText(" Unselect these" if query else " Select None")

    def _set_all_files(self, state):
        """Tick or untick every file shown - all of them, or what a search shows."""
        self._set_files(lambda shown, _path: state if shown else None)

    def _picked_files(self):
        """The files the selected rows stand for: a file's row for itself, a
        folder's for its files - those a search shows, while there is one."""
        t = self.files_table
        rows = {i.row() for i in t.selectionModel().selectedRows()
                if not t.isRowHidden(i.row())}              # Ctrl+A takes hidden rows too
        folders = tuple(k + "/" for r, k, _b in getattr(self, "_folder_rows", None) or []
                        if r in rows)
        query = self.file_search.text().lower()
        return {path for r, path in getattr(self, "_file_places", None) or []
                if r in rows or (path.startswith(folders) and query in path.lower())}

    def _tick_picked(self, on=None):
        """Tick or untick the selected files at once. None (Space): untick
        them when all are ticked, else tick them all."""
        picked = self._picked_files()
        if not picked:
            return
        if on is None:
            on = not all(cb.isChecked() for (_i, cb, _s), (_r, path)
                         in zip(self._file_row_widgets, self._file_places) if path in picked)
        self._set_files(lambda _shown, path: on if path in picked else None)

    def _files_menu(self, pos):
        """Right-click: tick or untick the selected rows - or the row under
        the mouse, when it is not one of them."""
        t = self.files_table
        row = t.rowAt(pos.y())
        if row < 0:
            return
        if not t.selectionModel().isRowSelected(row):
            t.selectRow(row)
        win = self._window()
        menu = win._menu() if hasattr(win, "_menu") else QMenu(t)    # the cards' look
        menu.addAction("Check selected", lambda: self._tick_picked(True))
        menu.addAction("Uncheck selected", lambda: self._tick_picked(False))
        menu.addAction("Check only selected", self._only_picked)
        menu.exec(t.viewport().mapToGlobal(pos))

    def _only_picked(self):
        picked = self._picked_files()
        if picked:
            self._set_files(lambda _shown, path: path in picked)

    def eventFilter(self, obj, e):
        # Space ticks or unticks the selected files (Qt's own Space would
        # only change which row is current)
        if (obj is getattr(self, "files_table", None) and e.type() == QEvent.KeyPress
                and e.key() == Qt.Key_Space and not e.modifiers()):
            self._tick_picked()
            return True
        return super().eventFilter(obj, e)

    def _set_files(self, pick):
        """Tick or untick many files at once - pick(shown, path) says what
        each file gets, None to leave it - and tell aria2 once. Ticked one by
        one, a hundred files were a hundred changes sent to the engine."""
        rows = getattr(self, "_file_row_widgets", None)
        if not rows:
            return
        query = self.file_search.text().lower()
        for (_idx, cb, _sz), (_row, path) in zip(rows, self._file_places):
            # what the search shows - not what is on screen: a folded
            # folder's files are still in "all"
            want = pick(query in path.lower(), path)
            if want is not None and cb.isChecked() != want:
                cb.blockSignals(True)
                cb.setChecked(want)
                cb.blockSignals(False)
        self._apply_file_selection()
        self._tally()

    def _logs_tab(self):
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(14, 14, 14, 14); v.setSpacing(12)
        
        # Top toolbar
        top_bar = QHBoxLayout()
        
        self.log_filter_combo = QComboBox()
        self.log_filter_combo.addItems(["All Logs", "INFO", "SUCCESS", "ERROR", "WARNING"])
        self.log_filter_combo.currentTextChanged.connect(self._filter_logs)
        self.log_filter_combo.setFixedWidth(120)
        self.log_filter_combo.setStyleSheet(f"QComboBox {{ background: {COLORS['surface2']}; color: {COLORS['text']}; border: 1px solid {COLORS['border']}; border-radius: 6px; padding: 4px; }}")
        
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Search logs...")
        self.log_search.textChanged.connect(self._filter_logs)
        self.log_search.addAction(themed_icon("search", "muted"), QLineEdit.LeadingPosition)
        self.log_search.setStyleSheet(f"QLineEdit {{ background: {COLORS['surface2']}; color: {COLORS['text']}; border: 1px solid {COLORS['border']}; border-radius: 6px; padding: 4px; }}")
        
        self.clear_logs_btn = QPushButton(" Clear Logs")
        self.clear_logs_btn.setIcon(themed_icon("trash", "text"))
        self.clear_logs_btn.setObjectName("ghost")
        self.clear_logs_btn.setStyleSheet(f"QPushButton {{ padding: 4px 12px; font-weight: 600; background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 7px; }} QPushButton:hover {{ background: {COLORS['card_hover']}; }}")
        self.clear_logs_btn.clicked.connect(self._clear_logs)
        
        top_bar.addWidget(self.log_filter_combo)
        top_bar.addWidget(self.log_search, 1)
        top_bar.addWidget(self.clear_logs_btn)
        v.addLayout(top_bar)
        
        # Table
        self.logs_table = QTableWidget()
        self.logs_table.setColumnCount(4)
        self.logs_table.setHorizontalHeaderLabels(["Time", "Level", "Source", "Message"])
        self.logs_table.verticalHeader().setVisible(False)
        self.logs_table.setShowGrid(False)
        self.logs_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.logs_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.logs_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.logs_table.setStyleSheet(
            f"QTableWidget {{ background: {COLORS['surface']}; border: 1px solid {COLORS['border']}; border-radius: 6px; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {COLORS['border']}; padding: 4px; }}"
            f"QHeaderView::section {{ background: {COLORS['surface2']}; color: {COLORS['muted']}; border: none; padding: 6px; font-weight: bold; border-bottom: 1px solid {COLORS['border']}; }}"
        )
        
        header = self.logs_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.logs_table.setColumnWidth(0, 80)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.logs_table.setColumnWidth(1, 90)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.logs_table.setColumnWidth(2, 110)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        
        v.addWidget(self.logs_table, 1)
        
        # Bottom toolbar
        bot_bar = QHBoxLayout()
        self.logs_count_lbl = QLabel("Showing 0 of 0 logs")
        self.logs_count_lbl.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(12)};")
        
        self.export_logs_btn = QPushButton(" Export Logs")
        self.export_logs_btn.setIcon(themed_icon("download", "white"))
        self.export_logs_btn.setStyleSheet(f"background: {COLORS['accent_fill']}; color: {COLORS['on_accent']}; border-radius: 4px; padding: 6px 12px; font-weight: bold;")
        self.export_logs_btn.clicked.connect(self._export_logs)
        
        bot_bar.addWidget(self.logs_count_lbl)
        bot_bar.addStretch()
        bot_bar.addWidget(self.export_logs_btn)
        v.addLayout(bot_bar)
        
        return w

    def _filter_logs(self):
        query = self.log_search.text().lower()
        level_filter = self.log_filter_combo.currentText()
        visible_count = 0
        total_count = self.logs_table.rowCount()
        
        for row in range(total_count):
            level_item = self.logs_table.item(row, 1)
            msg_item = self.logs_table.item(row, 3)
            src_item = self.logs_table.item(row, 2)
            if not level_item or not msg_item: continue
            
            lvl = level_item.data(Qt.UserRole)
            txt = msg_item.text().lower() + (src_item.text().lower() if src_item else "")
            
            show = True
            if level_filter != "All Logs" and lvl != level_filter:
                show = False
            if query and query not in txt:
                show = False
                
            self.logs_table.setRowHidden(row, not show)
            if show:
                visible_count += 1
                
        self.logs_count_lbl.setText(f"Showing {visible_count:,} of {total_count:,} logs")

    def _clear_logs(self):
        if not self._tid: return
        t = self.parent().queue.get_task(self._tid)
        if t and hasattr(t, "events"):
            t.events.clear()
            self._log_stamp = None
            self.update_live(t, 0.0)
            
    def _export_logs(self):
        if not self._tid: return
        t = self.parent().queue.get_task(self._tid)
        if not t: return
        path, _ = QFileDialog.getSaveFileName(self, "Export Logs", f"{t.filename}.log", "Log Files (*.log *.txt)")
        if not path: return
        try:
            with open(path, 'w', encoding='utf-8') as f:
                for ev in getattr(t, "events", []):
                    ts = ev.get("time", 0) if isinstance(ev, dict) else ev[0]
                    msg = ev.get("message", "") if isinstance(ev, dict) else ev[1]
                    lvl = ev.get("level", "INFO") if isinstance(ev, dict) else "INFO"
                    src = ev.get("source", "System") if isinstance(ev, dict) else "System"
                    from datetime import datetime
                    time_str = datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else ""
                    f.write(f"[{time_str}] [{lvl}] [{src}] {msg}\n")
        except Exception as e:
            print(f"Failed to export logs: {e}")

    # ---- small actions ----
    def _emit(self, action):
        if self._tid:
            self.action.emit(action, self._tid)

    def _flash(self, btn, text="Copied ✓"):
        old = btn.text()
        btn.setText(text)
        QTimer.singleShot(1200, lambda: btn.setText(old))

    def _copy_link(self):
        if self._url:
            QApplication.clipboard().setText(self._url)
            self._flash(self._copy_btn)

    def _copy_path(self):
        if getattr(self, "_full_path", ""):
            QApplication.clipboard().setText(self._full_path)

    def _style_pin(self):
        on = self._pinned
        self.pin_btn.setStyleSheet(
            f"QPushButton {{ background: {COLORS['accent'] if on else 'transparent'};"
            f" border: 1px solid {COLORS['accent'] if on else 'transparent'};"
            f" border-radius: 8px; font-size: {fpx(13)}; }}"
            f"QPushButton:hover {{ background: {COLORS['accent'] if on else COLORS['surface2']}; }}")

    def _toggle_pin(self):
        self._pinned = not self._pinned
        self._style_pin()

    def _style_bar(self, col):
        if col == self._bar_color:
            return
        self._bar_color = col
        self.bar.setStyleSheet(
            f"QProgressBar{{background:{COLORS['surface2']};border:none;border-radius:3px;max-height:6px;}}"
            f"QProgressBar::chunk{{background:{col};border-radius:3px;}}")

    def _fill(self, key, lines, empty=None):
        """Populate a list tab. `empty` = (icon, title, sub) renders a friendly
        centred empty state instead of a bare dash."""
        lay = getattr(self, f"_{key}_lay")
        while lay.count():
            it = lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not lines and empty:
            # widgets go straight into the tab layout (not a nested fixed box) so
            # the word-wrapped subtitle gets its full height and never clips
            icon, title, sub = empty
            lay.addSpacing(44)
            ic = QLabel(); ic.setAlignment(Qt.AlignCenter)
            ic.setPixmap(themed_icon(icon, COLORS['muted']).pixmap(34, 34))
            ic.setStyleSheet("background: transparent;")
            tl = QLabel(title); tl.setAlignment(Qt.AlignCenter)
            tl.setStyleSheet(f"color: {COLORS['text']}; font-weight: 800; font-size: {fpx(13)}; background: transparent;")
            sb = QLabel(sub); sb.setAlignment(Qt.AlignCenter); sb.setWordWrap(True)
            sb.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(12)}; background: transparent;")
            lay.addWidget(ic)
            lay.addSpacing(6)
            lay.addWidget(tl)
            lay.addWidget(sb)
            lay.addStretch()
            return
        for text, mono in lines:
            l = QLabel(text); l.setWordWrap(True); l.setTextFormat(Qt.PlainText)
            # selectable so users can highlight + Ctrl+C an error / URL / header
            l.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            l.setCursor(Qt.IBeamCursor)
            style = f"color: {COLORS['text']}; background: transparent;"
            if mono:
                style += f" font-family: Consolas, monospace; font-size: {fpx(11)};"
            l.setStyleSheet(style)
            lay.addWidget(l)
        if not lines:
            e = QLabel("—"); e.setStyleSheet(f"color: {COLORS['muted']}; background: transparent;")
            lay.addWidget(e)
        lay.addStretch()

    # ---- open / close ----
    # ---- resizing: drag the left edge ----
    GRIP = 6                     # px of the left edge that starts a drag
    MIN_W, MAX_W = 320, 900

    def _clamp_width(self, w):
        return max(self.MIN_W, min(self.MAX_W, int(w)))

    def _on_grip(self, pos):
        return pos.x() <= self.GRIP

    def mouseMoveEvent(self, e):
        if self._drag_from is not None:
            # dragging LEFT widens it, so the delta is inverted
            delta = self._drag_from - e.globalPosition().toPoint().x()
            self.setFixedWidth(self._clamp_width(self._drag_w0 + delta))
            w = self.parentWidget()
            if w is not None:
                self._reposition(w)
            e.accept()
            return
        self.setCursor(Qt.SizeHorCursor if self._on_grip(e.position().toPoint())
                       else Qt.ArrowCursor)
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._on_grip(e.position().toPoint()):
            self._drag_from = e.globalPosition().toPoint().x()
            self._drag_w0 = self.width()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag_from is not None:
            self._drag_from = None
            self._user_width = self.width()
            win = self._window()
            if win is not None and hasattr(win, "_extras"):
                win._extras["drawer_width"] = self._user_width
                try:
                    win._save_settings()
                except Exception:
                    pass
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def _reposition(self, host):
        """Keep the drawer pinned to the right edge at its current width."""
        try:
            self.setGeometry(host.width() - self.width(), 0,
                             self.width(), host.height())
        except Exception:
            pass

    def _window(self):
        """The DownloadAppV2 that owns this drawer (it holds the queue).

        NOT QApplication.instance() — that has no `queue`, so looking there
        made every file-selection change silently do nothing.
        """
        w = self.parent()
        while w is not None and not hasattr(w, "queue"):
            w = w.parent()
        return w

    _TORRENT_ORDER_TIP = (
        "Fetch the biggest file from its start, a block at a time, so a video "
        "can play before the torrent finishes. Each block costs a moment's "
        "reconnect, so leave it off when you only want the whole torrent fast.")
    _PLAIN_ORDER_TIP = (
        "Fetch the video from its start, a block at a time, so it can play in "
        "VLC before it finishes (Play now in the card's menu).")

    def _set_in_order(self, on):
        win = self._window()
        t = win.queue.get_task(self._tid) if win and self._tid else None
        if t and bool(getattr(t, "in_order", False)) != on:
            t.in_order = on                 # the engine reads it on its next poll
            t.log_event("Download in order " + ("on" if on else "off"))
            if hasattr(win, "_save_state"):
                win._save_state()

    def _show_pieces(self, t, is_tor):
        count, _plen = getattr(t, "tor_pieces", (0, 0))
        plain = not is_tor and play.can_play(t)
        self.in_order.setVisible((is_tor or plain) and t.status != T.COMPLETED)
        tip = self._PLAIN_ORDER_TIP if plain else self._TORRENT_ORDER_TIP
        if self.in_order.toolTip() != tip:
            self.in_order.setToolTip(tip)
        # Play now switches in order on, so in order is also "waiting to play"
        watch = plain and bool(getattr(t, "in_order", False)) and t.status != T.COMPLETED
        self._watch_key.setVisible(watch)
        self.ov_watch.setVisible(watch)
        if watch:
            self.ov_watch.setText(f"{human_size(t.front())} from the start")
        if self.in_order.isChecked() != bool(getattr(t, "in_order", False)):
            self.in_order.blockSignals(True)
            self.in_order.setChecked(bool(getattr(t, "in_order", False)))
            self.in_order.blockSignals(False)
        if not is_tor or not count:
            self.pieces.hide()
            return
        have = _torrent.pieces_have(getattr(t, "tor_bitfield", ""), count)
        if t.status == T.COMPLETED and not any(have):
            have = [True] * count
        if len(have) != count:
            have = [False] * count
        # getPeers is a round trip on the GUI thread: only while it is on screen
        counts = (self._avail_counts(t, count)
                  if t.status == T.DOWNLOADING and self.tabs.currentIndex() == 0 else None)
        self.pieces.set_pieces(have, counts)
        self.pieces.show()

    def _avail_counts(self, t, count):
        """Copies of each piece among the connected peers, asked of aria2 at
        most every 3 s (the last answer in between)."""
        tid, at, counts = self._avail
        now = time.monotonic()
        if tid == t.id and now - at < 3:
            return counts
        gid = getattr(t, "gid", None)
        if not gid:
            return None
        try:
            import aria2d
            peers = aria2d.DAEMON.quick_call("aria2.getPeers", gid,
                                             timeout=GUI_RPC_TIMEOUT) or []
        except Exception:
            # not again before the 3 s are up: asked on every half-second tick,
            # a busy daemon held the window up each time
            self._avail = (t.id, now, counts if tid == t.id else None)
            return self._avail[2]
        from gui2.pieces_bar import piece_counts
        bits = ["f" * ((count + 3) // 4) if str(p.get("seeder", "")).lower() == "true"
                else p.get("bitfield", "") for p in peers]
        counts = piece_counts(bits, count, _torrent.pieces_bits)
        self._avail = (t.id, now, counts)
        return counts

    def _apply_file_selection(self):
        if not getattr(self, "_file_row_widgets", None):
            return
        # aria2 indexes files from 1
        selected = [str(idx + 1) for idx, cb, _ in
                    sorted(self._file_row_widgets, key=lambda w: w[0]) if cb.isChecked()]
        t = getattr(self, "_task_ref", None)
        win = self._window()
        if win:
            t = next((x for x in win.queue.tasks if x.id == self._tid), t)
        # is_torrent_task(), not a task attribute that never existed
        if not t or not _torrent.is_torrent_task(t.url, t.filename):
            return
        if not selected:
            # aria2 reads an empty select-file as "everything", so nothing is
            # sent: the choice stays as it was until a file is ticked again -
            # Select None, then the one wanted, works - and a running torrent
            # is paused, for "none of these" means stop. The first file in the
            # list used to be ticked again - one just unticked - and fetched
            # (2026-11-02).
            running = t.status in (T.DOWNLOADING, T.QUEUED)
            if running and win:
                win.queue.pause_task(t)
            toasts = getattr(win, "_toasts", None) if win else None
            if toasts:
                toasts.show("info", "Paused" if running else "Nothing ticked",
                            ("No file is ticked, so the torrent is paused. " if running
                             else "")
                            + "Tick the files to fetch; nothing changes until one is.")
            self._refresh_files(t)
            return
        if win:
            win.queue.change_torrent_files(self._tid, ",".join(selected))
        self._refresh_files(t)

    def _load(self, t):
        """Point the drawer at a task and refresh its content (no slide)."""
        self._tid = t.id
        self.graph.reset()
        self._populate_static(t)
        self.update_live(t, 0.0)

    def open_for(self, t, slide=True):
        self._load(t)
        self.reposition()
        self.show(); self.raise_()
        if not slide:                    # back where it was, after a re-skin
            self.reposition()
            return
        start = QPoint(self.parent().width(), 0)
        end = QPoint(self.parent().width() - self.width(), 0)
        self.move(start)
        self.anim.stop(); self.anim.setStartValue(start); self.anim.setEndValue(end); self.anim.start()
        if hasattr(self, 'op_anim'):
            self.op_anim.stop()
            self.op_anim.setStartValue(0.0)
            self.op_anim.setEndValue(1.0)
            self.op_anim.start()

    def retarget(self, t):
        """Swap to another task while already open — quick cross-fade, no slide.
        A pinned drawer stays on its task while the user selects others."""
        if not self.isVisible() or t.id == self._tid or self._pinned:
            return
        self._load(t)
        self.raise_()
        if hasattr(self, 'op_anim'):
            self.op_anim.stop()
            self.op_anim.setStartValue(0.35)
            self.op_anim.setEndValue(1.0)
            self.op_anim.start()

    def close_drawer(self):
        self._tid = None
        if self._pinned:
            self._pinned = False
            self._style_pin()
        self.hide()

    def reposition(self):
        if self.parent():
            bar = getattr(self.parent(), "status_bar", None)     # stays in sight
            self.setFixedHeight(self.parent().height() - (bar.height() if bar else 0))
            if not self.isVisible():
                return
            self.move(self.parent().width() - self.width(), 0)

    def _primary(self):
        if self._tid:
            self.action.emit(self._primary_action, self._tid)

    # ---- data ----
    def _populate_static(self, t):
        self._task_ref = t          # so a header click can re-sort in place
        self.h_name.setText(t.filename or "download")
        self._url = t.url or ""
        is_tor = _torrent.is_torrent_task(t.url, t.filename)
        try:
            from gui2.download_card import _CAT_ICON
            cat = utils.category_of(t)
            ic_name, ic_color = _CAT_ICON.get(cat, ("document", COLORS['muted']))
            if is_tor: ic_name, ic_color = "magnet", COLORS['accent']
        except Exception:
            ic_name, ic_color = "document", COLORS['muted']
        self.h_icon.setPixmap(themed_icon(ic_name, ic_color).pixmap(22, 22))
        # middle-elide the path so it stays one line; full path in the tooltip
        # (and _copy_path copies the full value, not the elided display)
        self._full_path = t.save_path or ""
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(self.ov_path.font())
        self.ov_path.setWordWrap(False)
        self.ov_path.setText(fm.elidedText(self._full_path, Qt.ElideMiddle, 250) if self._full_path else "—")
        self.ov_path.setToolTip(plain_tip(self._full_path))
        self.ov_created.setText(humanize_age(getattr(t, "added", 0)) or "—")

        # Network facts that don't change mid-download
        if is_tor:
            self.ov_proto.setText("BitTorrent")
            self.ov_range.setText("—")
        else:
            scheme = (t.url or "").split(":", 1)[0].upper()
            self.ov_proto.setText(scheme or "—")
            self.ov_range.setText("Yes" if t.supports_range else "No")
            
        # Extract trackers statically once
        self._static_trackers = []
        if is_tor:
            import torrent
            if t.url and t.url.startswith("magnet:"):
                extracted = torrent.magnet_trackers(t.url)
                self._static_trackers.extend(extracted)
                import trackers
                for pt in trackers.current():
                    if pt not in self._static_trackers:
                        self._static_trackers.append(pt + " (Public)")
            else:
                # a .torrent: the trackers added to it, then its file's - the
                # file it was added from, or the app's copy once that is gone
                self._static_trackers.extend(torrent.trackers_of(t))

        self._file_row_widgets = []
        self._file_bars = []
        self._file_places = []        # (table row, path) per file: folder rows sit between
        self._folder_rows = []        # (table row, path, box) per folder
        self._fold_arrows = {}        # path -> its arrow
        self._own_bar = None          # a plain download's one bar
        self._collapsed = self._folds.setdefault(t.id, set())
        self.files_table.setRowCount(0)

        sp = t.save_path
        total_sz = 0
        total_files = 0
        done_files = 0
        active_files = 0
        
        def add_file_row(idx, name, size, is_folder, pct, status_str, indent=0,
                         selected=True, partial=False, unknown=False, key=None,
                         in_tree=False):
            r = self.files_table.rowCount()
            self.files_table.insertRow(r)

            # Col 0: Name (Checkbox + Icon + Label)
            w = QWidget()
            h = QHBoxLayout(w); h.setContentsMargins(4 + indent*16, 2, 4, 2); h.setSpacing(8)
            if in_tree:
                gap = QWidget(); gap.setFixedSize(16, 16)    # where a folder has its arrow
                h.addWidget(gap)
            cb = QCheckBox()
            cb.setFocusPolicy(Qt.NoFocus)     # the table keeps the keys: Space, arrows
            # set state BEFORE connecting, or restoring aria2's own selection
            # would fire _apply_file_selection and push it straight back
            cb.setChecked(selected)
            cb.stateChanged.connect(lambda *_, row=r, box=cb: self._box_changed(row, box))
            # retally immediately so the size drops the moment it is unticked
            cb.stateChanged.connect(lambda *_: self._tally())
            ic_name = "folder" if is_folder else "document"
            ic_color = COLORS["warning"] if is_folder else "muted"   # a name themed_icon does not know paints black
            icon = QLabel(); icon.setPixmap(themed_icon(ic_name, ic_color).pixmap(16, 16))
            # elide rather than clip: the drawer is narrow and a long release
            # name was being cut off mid-character with no ellipsis
            from gui2.download_card import ElideLabel
            lbl = ElideLabel(name); lbl.setStyleSheet("background: transparent;")
            lbl.setToolTip(plain_tip(name))
            h.addWidget(cb)
            h.addWidget(icon)
            h.addWidget(lbl, 1)
            
            name_item = QTableWidgetItem()
            name_item.setData(Qt.UserRole, key or name)      # what a search reads
            self.files_table.setItem(r, 0, name_item)
            self.files_table.setCellWidget(r, 0, w)
            
            # Col 1: Size
            sz_item = QTableWidgetItem(human_size(size))
            sz_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            sz_item.setForeground(QColor(COLORS['muted']))
            self.files_table.setItem(r, 1, sz_item)
            
            # Col 2: Progress — a real bar, driven by _refresh_files
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(pct)
            bar.setFixedHeight(16)
            bar.setTextVisible(True)
            bar.setProperty("hf_partial", bool(partial))
            if not selected:
                bar.setFormat("Skipped")
            elif unknown:
                # We have no per-file numbers for this task — showing "0%" here
                # asserted that nothing had downloaded, on torrents the engine
                # reports as complete.
                bar.setFormat("—")
            elif pct == 0 and partial:
                bar.setFormat("<1%")          # has bytes, just not a whole %
            else:
                bar.setFormat(f"{pct}%")
            bar.setToolTip(status_str)
            self._style_file_bar(bar, pct, skipped=not selected)
            self.files_table.setCellWidget(r, 2, bar)

            self._file_row_widgets.append((idx, cb, size))
            self._file_bars.append(bar)
            self._file_places.append((r, key or name))
            
        if is_tor:
            # aria2's live file list wins when the engine has reported it; the
            # static .torrent listing is the fallback before metadata arrives.
            live = self._live_file_entries(t)
            # No numbers read yet (they are saved with the task since
            # 2026-10-29; one saved before has none). A finished torrent's
            # files ARE all present, so say so; otherwise completed stays None
            # and the row shows "—" rather than claiming a confident 0%.
            done_all = t.status == T.COMPLETED
            entries = live
            if not entries:
                listed = _torrent.list_files(t)
                keep = _torrent.picked(getattr(t, "selected_files", ""), len(listed))
                entries = [(rel, size, size if done_all and n in keep else None, n in keep)
                           for n, (rel, size) in enumerate(listed, 1)]
            if not entries:
                self.files_table.setRowCount(1)
                self.files_table.setSpan(0, 0, 1, 3)
                wait_item = QTableWidgetItem("Waiting for torrent metadata...")
                wait_item.setTextAlignment(Qt.AlignCenter)
                wait_item.setForeground(QColor(COLORS['muted']))
                self.files_table.setItem(0, 0, wait_item)
            else:
                # Kept as DATA so the table can be re-sorted without going back
                # to the engine, and so every row carries the aria2 index it
                # came from — select-file and the progress refresh both key off
                # that index once the display order stops matching the engine's.
                self._file_entries = [
                    {"index": i, "rel": rel, "size": size,
                     "completed": completed, "selected": selected}
                    for i, (rel, size, completed, selected) in enumerate(entries)
                ]
                self._downloading = (t.status == T.DOWNLOADING)
                self._add_sorted_file_rows(add_file_row)
                self._filter_files()      # new rows keep the search and the folds
        else:
            if sp and os.path.isdir(sp):
                try:
                    for i, name in enumerate(sorted(os.listdir(sp))):
                        fp = os.path.join(sp, name)
                        sz = os.path.getsize(fp) if os.path.isfile(fp) else 0
                        total_sz += sz
                        total_files += 1
                        done_files += 1
                        add_file_row(i, name, sz, os.path.isdir(fp), 100, "Completed")
                except OSError: pass
            else:
                sz = t.total_size or 0
                total_sz += sz
                total_files += 1
                pct = 100 if t.status == T.COMPLETED else t.percent
                status_str = "Completed" if t.status == T.COMPLETED else ("Downloading" if t.status == T.DOWNLOADING else "Idle")
                if pct >= 100:
                    done_files += 1
                elif t.downloaded:
                    active_files += 1
                add_file_row(0, t.filename or "file", sz, False, pct, status_str)
                self._own_bar = self._file_bars[-1]

        self._tally()



        # Headers (cookies/auth stripped)
        is_tor = _torrent.is_torrent_task(t.url, t.filename)
        self.headers_stack.setCurrentIndex(1 if is_tor else 0)
        # the slot shows trackers for a torrent and request headers for an
        # HTTP download — say which, instead of always claiming 'Headers'
        self.tabs.setTabText(self._hdr_tab_index, "Trackers" if is_tor else "Headers")
        if is_tor:
            self._render_trackers(t)
        tab_index = self.tabs.indexOf(self.headers_stack)
        self.tabs.setTabText(tab_index, "Trackers" if is_tor else "Headers")
        
        if is_tor:
            trk = getattr(t, "trackers", [])
            lines = []
            for tr in trk:
                st = tr.get("status", "Unknown")
        else:
            self._fill_headers(t)

        # Logs: rendered as an event timeline by _render_logs (update_live
        # rebuilds it whenever the event count changes)
        self._log_stamp = None

    # ---- Logs timeline ----
    def _render_logs(self, t, events):
        self.logs_table.setRowCount(0)
        
        self.logs_table.setRowCount(len(events) + 1)
        
        def make_badge(level):
            l = QLabel(level)
            l.setAlignment(Qt.AlignCenter)
            bg, text_col = COLORS["info"], "white"
            if level == "SUCCESS": bg = COLORS["success"]
            elif level == "ERROR": bg = COLORS["error"]
            elif level == "WARNING": bg = COLORS["warning"]
            l.setStyleSheet(f"background: {bg}; color: {text_col}; border-radius: 4px; font-size: {fpx(10)}; font-weight: bold; padding: 2px 6px;")
            w = QWidget(); lay = QHBoxLayout(w); lay.setContentsMargins(4, 2, 4, 2); lay.addWidget(l)
            return w, level
            
        def make_item(text, color):
            item = QTableWidgetItem(text)
            item.setForeground(QColor(color))
            return item
            
        from datetime import datetime
        row_idx = 0
        
        # Added event
        added_ts = getattr(t, "added", 0)
        time_str = datetime.fromtimestamp(added_ts).strftime("%H:%M:%S") if added_ts else ""
        self.logs_table.setItem(row_idx, 0, make_item(time_str, COLORS["muted"]))
        
        badge_w, lvl = make_badge("SUCCESS")
        self.logs_table.setCellWidget(row_idx, 1, badge_w)
        lvl_item = QTableWidgetItem()
        lvl_item.setData(Qt.UserRole, lvl)
        self.logs_table.setItem(row_idx, 1, lvl_item)
        
        self.logs_table.setItem(row_idx, 2, make_item("System", COLORS["muted"]))
        self.logs_table.setItem(row_idx, 3, make_item("Added to queue", COLORS["text"]))
        row_idx += 1
        
        for ev in events:
            ts = ev.get("time", 0) if isinstance(ev, dict) else ev[0]
            msg = ev.get("message", "") if isinstance(ev, dict) else ev[1]
            lvl = ev.get("level", "INFO") if isinstance(ev, dict) else "INFO"
            src = ev.get("source", "System") if isinstance(ev, dict) else "System"
            
            time_str = datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else ""
            self.logs_table.setItem(row_idx, 0, make_item(time_str, COLORS["muted"]))
            
            badge_w, b_lvl = make_badge(lvl)
            self.logs_table.setCellWidget(row_idx, 1, badge_w)
            lvl_item = QTableWidgetItem()
            lvl_item.setData(Qt.UserRole, b_lvl)
            self.logs_table.setItem(row_idx, 1, lvl_item)
            
            self.logs_table.setItem(row_idx, 2, make_item(src, COLORS["muted"]))
            self.logs_table.setItem(row_idx, 3, make_item(msg, COLORS["text"]))
            row_idx += 1

        # Plain-text mirror of the table for copy-to-clipboard. A QTableWidget
        # cannot be pasted into a bug report, and this is the whole point of the
        # Logs tab, so keep the flat form alongside the rendered one.
        lines = [f"Added: {getattr(t, 'added', 0)}  [SUCCESS] System — Added to queue"]
        for ev in events:
            if isinstance(ev, dict):
                lines.append(f"{ev.get('time', 0)}  [{ev.get('level', 'INFO')}] "
                             f"{ev.get('source', 'System')} — {ev.get('message', '')}")
            elif isinstance(ev, (list, tuple)) and len(ev) == 2:
                lines.append(f"{ev[0]}  [INFO] System — {ev[1]}")
        lines.append(f"URL: {getattr(t, 'url', '')}")
        if getattr(t, "error", ""):
            lines.append(f"Error: {t.error}")
        self._log_lines = lines

        self._filter_logs()

    def _integrity_text(self, t):
        st = getattr(t, "hash_status", "")
        if st == "ok":
            return "Verified ✓"
        if st == "fail":
            return "Mismatch — file may be corrupt"
        if st == "nohash":
            return "No checksum published"
        if not utils.HASH_CHECK:
            return "Verification off (Settings → Advanced)"
        if t.status == T.COMPLETED:
            return "—"
        return "Checked after completion"

    def _files_shown(self):
        return self.tabs.currentIndex() == self.tabs.indexOf(self.files_table.parent())

    def _tab_shown(self, _index):
        """The Files tab, once opened, is brought up to date: the tick leaves
        it alone while another tab is shown (B33)."""
        t = getattr(self, "_task_ref", None)
        if t is not None and t.id == self._tid and self._files_shown():
            self._refresh_files(t)

    def update_live(self, t, bps):
        if t.id != self._tid:
            return
        is_tor = _torrent.is_torrent_task(t.url, t.filename)
        # every file row, twice a second on the window's thread: only while
        # they are on screen - a 6000-file torrent's tick took 0.45 s (B33)
        if self._files_shown():
            self._refresh_files(t)
        pct = 100 if t.status == T.COMPLETED else t.percent
        self.ov_pct.setText(f"{pct}%")
        self.bar.setValue(pct)
        col = _STATE_COLOR.get(t.status, COLORS["accent"])
        self._style_bar(col)
        self.ov_status.setText(str(t.status))
        self.ov_status.setStyleSheet(f"color: {col}; font-weight: 700; font-size: {fpx(12)}; background: transparent;")
        self._show_pieces(t, is_tor)
        self.ov_speed.setText(human_speed(bps) or "0 b/s")
        done = human_size(t.downloaded) if t.downloaded > 0 else "0 B"
        self.ov_done.setText(f"{done} / {human_size(t.total_size)}" if t.total_size else done)
        self.ov_fsize.setText(human_size(t.total_size) if t.total_size else "—")
        eta = fmt_eta((t.total_size - t.downloaded) / bps) if bps > 0 and t.total_size else ""
        self.ov_eta.setText(eta or "—")
        self.ov_hash.setText(self._integrity_text(t))
        digest = getattr(t, "sha256", "")
        if digest:
            self.ov_digest.setText(digest[:10] + "…" + digest[-10:])
            self.ov_digest.setToolTip(digest)
        else:
            self.ov_digest.setText("—")
            self.ov_digest.setToolTip("")
        self.graph.push(bps if t.status == T.DOWNLOADING else 0.0)

        # a plain download's one row follows it (a torrent's: _refresh_files)
        own = getattr(self, "_own_bar", None)
        if own is not None:
            own.setValue(pct)
            own.setFormat(f"{pct}%")
            self._style_file_bar(own, pct)

        # (trackers are rendered by _render_trackers from _populate_static)

        # Logs timeline: rebuild only when a new event landed
        events = list(t.events)
        stamp = (len(events), events[-1] if events else None)
        if stamp != getattr(self, "_log_stamp", None):
            self._log_stamp = stamp
            self._render_logs(t, events)

        # Connections
        if is_tor:
            self.ov_conns.setText(str(getattr(t, "tor_conns", 0)))
        else:
            per_line = getattr(t, "line_conns", None) or {}
            if t.status != T.DOWNLOADING:
                self.ov_conns.setText("0")
            elif len(per_line) > 1:             # spread over several internet connections
                self.ov_conns.setText(lines.describe(per_line))
            else:
                self.ov_conns.setText(str(getattr(t, "http_conns", 0)))
        self.files_fresh.setText(self._files_freshness(t))
        # peers/segments only matter while the Connections tab is on screen —
        # getPeers is an RPC round trip and this runs on the 500ms tick
        if self.tabs.currentIndex() == self.tabs.indexOf(self.conns_table.parent()):
            self._fill_conns(t, is_tor)

        # primary button
        if t.status == T.DOWNLOADING:
            self._primary_action = "pause"
            self.btn_primary.setIcon(themed_icon("pause", "text")); self.btn_primary.setText("  Pause")
        elif (t.status == T.QUEUED
              and float(getattr(t, "retry_after", 0) or 0) <= time.time()):
            self._primary_action = "start"
            self.btn_primary.setIcon(themed_icon("play", "text")); self.btn_primary.setText("  Start now")
        elif t.status in (T.PAUSED, T.ERROR, T.QUEUED, T.SCHEDULED):
            self._primary_action = "resume"
            self.btn_primary.setIcon(themed_icon("play", "text")); self.btn_primary.setText("  Resume")
        elif t.status == T.COMPLETED:
            self._primary_action = "open"
            self.btn_primary.setIcon(themed_icon("open", "text")); self.btn_primary.setText("  Open File")
        else:
            self._primary_action = "details"
