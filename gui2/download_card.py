"""DownloadCardWidget — one real QWidget per download (not a paint delegate).

Real child widgets give native buttons, hover/focus, selection and layout, which
removes the whole class of v1 paint-delegate bugs (hand-computed rects, overflow,
collapsed-sidebar mess, fragile hit-testing). Tens of rows, so cost is irrelevant.
"""
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QProgressBar, QSizePolicy,
    QCheckBox, QWidget
)
from PySide6.QtCore import Qt, Signal, QMimeData, QUrl, QPointF
from PySide6.QtGui import (
    QColor, QPainter, QPen, QPainterPath, QLinearGradient, QDrag
)

import os
import time

import plain_errors
import task as T
import utils
import torrent as _torrent
from gui.theme import human_size, human_speed, fmt_eta, humanize_age, plain_tip
from gui.icons import themed_icon
from gui2.palette import COLORS, animations_on, fpx
from gui2.graphing import moving_avg, smooth_path


def _swarm(t, now=None):
    """"3 seeds (120) · 2 peers (400)" for a torrent card, as uTorrent counts:
    connected seeds, connected peers that are not seeds, and in brackets how
    many the trackers say the swarm has (left off when they have not said).

    Shown whenever the torrent is live — downloading, still fetching metadata,
    or seeding — and shown even at zero. "0 seeds · 0 peers" is the single most
    useful thing a stalled torrent can tell you; hiding it left "Fetching
    metadata…" looking identical whether the swarm was answering or silent.
    """
    import swarm
    s, p, ts, tp = swarm.counts(t, time.time() if now is None else now)
    return (f"{s} seed{'' if s == 1 else 's'}{'' if ts is None else f' ({ts})'}"
            f" · {p} peer{'' if p == 1 else 's'}{'' if tp is None else f' ({tp})'}")


def _scraped(t, now):
    """" · 12 seeds · 40 peers · checked 3 min ago" for a waiting torrent: what
    its trackers last said (scrape.py), and how long ago. Nothing when they have
    not said, or said it more than a day ago - the queue ignores that too."""
    import swarm
    at = float(getattr(t, "swarm_at", 0.0) or 0.0)
    seeds = getattr(t, "swarm_seeds", None)
    if seeds is None or not at or now - at > swarm.FRESH_FOR:
        return ""
    peers = int(getattr(t, "swarm_peers", 0) or 0)
    ago = max(0.0, now - at)
    when = ("just now" if ago < 60 else f"{int(ago // 60)} min ago" if ago < 3600
            else f"{int(ago // 3600)} h ago")
    return (f" · {seeds} seed{'' if seeds == 1 else 's'}"
            f" · {peers} peer{'' if peers == 1 else 's'} · checked {when}")

_CAT_ICON = {
    "Video": ("video", "#FF80AB"), "Music": ("music", "#FF8A80"), "Compressed": ("archive", "#B388FF"),
    "Programs": ("program", "#82B1FF"), "Documents": ("document", "#80D8FF"),
    "Images": ("image", "#4DD0E1"), "Other": ("folder", "#B5B5B5"),
}
# progress-bar chunk colour by state (fast visual scanning)
# palette keys, read as a card paints: colours copied in at import missed a
# theme switch and a Windows contrast theme
_BAR_COLOR = {
    T.DOWNLOADING: "accent", T.PAUSED: "warning",
    T.ERROR: "error", T.QUEUED: "muted",
    T.SCHEDULED: "info", T.COMPLETED: "success",
}


def _icon_for(t):
    if _torrent.is_torrent_task(t.url, t.filename):
        return ("magnet", "#B388FF")
    return _CAT_ICON.get(utils.category_of(t), ("folder", "#B5B5B5"))


