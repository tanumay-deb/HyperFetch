"""New Download dialog (v2) — tabbed URL / Torrent / Magnet with Save-to,
Category, Queue and a collapsible Advanced section. Returns a plain dict via
values(); the app builds the DownloadTask from it.

Kept deliberately short. Every row here is a row between the user and the thing
they actually asked for, so anything that does not change the outcome is gone:
the in-window title (the title bar already says it), Priority (the queue runs
by concurrency, not by rank), and the Filename/Category fields on the torrent
tabs, where a torrent names itself and nothing is categorised.
"""
import os
import threading
import weakref

from PySide6.QtWidgets import (
    QDialog, QTabWidget, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QLineEdit, QPushButton, QComboBox, QSpinBox, QCheckBox, QFileDialog, QFrame,
    QApplication, QPlainTextEdit
)
from PySide6.QtCore import Qt, QTimer, Signal
from shiboken6 import isValid

import utils
from gui2.palette import COLORS
from gui.icons import themed_icon

URL_TAB, TORRENT_TAB, MAGNET_TAB = 0, 1, 2
MAX_LINKS = 10       # links the box takes at once (asked 2027-01-01: "10 links max")
SHOWN_LINES = 5      # lines the box grows to before it scrolls


class _LinkBox(QPlainTextEdit):
    """The link box: one link a line, as tall as its lines (up to
    SHOWN_LINES), with a line edit's text()/setText() so one link reads as
    it always did. Enter starts a new line; Tab moves on."""

    def __init__(self, text=""):
        super().__init__()
        self.setObjectName("linkBox")
        self.setAccessibleName("Links, up to %d, one a line" % MAX_LINKS)
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(2)   # one line as tall as the boxes below it
        self.textChanged.connect(self._fit)
        self.setPlainText(text)
        self._fit()

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)

    def showEvent(self, e):
        super().showEvent(e)
        self._fit()                       # the dialog's style is its own by now

    def _fit(self):
        self.ensurePolished()             # the style's padding is in the margins only then
        lines = min(max(self.blockCount(), 1), SHOWN_LINES)
        # a scroll bar only past SHOWN_LINES: a part-pixel short, one link showed one
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if self.blockCount() > SHOWN_LINES
                                        else Qt.ScrollBarAlwaysOff)
        m = self.contentsMargins()
        pad = 2 * self.document().documentMargin() + m.top() + m.bottom()
        self.setFixedHeight(int(lines * self.fontMetrics().lineSpacing() + pad))

# yt-dlp quality presets -> format string. Single-file (progressive) selectors so
# no ffmpeg merge is needed; "Best (auto)" defers to yt-dlp's default.
_YT_QUALITY = [
    ("Best (auto)", ""),
    ("2160p (4K)", "b[height<=2160]"),
    ("1440p", "b[height<=1440]"),
    ("1080p", "b[height<=1080]"),
    ("720p", "b[height<=720]"),
    ("480p", "b[height<=480]"),
    ("Audio only", "ba[ext=m4a]/bestaudio/best"),
]