class ElideLabel(QLabel):
    """A single-line label that elides its text with '…' to the width it's given,
    so a long filename never forces the card wider than the list (which used to
    push the pause/more buttons off-screen). Keeps the full text as a tooltip."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full = text
        # names and error lines as text, never markup (B11: a torrent's name
        # is the page's to write, and markup loads the pictures it names)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._elide()

    def setText(self, text):
        if text != self._full:
            self._full = text
            self.setToolTip(plain_tip(text))
            self._elide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self):
        fm = self.fontMetrics()
        super().setText(fm.elidedText(self._full, Qt.ElideRight, max(0, self.width())))


class Sparkline(QWidget):
    """Tiny live speed graph drawn on a downloading card — a filled area + line
    of the last ~40 speed samples, scaled to its own peak. Makes a download feel
    alive at a glance (steady = filled, stalling = collapsing)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(66, 22)
        self._data = []
        self.setAttribute(Qt.WA_TransparentForMouseEvents)   # never eat card clicks/drag

    def set_data(self, data):
        self._data = [float(x) for x in data][-40:]
        self.update()

    def paintEvent(self, _e):
        if len(self._data) < 2:
            return
        w, h = self.width(), self.height()
        vals = moving_avg(self._data, 5)
        peak = max(vals) or 1.0
        n = len(vals)
        step = w / (n - 1)
        pts = [QPointF(i * step, h - 2 - (v / peak) * (h - 4)) for i, v in enumerate(vals)]

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        line = smooth_path(pts)
        area = QPainterPath(line)
        area.lineTo(pts[-1].x(), h); area.lineTo(0, h); area.closeSubpath()

        accent = QColor(COLORS["accent"])
        grad = QLinearGradient(0, 0, 0, h)
        c0 = QColor(accent); c0.setAlpha(90); c1 = QColor(accent); c1.setAlpha(0)
        grad.setColorAt(0, c0); grad.setColorAt(1, c1)
        p.fillPath(area, grad)
        p.setPen(QPen(accent, 1.6)); p.drawPath(line)
        p.end()


class DownloadCardWidget(QFrame):
    action = Signal(str, str)            # (action, task_id): pause/resume/open/folder/more/details
    selectRequested = Signal(str, str)   # (task_id, mode): single/toggle/range

    def __init__(self, task, sl_no=0, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.task_id = task.id
        self._selected = False
        self._press_pos = None
        self._drag_url = task.url or ""
        self._drag_file = ""
        self.setFocusPolicy(Qt.StrongFocus)      # so list-scoped shortcuts work
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        root = QHBoxLayout(self)
        root.setContentsMargins(16, 9, 12, 9)        # tighter vertical padding -> more rows on screen
        root.setSpacing(13)

        # checkbox
        self.chk = QCheckBox()
        self.chk.setStyleSheet(
            f"QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 4px; "
            f"border: 1px solid {COLORS['border']}; }}"
            f"QCheckBox::indicator:focus {{ border-color: {COLORS['text']}; }}")
        self._keyboard_only(self.chk)
        root.addWidget(self.chk, 0, Qt.AlignVCenter)

        # serial number
        self._sl_no = sl_no
        self._last_done = False
        self.sl_lbl = QLabel(f"#{sl_no}")
        self.sl_lbl.setFixedWidth(30)
        self.sl_lbl.setStyleSheet(f"color: {COLORS['muted']}; font-size: {fpx(11)}; font-weight: 700; background: transparent;")
        root.addWidget(self.sl_lbl, 0, Qt.AlignVCenter)

        ic_name, ic_color = _icon_for(task)
        self.icon = QLabel()
        self.icon.setFixedSize(36, 36)
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setPixmap(themed_icon(ic_name, "white").pixmap(22, 22))
        self.icon.setStyleSheet(f"background: {ic_color}; border-radius: 8px;")
        root.addWidget(self.icon, 0, Qt.AlignVCenter)

        mid = QVBoxLayout(); mid.setSpacing(4)
        namerow = QHBoxLayout(); namerow.setSpacing(8)
        self.name = ElideLabel(task.filename or "download")
        self.name.setStyleSheet(f"font-size: {fpx(14)}; font-weight: 700; color: {COLORS['text']}; background: transparent;")
        self.pct = QLabel("")
        self.pct.setStyleSheet(f"font-size: {fpx(13)}; font-weight: 700; color: {COLORS['muted']}; background: transparent;")
        # queue badge — only shown when the task isn't in the default "Main" queue,
        # so multi-queue membership is visible at a glance
        self.qbadge = QLabel("")
        self.qbadge.setStyleSheet(
            f"font-size: {fpx(10)}; font-weight: 700; color: {COLORS['accent_text']}; "
            f"background: {COLORS['surface2']}; border-radius: 6px; padding: 1px 7px;")
        self.qbadge.setVisible(False)
        self.spark = Sparkline()
        self.spark.setVisible(False)
        namerow.addWidget(self.name, 1)
        namerow.addWidget(self.qbadge, 0)
        namerow.addWidget(self.spark, 0, Qt.AlignVCenter)
        namerow.addWidget(self.pct, 0, Qt.AlignRight)
        mid.addLayout(namerow)

        self.bar = QProgressBar(); self.bar.setTextVisible(False); self.bar.setRange(0, 100)
        mid.addWidget(self.bar)

        self.sub = ElideLabel("")
        self.sub.setStyleSheet(f"font-size: {fpx(11)}; color: {COLORS['muted']}; background: transparent;")
        mid.addWidget(self.sub)
        root.addLayout(mid, 1)

        # ETA column — outside the text block and fixed-width, so it forms a
        # straight column down the list instead of drifting with each row's
        # filename. Kept in the layout even when empty, or the action buttons
        # would shuffle left on every row that is not downloading.
        self.eta_box = QWidget()
        self.eta_box.setFixedWidth(74)
        etacol = QVBoxLayout(self.eta_box)
        etacol.setContentsMargins(0, 0, 0, 0); etacol.setSpacing(0)
        self.eta_cap = QLabel("")
        self.eta_cap.setAlignment(Qt.AlignRight | Qt.AlignBottom)
        self.eta_cap.setStyleSheet(
            f"color: {COLORS['muted']}; font-size: {fpx(9)}; font-weight: 700; "
            f"background: transparent;")
        self.eta_val = QLabel("")
        self.eta_val.setAlignment(Qt.AlignRight | Qt.AlignTop)
        self.eta_val.setStyleSheet(
            f"color: {COLORS['text']}; font-size: {fpx(12)}; font-weight: 700; "
            f"background: transparent;")
        etacol.addWidget(self.eta_cap); etacol.addWidget(self.eta_val)
        root.addWidget(self.eta_box, 0, Qt.AlignVCenter)

        actions = QHBoxLayout(); actions.setSpacing(4)
        self.btn_primary = self._iconbtn("pause", "pause")
        self.btn_more = self._iconbtn("more", "more")
        self.btn_more.setToolTip("More actions")
        actions.addWidget(self.btn_primary); actions.addWidget(self.btn_more)
        root.addLayout(actions)

        self.update_task(task, 0.0)

    def set_serial(self, n):
        """Set this card's number. Cards are RECYCLED across refreshes, so the
        number is a property of the current row, not of the widget — reading a
        value captured at construction gave several rows the same number."""
        self._sl_no = int(n)
        self._render_serial(self._last_done)

    def _render_serial(self, done):
        # a finished download has no queue position left to describe, but the
        # label keeps its width so filenames stay in one column
        self._last_done = bool(done)
        self.sl_lbl.setText("" if done else f"#{self._sl_no}")

    @staticmethod
    def _queue_state(t):
        """"Queued", or why it is queued.

        A torrent that yielded its slot with a dead swarm is back in the queue
        on purpose. Saying only "Queued" would look like the app had quietly
        reordered the list behind the user's back, so say what happened and when
        it will be tried again.
        """
        import time as _time
        now = _time.time()
        left = float(getattr(t, "retry_after", 0) or 0) - now
        if left <= 0:
            return str(t.status) + _scraped(t, now)
        when = f"{int(left // 60) + 1}m" if left >= 60 else f"{int(left)}s"
        reason = getattr(t, "yield_reason", "")
        if reason == "engine":
            return f"Torrent engine restarted — continuing in {when}"
        if reason == "no seeders":
            return f"Paused — no seeders, retrying in {when}"
        return f"Stalled — no peers, retrying in {when}"

    def _set_eta(self, t, bps, done):
        """Fill the right-hand ETA column.

        Only a live download has a meaningful estimate: it needs a real speed
        and a known total. A torrent still fetching metadata has no total yet,
        and a paused one has no speed — both show nothing rather than a stale
        number left over from when it was running.
        """
        eta = ""
        if t.status == T.DOWNLOADING and bps > 0 and t.total_size:
            remaining = t.total_size - t.downloaded
            if remaining > 0:
                eta = fmt_eta(remaining / bps)
        self.eta_cap.setText("ETA" if eta else "")
        self.eta_val.setText(eta)
        self.eta_val.setToolTip(f"About {eta} remaining" if eta else "")

    def _iconbtn(self, icon_name, action):
        b = QPushButton(); b.setObjectName("iconbtn"); b.setFixedSize(36, 26)
        b.setIcon(themed_icon(icon_name, "text"))
        b.setCursor(Qt.PointingHandCursor)
        b.setStyleSheet(f"QPushButton {{ background: {COLORS['surface2']}; border: 1px solid {COLORS['border']}; border-radius: 13px; }}"
                        f"QPushButton:focus {{ border-color: {COLORS['text']}; }}")
        self._keyboard_only(b)
        is_primary = action == "pause"
        b.clicked.connect(
            lambda: self.action.emit(self._primary_action if is_primary else action, self.task_id))
        return b

    def _say(self, t):
        """What a screen reader says for this card and its buttons: the icons
        and the bare checkbox had no words at all (2026-12-06). Each carries
        the file's name, or twenty cards read "check box, Resume" alike."""
        name = t.filename or "download"
        said = ((self, name), (self.chk, f"Select {name}"),
                (self.btn_primary, f"{self.btn_primary.toolTip()} {name}"),
                (self.btn_more, f"More actions for {name}"))
        for w, words in said:
            if w.accessibleName() != words:
                w.setAccessibleName(words)
        if self.accessibleDescription() != str(t.status):
            self.setAccessibleDescription(str(t.status))

    def _keyboard_only(self, w):
        """A click on a card's checkbox or button gives the CARD focus (no ring,
        and Delete/Space still act on the list); Tab still reaches it."""
        w.setFocusPolicy(Qt.TabFocus)
        w.pressed.connect(self._take_focus)

    def _take_focus(self):
        self.setFocus(Qt.MouseFocusReason)

    def focusInEvent(self, e):
        # the ring is for focus the keyboard moved here (Tab, or the list's
        # arrows), not a click - a clicked card shows as selected already
        self._kb = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        self._restyle()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self._kb = False
        self._restyle()
        super().focusOutEvent(e)

    def _restyle(self):
        sel = (f"#card {{ border: 1px solid {COLORS['accent']}; background: {COLORS['card_hover']}; }}"
               if self._selected else "")
        ring = f"#card {{ border: 1px solid {COLORS['text']}; }}" if getattr(self, "_kb", False) else ""
        self.setStyleSheet(sel + ring)

    # ---- selection / mouse ----
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self._press_pos = e.position().toPoint()
            mods = e.modifiers()
            mode = ("toggle" if mods & Qt.ControlModifier
                    else "range" if mods & Qt.ShiftModifier else "single")
            self.selectRequested.emit(self.task_id, mode)
            e.accept()            # consume so a card click isn't seen as a blank-space click
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        # past a small threshold with the button held -> drag the download OUT:
        # a finished file drops into Explorer/apps; any card drops its URL as text.
        if not (e.buttons() & Qt.LeftButton) or self._press_pos is None:
            return super().mouseMoveEvent(e)
        if (e.position().toPoint() - self._press_pos).manhattanLength() < 12:
            return
        mime = QMimeData()
        if self._drag_url:
            mime.setText(self._drag_url)
        urls = []
        if self._drag_file:
            urls.append(QUrl.fromLocalFile(self._drag_file))
        if urls:
            mime.setUrls(urls)
        if not mime.hasText() and not mime.hasUrls():
            return
        drag = QDrag(self); drag.setMimeData(mime)
        drag.setPixmap(self.grab().scaledToWidth(220, Qt.SmoothTransformation))
        self._press_pos = None
        drag.exec(Qt.CopyAction)

    def mouseDoubleClickEvent(self, _e):
        self.action.emit("details", self.task_id)

    def contextMenuEvent(self, _e):
        self.action.emit("more", self.task_id)

    def fade_in(self):
        """Soft entrance when the card is first added to the list."""
        if not animations_on():            # Windows' Animation effects is off
            return
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        from PySide6.QtCore import QPropertyAnimation, QEasingCurve
        eff = QGraphicsOpacityEffect(self); self.setGraphicsEffect(eff)
        a = QPropertyAnimation(eff, b"opacity", self)
        a.setDuration(220); a.setStartValue(0.0); a.setEndValue(1.0)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.finished.connect(lambda: self.setGraphicsEffect(None))   # drop effect after (no lingering repaint cost)
        a.start()
        self._fade_anim = a                                        # keep a ref alive

    def set_selected(self, on):
        if on == self._selected:
            return
        self._selected = on
        self._restyle()

    def update_task(self, t, bps, history=None):
        self.name.setText(t.filename or "download")
        self._drag_url = t.url or ""
        done0 = t.status == T.COMPLETED
        sp = getattr(t, "save_path", "") or ""
        self._drag_file = sp if (done0 and sp and os.path.exists(sp)) else ""
        qn = getattr(t, "queue_name", "Main") or "Main"
        self.qbadge.setText(qn)
        self.qbadge.setVisible(qn != "Main")
        ic_name, ic_color = _icon_for(t)
        self.icon.setPixmap(themed_icon(ic_name, "white").pixmap(24, 24))
        self.icon.setStyleSheet(f"background: {ic_color}; border-radius: 8px;")
        is_tor = _torrent.is_torrent_task(t.url, t.filename)
        done = t.status == T.COMPLETED

        moving = getattr(t, "moving", False)
        if moving:                          # "Move to…": how far the copy is
            total = getattr(t, "move_total", 0) or 0
            pct = int(100 * (getattr(t, "move_done", 0) or 0) / total) if total else 0
        else:
            pct = 100 if done else max(0, min(100, t.percent))
        self.bar.setValue(pct)
        self.bar.setVisible(moving or not done)
        self.pct.setText(f"{pct}%" if moving or not done else "")
        col = COLORS[_BAR_COLOR.get(t.status, "accent")]
        self.bar.setStyleSheet(
            f"QProgressBar{{background:{COLORS['surface2']};border:none;border-radius:4px;max-height:6px;}}"
            f"QProgressBar::chunk{{background:{col};border-radius:4px;}}")

        # A finished download has no queue position left to describe, so the
        # serial number is noise there. The label keeps its width so the
        # filenames below it stay in one column.
        self._render_serial(done)

        if moving:
            self.sub.setText("Moving…  •  %s / %s" % (
                human_size(getattr(t, "move_done", 0) or 0),
                human_size(getattr(t, "move_total", 0) or 0)))
        elif getattr(t, "verifying", False):
            # A recheck reads the whole payload off disk and can take minutes.
            # Show it counting up — a bare "verifying" is indistinguishable
            # from a hang, which is exactly how it was reported.
            pct = int(getattr(t, "verified_pct", 0) or 0)
            seen = int(getattr(t, "verified_bytes", 0) or 0)
            # the whole torrent: a check reads unticked files too
            total = getattr(t, "verified_of", 0) or t.total_size or 0
            # a torrent's pieces, or a file's SHA-256 (downloader._verify_hash)
            what = "Rechecking" if is_tor else "Checking the file"
            if seen and total:
                self.sub.setText("%s  •  %s / %s  •  %d%%"
                                 % (what, human_size(seen), human_size(total), pct))
            else:
                self.sub.setText(what + "…")
        elif t.status == T.DOWNLOADING and getattr(t, "finishing", False):
            # everything is fetched; ffmpeg is rewriting it (hls.remux)
            self.sub.setText("Saving as MP4…")
        elif done and getattr(t, "seeding", False):
            up = human_speed(getattr(t, "tor_upload", 0) or 0)
            bits = ["Seeding"]
            if up:
                bits.append(f"↑ {up}")
            bits.append(_swarm(t))
            self.sub.setText("  •  ".join(bits))
        elif done:
            # since it finished - it counted from when it was added, so one
            # that waited three days read "3 days ago" the moment it was done
            age = humanize_age(getattr(t, "completed_at", 0) or getattr(t, "added", 0))
            self.sub.setText(f"Completed  •  {human_size(t.total_size or t.downloaded)}"
                             + (f"  •  {age}" if age else ""))
        elif is_tor and not t.total_size and getattr(t, "meta_failed", False):
            # Tried and could not reach the swarm. Saying so beats a row that
            # looks busy forever; it retries on its own later.
            self.sub.setText("Couldn't fetch details  •  " + _swarm(t))
        elif is_tor and not t.total_size and getattr(t, "meta_fetching", False):
            self.sub.setText("Fetching details…  •  " + _swarm(t))
        elif is_tor and t.status == T.DOWNLOADING and not t.total_size:
            # Peers matter most here: fetching metadata IS a swarm operation, and
            # "Fetching metadata…" on its own gives no way to tell a torrent that
            # is talking to peers from one that has found nobody.
            self.sub.setText("Fetching metadata…  •  " + _swarm(t))
        elif (not is_tor and t.status in (T.QUEUED, T.PAUSED, T.SCHEDULED)
              and getattr(t, "meta_fetching", False)):
            # a waiting video whose page is being read for its name
            # (yt_dl.NameScout), said the way a waiting magnet says it
            self.sub.setText("Fetching details…  •  " + self._queue_state(t))
        elif (not is_tor and t.status in (T.QUEUED, T.PAUSED, T.SCHEDULED)
              and getattr(t, "meta_failed", False)
              and not getattr(t, "yt_named", False)):
            # the page would not read: it is tried again later, and the
            # reason is in the Logs tab
            self.sub.setText("Couldn't fetch details  •  " + self._queue_state(t))
        elif t.status == T.ERROR:
            # ElideLabel already trims to the width and keeps the FULL text as
            # its tooltip, so slicing here only threw the rest away — the
            # tooltip was truncated too, and messages ended mid-sentence.
            # In words on the card (plain_errors); the engine's own text
            # under the tooltip, as in the Logs tab.
            raw = t.error or ""
            said = plain_errors.plain(raw)
            self.sub.setText(said or "Failed")
            if raw and raw != said:
                self.sub.setToolTip(said + "\n\n" + raw)
        else:
            parts = [f"{human_size(t.downloaded)} / {human_size(t.total_size)}"]
            if t.status == T.DOWNLOADING and getattr(t, "net_wait", 0):
                parts.append("Waiting for the internet…")
            elif t.status == T.DOWNLOADING:
                spd = human_speed(bps)
                if spd:
                    parts.append(spd)
                if is_tor:
                    parts.append(_swarm(t))
                # ETA moved out to its own right-hand column; repeating it here
                # would just be the same value twice on one row
            else:
                parts.append(self._queue_state(t))
            self.sub.setText("  -  ".join(parts))

        self._set_eta(t, bps, done)

        # live speed sparkline — only while actively downloading
        if t.status == T.DOWNLOADING and history and len(history) >= 2:
            self.spark.set_data(history); self.spark.setVisible(True)
        else:
            self.spark.setVisible(False)

        if t.status == T.DOWNLOADING:
            self._primary_action = "pause"
            self.btn_primary.setIcon(themed_icon("pause", "text")); self.btn_primary.setToolTip("Pause"); self.btn_primary.show()
        elif (t.status == T.QUEUED
              and float(getattr(t, "retry_after", 0) or 0) <= time.time()):
            # waiting its turn: Resume did nothing for it - it is not stopped
            # (2026-11-03). One waiting out a retry keeps Resume, which ends it.
            self._primary_action = "start"
            self.btn_primary.setIcon(themed_icon("play", "text")); self.btn_primary.setToolTip("Start now"); self.btn_primary.show()
        elif t.status in (T.PAUSED, T.ERROR, T.QUEUED, T.SCHEDULED):
            self._primary_action = "resume"
            self.btn_primary.setIcon(themed_icon("play", "text")); self.btn_primary.setToolTip("Resume"); self.btn_primary.show()
        elif done:
            self._primary_action = "open"
            self.btn_primary.setIcon(themed_icon("open", "text")); self.btn_primary.setToolTip("Open file"); self.btn_primary.show()
        else:
            self.btn_primary.hide()
        self._say(t)