class NewDownloadDialog(QDialog):
    _probed = Signal(int, str)

    def __init__(self, parent, save_dir, queues, segments,
                 url="", suggested="", headers=None, categorize=True):
        super().__init__(parent)
        self.setWindowTitle("New Download")
        self.setMinimumWidth(430)
        self.setStyleSheet(parent.styleSheet() if parent else "")
        self._headers = dict(headers or {})
        self._categorize = categorize
        # A magnet or .torrent has no useful suggested filename — callers derive
        # one from the URL and get literally "magnet:". Left in the box it was
        # not just ugly: switching to the URL tab afterwards would have submitted
        # "magnet:" as the download's name.
        low = (url or "").lower()
        if low.startswith("magnet:") or low.endswith(".torrent"):
            suggested = ""
        self._suggested = suggested or ""
        self._name_touched = False
        self._filling_name = False
        self._probed_fill = False
        self._closed = False
        self._probe_gen = 0
        self._probe_timer = QTimer(self)
        self._probe_timer.setSingleShot(True)
        self._probe_timer.timeout.connect(self._start_name_probe)
        self._probed.connect(self._on_probed)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)
        # No in-window title: the title bar already reads "New Download", and a
        # second copy of it was the tallest thing on the dialog.

        # ---- tabs: URL / Torrent / Magnet ----
        self.tabs = QTabWidget()
        pad = (0, 10, 0, 2)
        # URL
        url_tab = QWidget(); ut = QVBoxLayout(url_tab); ut.setContentsMargins(*pad); ut.setSpacing(5)
        urow = QHBoxLayout(); urow.setSpacing(6)
        self.url_edit = _LinkBox(url); self.url_edit.setPlaceholderText("https://example.com/file.zip")
        paste = QPushButton(); paste.setIcon(themed_icon("clipboard", "text")); paste.setObjectName("iconbtn"); paste.setFixedSize(34, 34)
        paste.setToolTip("Paste"); paste.clicked.connect(self._paste)
        urow.addWidget(self.url_edit, 1); urow.addWidget(paste, 0, Qt.AlignTop)
        ut.addLayout(urow)
        self.links_note = QLabel("")        # "3 links", or why they are refused
        self.links_note.setHidden(True)
        ut.addWidget(self.links_note)
        self.tabs.addTab(url_tab, themed_icon("link", "muted"), "URL")
        # Torrent
        tor_tab = QWidget(); tt = QVBoxLayout(tor_tab); tt.setContentsMargins(*pad); tt.setSpacing(5)
        trow = QHBoxLayout(); trow.setSpacing(6)
        self.tor_edit = QLineEdit(); self.tor_edit.setPlaceholderText("Select a .torrent file…"); self.tor_edit.setReadOnly(True)
        browse_tor = QPushButton("Browse…"); browse_tor.clicked.connect(self._browse_torrent)
        trow.addWidget(self.tor_edit, 1); trow.addWidget(browse_tor)
        tt.addLayout(trow)
        self.tabs.addTab(tor_tab, themed_icon("plus-circle", "muted"), "Torrent")
        # Magnet
        mag_tab = QWidget(); mt = QVBoxLayout(mag_tab); mt.setContentsMargins(*pad); mt.setSpacing(5)
        self.mag_edit = QLineEdit(); self.mag_edit.setPlaceholderText("magnet:?xt=urn:btih:…")
        self.mag_edit.setClearButtonEnabled(True)
        mt.addWidget(self.mag_edit)
        self.tabs.addTab(mag_tab, themed_icon("magnet", "muted"), "Magnet")
        lay.addWidget(self.tabs)

        # ---- Save to ----
        lay.addWidget(self._label("Save to"))
        srow = QHBoxLayout(); srow.setSpacing(6)
        self.dir_edit = QLineEdit(save_dir)
        browse_dir = QPushButton("Browse…"); browse_dir.clicked.connect(self._browse_dir)
        srow.addWidget(self.dir_edit, 1); srow.addWidget(browse_dir)
        lay.addLayout(srow)

        # ---- Filename (URL downloads only) ----
        self.name_lbl = self._label("Filename (optional)")
        self.name_edit = QLineEdit(suggested); self.name_edit.setPlaceholderText("auto-detected")
        self.name_edit.textChanged.connect(self._on_name_changed)
        lay.addWidget(self.name_lbl)
        lay.addWidget(self.name_edit)

        # ---- Category | Queue ----
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(3)
        self.cat_lbl = self._label("Category")
        grid.addWidget(self.cat_lbl, 0, 0)
        grid.addWidget(self._label("Queue"), 0, 1)
        self.cat = QComboBox(); self.cat.addItems(["Auto"] + list(utils.CATEGORIES) + ["Other"])
        self.q = QComboBox(); self.q.addItems(queues or ["Main"])
        grid.addWidget(self.cat, 1, 0); grid.addWidget(self.q, 1, 1)
        lay.addLayout(grid)

        # Destination hint — only when it differs from the folder shown directly
        # above it. Repeating "Saved to: <the path you just read>" is a line of
        # noise on every non-categorised download.
        self.dest_hint = QLabel("")
        self.dest_hint.setStyleSheet(f"color:{COLORS['muted']};background:transparent;font-size:11px;")
        self.dest_hint.setWordWrap(True)
        lay.addWidget(self.dest_hint)
        for sig in (self.name_edit.textChanged, self.url_edit.textChanged,
                    self.cat.currentTextChanged, self.dir_edit.textChanged,
                    self.tor_edit.textChanged):
            sig.connect(self._update_dest_hint)
        self.tabs.currentChanged.connect(self._sync_tab_fields)

        # ---- advanced (collapsible) ----
        self.adv_btn = QPushButton("  Advanced Options"); self.adv_btn.setObjectName("ghost")
        self.adv_btn.setIcon(themed_icon("chevron-right", "muted"))
        self.adv_btn.setStyleSheet(f"text-align: left; color: {COLORS['muted']}; font-weight: 700;")
        self.adv_btn.setCursor(Qt.PointingHandCursor); self.adv_btn.clicked.connect(self._toggle_adv)
        lay.addWidget(self.adv_btn)
        self.adv = QFrame(); self.adv.setObjectName("panel"); self.adv.setVisible(False)
        av = QGridLayout(self.adv); av.setContentsMargins(14, 12, 14, 12); av.setHorizontalSpacing(12)
        av.addWidget(self._label("Connections"), 0, 0)
        self.conns = QSpinBox(); self.conns.setRange(1, 32); self.conns.setValue(int(segments))
        av.addWidget(self.conns, 1, 0)
        av.addWidget(self._label("Referer"), 0, 1)
        self.referer = QLineEdit(self._headers.get("Referer", "")); av.addWidget(self.referer, 1, 1)
        av.addWidget(self._label("User-Agent"), 2, 0, 1, 2)
        self.ua = QLineEdit(self._headers.get("User-Agent", "")); av.addWidget(self.ua, 3, 0, 1, 2)
        from yt_dl import is_ytdlp_url
        self.use_ytdlp = QCheckBox("Use yt-dlp (YouTube & video sites)")
        self.use_ytdlp.setChecked(is_ytdlp_url(url))
        av.addWidget(self.use_ytdlp, 4, 0, 1, 2)
        # quality picker — only meaningful for yt-dlp downloads
        av.addWidget(self._label("Quality (yt-dlp)"), 5, 0)
        self.quality = QComboBox(); self.quality.addItems([q[0] for q in _YT_QUALITY])
        self.quality.setToolTip(
            "Video/audio quality for media-page (yt-dlp) downloads.\n"
            "Merged with the bundled ffmpeg (falls back to ≤720p if ffmpeg is missing).")
        self.quality.setEnabled(self.use_ytdlp.isChecked())
        self.use_ytdlp.toggled.connect(self.quality.setEnabled)
        av.addWidget(self.quality, 5, 1)
        # auto-tick when a known media URL is typed/pasted (never auto-untick)
        self.url_edit.textChanged.connect(
            lambda: self.use_ytdlp.setChecked(True) if is_ytdlp_url(self.url_edit.text()) else None)
        lay.addWidget(self.adv)

        # ---- footer ----
        self.start_now = QCheckBox("Start download immediately"); self.start_now.setChecked(True)
        lay.addWidget(self.start_now)
        self.skip_next = QCheckBox("Don't show this again")
        self.skip_next.setToolTip(
            "Downloads are added straight away with these defaults.\n"
            "Turn back on in Settings → Downloads.")
        lay.addWidget(self.skip_next)

        foot = QHBoxLayout(); foot.addStretch()
        cancel = QPushButton("Cancel"); cancel.clicked.connect(self.reject)
        dl = self.dl = QPushButton("  Download"); dl.setIcon(themed_icon("download", "white")); dl.setObjectName("primary"); dl.clicked.connect(self._accept)
        foot.addWidget(cancel); foot.addWidget(dl)
        lay.addLayout(foot)

        # focus the tab matching the incoming url + prefill that tab's field -
        # one link only: several stay in the link box
        one = len(utils.links_in(url)) <= 1
        if one and url.lower().startswith("magnet:"):
            self.url_edit.clear()
            self.mag_edit.setText(url)
            self.tabs.setCurrentIndex(MAGNET_TAB)
        elif one and url.lower().endswith(".torrent"):
            self.url_edit.clear()
            self.tor_edit.setText(url)
            self.tabs.setCurrentIndex(TORRENT_TAB)
        self._sync_tab_fields()
        self.url_edit.textChanged.connect(self._on_url_changed)
        self.url_edit.textChanged.connect(self._sync_links)
        self.tabs.currentChanged.connect(self._sync_links)
        self._sync_links()
        if self.tabs.currentIndex() == URL_TAB and url and not self._suggested:
            self._start_name_probe()

    # ---- server filename probe (B7) ----
    def _on_name_changed(self, *_):
        if not self._filling_name:
            self._name_touched = True

    def _on_url_changed(self, *_):
        self._probe_gen += 1
        self._probe_timer.stop()
        if self._name_touched or self._closed:
            return
        if self._probed_fill:
            self._suggested = ""
            self._probed_fill = False
            self._filling_name = True
            try:
                self.name_edit.clear()
            finally:
                self._filling_name = False
        if not self._suggested:
            self._probe_timer.start(250)

    def _start_name_probe(self):
        if self._closed or self._name_touched or self._suggested:
            return
        if self.tabs.currentIndex() != URL_TAB:
            return
        if len(self.links()) > 1:
            return                             # each is named from its link
        url = self.url_edit.text().strip()
        low = url.lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            return
        import torrent
        import yt_dl
        if torrent.is_torrent_task(url, "") or yt_dl.is_ytdlp_url(url):
            return
        if utils.proxy_unusable():
            return
        self._probe_gen += 1
        gen = self._probe_gen
        headers = dict(self._headers)
        if self.referer.text().strip():
            headers["Referer"] = self.referer.text().strip()
        if self.ua.text().strip():
            headers["User-Agent"] = self.ua.text().strip()
        ref = weakref.ref(self)

        def probe():
            import downloader
            sess = downloader.Session()
            try:
                r = sess.head(
                    url, headers={**downloader.HEADERS, **headers},
                    allow_redirects=True, timeout=5,
                    verify=utils.VERIFY_TLS, proxies=utils.PROXIES,
                )
                if not (200 <= r.status_code < 400):
                    return
                name = downloader.server_filename(url, r)
            except Exception:
                return
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
            if not name:
                return
            dlg = ref()
            if dlg is not None and isValid(dlg) and not dlg._closed:
                try:
                    dlg._probed.emit(gen, name)
                except RuntimeError:
                    pass

        threading.Thread(target=probe, name="name-probe", daemon=True).start()

    def _on_probed(self, gen, name):
        if (self._closed or gen != self._probe_gen or self._name_touched
                or self.tabs.currentIndex() != URL_TAB or not name):
            return
        self._suggested = name
        self._probed_fill = True
        self._filling_name = True
        try:
            self.name_edit.setText(name)
        finally:
            self._filling_name = False

    def done(self, r):
        self._closed = True
        self._probe_timer.stop()
        super().done(r)

    # ---- several links ----
    def links(self):
        return utils.links_in(self.url_edit.text())

    def _sync_links(self, *_):
        """Two or more links share this window's answers: each is named from
        its link and goes to yt-dlp only if it is a video site's, so those two
        boxes are greyed. More than MAX_LINKS is refused in words, never cut."""
        n = len(self.links())
        several = n > 1
        over = n > MAX_LINKS
        self.links_note.setText("" if not several else
                                "Only %d links at a time - %d pasted" % (MAX_LINKS, n) if over
                                else "%d links" % n)
        self.links_note.setStyleSheet(
            f"color:{COLORS['error' if over else 'muted']};background:transparent;font-size:11px;")
        self.links_note.setHidden(not several)
        self.name_edit.setEnabled(not several)
        self.name_edit.setPlaceholderText("Named from each link" if several else "auto-detected")
        self.use_ytdlp.setEnabled(not several)
        self.quality.setEnabled(several or self.use_ytdlp.isChecked())
        self.dl.setEnabled(self.tabs.currentIndex() != URL_TAB or not over)
        self._update_dest_hint()
        moved = self.url_edit.height() != getattr(self, "_box_h", None)
        self._box_h = self.url_edit.height()
        if moved and self.isVisible():
            # back to fewer lines the window kept its height and the box sat in
            # a gap: fit the height now, keeping the width the user gave it.
            # Each level between keeps its old size until its layout is redone,
            # which Qt does one posted event per level; do them all now.
            w = self.url_edit.parentWidget()
            while w is not None and w is not self:
                if w.layout() is not None:
                    w.layout().activate()
                w.updateGeometry()
                w = w.parentWidget()
            self.layout().activate()
            self.resize(self.width(), self.sizeHint().height())

    # ---- helpers ----
    def _label(self, text):
        l = QLabel(text); l.setObjectName("fieldLabel"); return l

    def _sync_tab_fields(self, *_):
        """Hide the fields that do nothing on the current tab.

        A torrent takes its name and layout from its own metadata, so Filename
        and Category decide nothing there — leaving them visible invites the
        user to fill in a value that is then ignored.
        """
        url_tab = self.tabs.currentIndex() == URL_TAB
        for w in (self.name_lbl, self.name_edit, self.cat_lbl, self.cat):
            w.setVisible(url_tab)
        self._update_dest_hint()
        self.adjustSize()

    def _update_dest_hint(self):
        """Name the real destination only when it is NOT the folder already
        shown above — i.e. when a category adds a subfolder. Otherwise it just
        repeats the line above it. Mirrors utils.place_download, without
        creating anything."""
        import torrent
        base = self.dir_edit.text().strip()
        cat = self.cat.currentText()
        tab = self.tabs.currentIndex()
        sub, note = "", ""
        if tab == URL_TAB and len(self.links()) > 1:
            if cat != "Auto":
                sub = cat
            elif self._categorize:
                note = "Each is saved in the folder for its type."
        elif tab == URL_TAB:
            name = self.name_edit.text().strip()
            if not name:                               # derive the auto name
                try:
                    name = utils.filename_from_url(self.url_edit.text().strip())
                except Exception:
                    name = ""
            if cat != "Auto":
                sub = cat                              # explicit pick
            elif self._categorize and name:
                sub = utils.category_for(name)         # a type nobody knows: Other
        elif self._categorize:
            # a torrent is filed by what its metadata says it holds
            local = torrent.local_torrent_path(self.tor_edit.text().strip())
            if tab == TORRENT_TAB and os.path.isfile(local) and torrent.torrent_top_name(local):
                sub = torrent.torrent_category(local)
            elif tab == MAGNET_TAB or local:
                note = "Filed under its category once its contents are known."
        if sub:
            note = f"Saved to:  {os.path.join(base, sub)}"
        self.dest_hint.setText(note)
        self.dest_hint.setVisible(bool(note))

    def _paste(self):
        clip = QApplication.clipboard().text()
        self.url_edit.setText(utils.links_text(clip) or clip.strip())

    def _browse_torrent(self):
        f, _ = QFileDialog.getOpenFileName(self, "Select .torrent", self.dir_edit.text(), "Torrent (*.torrent)")
        if f:
            self.tor_edit.setText(f)

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Save to", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def _toggle_adv(self):
        on = not self.adv.isVisible()
        self.adv.setVisible(on)
        self.adv_btn.setIcon(themed_icon("chevron-down" if on else "chevron-right", "muted"))
        self.adjustSize()

    def _source_url(self):
        i = self.tabs.currentIndex()
        if i == 0:
            return self.url_edit.text().strip()
        if i == 1:
            return self.tor_edit.text().strip()
        return self.mag_edit.text().strip()

    def _accept(self):
        if not self._source_url():
            self.tabs.currentWidget().setFocus()
            return
        self.accept()

    def values(self):
        h = dict(self._headers)
        if self.referer.text().strip():
            h["Referer"] = self.referer.text().strip()
        if self.ua.text().strip():
            h["User-Agent"] = self.ua.text().strip()
        torrent_tab = self.tabs.currentIndex() != URL_TAB
        links = [] if torrent_tab else self.links()
        return {
            "url": self._source_url(),
            # two or more: each is added with these answers (the window)
            "links": links if len(links) > 1 else [],
            "save_dir": self.dir_edit.text().strip(),
            # a torrent names itself from its metadata, so whatever is sitting in
            # the box (often a useless "magnet:") must not be forced onto it
            "filename": "" if torrent_tab else self.name_edit.text().strip(),
            "suggested": "" if torrent_tab else self._suggested,
            "category": "Auto" if torrent_tab else self.cat.currentText(),
            "queue": self.q.currentText(),
            # Priority is gone from the UI: the queue runs by concurrency, and a
            # rank the scheduler barely acts on was one more decision to make.
            "priority": 0,
            "skip_dialog": self.skip_next.isChecked(),
            "connections": self.conns.value(),
            "start_now": self.start_now.isChecked(),
            "use_ytdlp": self.use_ytdlp.isChecked(),
            "yt_format": dict(_YT_QUALITY).get(self.quality.currentText(), ""),
            "headers": h,
        }
