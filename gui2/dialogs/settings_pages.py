"""Settings page builders + their helpers, split out of settings.py.

`PageBuilderMixin` is mixed into `SettingsDialogV2`; every method runs on the
live dialog instance, so the `self.<widget>` references that `values()` reads
keep working unchanged. This file holds the UI construction; settings.py keeps
the dialog behaviour (nav, search, values).
"""
from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QPushButton, QLineEdit,
    QComboBox, QSlider, QSpinBox, QDoubleSpinBox, QWidget, QFrame, QFileDialog, QTimeEdit,
    QScrollArea, QApplication, QSizePolicy, QMenu, QCheckBox, QAbstractButton,
    QAbstractSpinBox, QAbstractSlider
)
from PySide6.QtCore import Qt, QTime, QTimer

import os

import crash_reporter
import feedback
import utils

from gui.theme import APP_VERSION

try:
    from gui.dialogs import AnimatedToggle
except Exception:                       # fallback if unavailable
    from PySide6.QtWidgets import QCheckBox as AnimatedToggle
from gui2.palette import COLORS, fpx, ACCENTS, set_accent
from gui.icons import themed_icon

_CONTROLS = (QAbstractButton, QComboBox, QAbstractSpinBox, QAbstractSlider, QLineEdit)


def name_controls(widgets, name):
    """Give every control in `widgets` (and inside them) that has no words of
    its own the name a screen reader says. The row's label beside a control is
    only text to Narrator: every switch and box in Settings read as "check box"
    or "combo box" and nothing else (2026-12-06)."""
    for w in widgets:
        for c in [w] + w.findChildren(QWidget):
            if not isinstance(c, _CONTROLS) or c.accessibleName():
                continue
            if isinstance(c, QAbstractButton) and c.text().strip():
                continue                     # "Browse…" already says itself
            c.setAccessibleName(name)


def name_layout(layout, name):
    """name_controls for a loose line of controls: each takes the row's name
    and the words just before it ("Scheduler: From")."""
    said = ""
    for i in range(layout.count()):
        w = layout.itemAt(i).widget()
        if isinstance(w, QLabel):
            said = w.text().strip()
        elif w is not None:
            name_controls([w], f"{name}: {said}" if said else name)


# The options Settings shows before "Show all settings", by row label: the
# rest is tucked away in place (2026-11-16, specs/2026-11-16-settings-show-
# all-design.md). A new row is tucked away unless it is named here.
EVERYDAY = frozenset({
    "Default Download Folder", "Check for updates automatically", "Close button behavior",
    "Concurrent Downloads", "Download Speed Limit", "When download is complete",
    "Ask before adding a download", "Seed after completing", "Upload speed limit",
    "Browser Extension", "Paired Firefox browsers", "Font Size",
})

_SLIDER_QSS = (
    "QSlider::groove:horizontal{height:5px;background:%(b)s;border-radius:3px;}"
    "QSlider::sub-page:horizontal{background:%(a)s;border-radius:3px;}"
    "QSlider::handle:horizontal{background:white;width:16px;margin:-6px 0;border-radius:8px;}"
)


class PageBuilderMixin:
    def _page(self, title, subtitle):
        # title/subtitle intentionally omitted — the section name already shows
        # in the sidebar, so the page goes straight to its cards.
        sa = QScrollArea(); sa.setWidgetResizable(True)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        w = QWidget(); v = QVBoxLayout(w); v.setContentsMargins(22, 18, 24, 18); v.setSpacing(9)
        sa.setWidget(w); sa._v = v
        return sa, v

    def _card(self):
        f = QFrame(); f.setObjectName("panel")
        g = QVBoxLayout(f); g.setContentsMargins(14, 11, 14, 11); g.setSpacing(11)
        return f, g

    def _row(self, layout, label, desc, widget):
        # wrap each setting in a widget so search can hide individual rows, and
        # tag it with its searchable text (label + description).
        rw = QWidget(); rw.setObjectName("settingRow")
        rw.setProperty("searchText", f"{label} {desc or ''}".lower())
        rw.setProperty("label", label)                 # EVERYDAY is by label
        r = QHBoxLayout(rw); r.setContentsMargins(0, 0, 0, 0); r.setSpacing(12)
        col = QVBoxLayout(); col.setSpacing(1)
        l = QLabel(label); l.setWordWrap(True)
        l.setStyleSheet(f"font-weight:700;background:transparent;color:{COLORS['text']};")
        col.addWidget(l)
        if desc:
            d = QLabel(desc); d.setWordWrap(True)
            d.setStyleSheet(f"color:{COLORS['muted']};font-size:{fpx(11)};background:transparent;")
            col.addWidget(d)
        # The text column takes the slack and WRAPS. Without word wrap a long
        # description made the row wider than the page, shoving its control off
        # the right edge — with no horizontal scrollbar, the toggle simply
        # vanished. The control keeps its natural size and stays put.
        r.addLayout(col, 1)
        name_controls([widget], label)
        widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        r.addWidget(widget, 0, Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(rw)
        return rw

    def _row_more(self, layout, label, desc, inner):
        """A second line of controls for the row `label` (its time window,
        say): tagged as that row, so search and "Show all settings" hide,
        show and find it with it. Added loose, it stayed when its row went."""
        w = QWidget(); w.setObjectName("settingRow")
        w.setProperty("searchText", f"{label} {desc or ''}".lower())
        w.setProperty("label", label)
        inner.setContentsMargins(0, 0, 0, 0)
        name_layout(inner, label)
        w.setLayout(inner)
        layout.addWidget(w)

    def _toggle(self, on):
        t = AnimatedToggle()
        t.setChecked(bool(on))
        return t

    def _copy_button(self, get_text):
        """A Copy button with a clear pressed state + a 'Copied ✓' confirmation
        (the plain button gave no feedback that the click registered)."""
        b = QPushButton("Copy"); b.setCursor(Qt.PointingHandCursor)
        b.setStyleSheet(
            f"QPushButton {{ background: {COLORS['surface2']}; color: {COLORS['text']};"
            f" border: 1px solid {COLORS['border']}; border-radius: 7px; padding: 6px 16px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {COLORS['card_hover']}; }}"
            f"QPushButton:pressed {{ background: {COLORS['accent_fill']}; color: {COLORS['on_accent']}; }}")

        def do_copy():
            QApplication.clipboard().setText(get_text())
            b.setText("Copied ✓")
            QTimer.singleShot(1400, lambda: b.setText("Copy"))
        b.clicked.connect(do_copy)
        return b

    def _combo(self, items, current=None, editable=False):
        c = QComboBox(); c.addItems(items)
        if editable:
            # the list is a set of suggestions: a value of the user's own is
            # as good, and is shown again the next time Settings opens
            c.setEditable(True)
            c.setInsertPolicy(QComboBox.NoInsert)
            # A box sizes itself to its list, less the arrow's share once it
            # can be typed into: "2.5 Mb/s" showed as "5 Mb/s".
            c.setMinimumWidth(150)
            if current:
                c.setCurrentText(current)
                c.lineEdit().setCursorPosition(0)
        elif current and current in items:
            c.setCurrentText(current)
        return c

    def _slider(self, lo, hi, val):
        s = QSlider(Qt.Horizontal); s.setRange(lo, hi); s.setValue(int(val)); s.setFixedWidth(220)
        s.setStyleSheet(_SLIDER_QSS % {"a": COLORS["accent"], "b": COLORS["border2"]})
        lbl = QLabel(str(int(val))); lbl.setFixedWidth(28); lbl.setStyleSheet("background:transparent;font-weight:700;")
        s.valueChanged.connect(lambda v: lbl.setText(str(v)))
        box = QWidget(); h = QHBoxLayout(box); h.setContentsMargins(0, 0, 0, 0); h.addWidget(s); h.addWidget(lbl)
        box._slider = s
        return box

    # ---- pages ----
    def _p_general(self, save_dir, ex):
        sa, v = self._page("General", "Manage basic application settings")
        f, g = self._card()
        self.dir_lbl = QLabel(save_dir); self.dir_lbl.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
        browse = QPushButton("Change…"); browse.clicked.connect(self._browse)
        row = self._row(g, "Default Download Folder", save_dir, browse)
        # the row's description is the folder: Change… updates it too (B46)
        self._dir_shown = row.findChildren(QLabel)[1]
        # unfinished downloads somewhere else, finished ones moved to their
        # folder (utils.INCOMPLETE_DIR)
        self.incomplete_dir = ex.get("incomplete_dir", "") or ""
        box = QWidget(); hb = QHBoxLayout(box); hb.setContentsMargins(0, 0, 0, 0)
        self.incomplete_lbl = QLabel()
        self.incomplete_lbl.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
        pick = QPushButton("Change…"); pick.clicked.connect(self._pick_incomplete)
        off = QPushButton("Off"); off.clicked.connect(lambda: self._set_incomplete(""))
        for w_ in (self.incomplete_lbl, pick, off):
            hb.addWidget(w_)
        self._set_incomplete(self.incomplete_dir)
        self._row(g, "Keep unfinished downloads in",
                  "Downloads are written here and moved to their folder when they "
                  "finish. Off: torrents and videos download in their own folder.",
                  box)
        v.addWidget(f)
        f2, g2 = self._card()
        self.auto_update = self._toggle(ex.get("auto_update_check", True))
        if not utils.store_package():           # the Store updates the Store copy
            self._row(g2, "Check for updates automatically",
                      "Asks GitHub for the newest version when HyperFetch starts and "
                      "once a day. Off means only when you press Check for Updates.",
                      self.auto_update)
        self.launch = self._combo(["Show main window", "Start minimized", "Start in tray"], ex.get("launch"))
        self._row(g2, "On application launch", "What happens when HyperFetch starts", self.launch)
        self.min_tray = self._toggle(ex.get("minimize_tray", True))
        self._row(g2, "Minimize to system tray", "Keep HyperFetch running in the background", self.min_tray)
        self.close_beh = self._combo(["Ask every time", "Minimize to tray", "Exit"], ex.get("close_behavior"))
        self._row(g2, "Close button behavior", "When clicking the close button", self.close_beh)
        self.clip_mon = self._toggle(ex.get("clipboard_monitor", False))
        self._row(g2, "Monitor clipboard", "Notify when a download link is copied", self.clip_mon)
        v.addWidget(f2); v.addStretch()
        return sa

    def _p_downloads(self, conc, segs, ex):
        sa, v = self._page("Downloads", "Configure download behavior and defaults")
        f, g = self._card()
        self.conc = self._slider(1, 16, conc)
        self._row(g, "Concurrent Downloads", "Maximum downloads at the same time", self.conc)
        self.conns = self._slider(1, 32, segs)
        self._row(g, "Segments per Download", "Simultaneous HTTP range segments per file", self.conns)
        # the queues there are: it listed "Main" alone, so one made in
        # Manage Queues could not be picked (2026-11-04)
        self.def_queue = self._combo(getattr(self, "_queue_names", None) or ["Main"],
                                     ex.get("default_queue"))
        self._row(g, "Default Queue", "Where new downloads land", self.def_queue)
        self.ask_before_add = self._toggle(not ex.get("skip_new_download_dialog", False))
        self._row(g, "Ask before adding a download",
                  "Show the New Download screen. Off means downloads are added "
                  "straight away with these defaults.", self.ask_before_add)
        self.show_complete = self._toggle(not ex.get("skip_complete_popup", False))
        self._row(g, "Show the completion popup",
                  "The celebration window when a download finishes. Off still "
                  "leaves the toast and the list entry.", self.show_complete)
        self.notify_added = self._toggle(ex.get("notify_added", True))
        self._row(g, "Notify when a download is added",
                  "A Windows notification for downloads added while HyperFetch is "
                  "not in front - from the browser, the web client, or with the "
                  "window in the tray.", self.notify_added)
        self.auto_start = self._toggle(ex.get("auto_start", True))
        self._row(g, "Auto start downloads", "Start downloads immediately after adding", self.auto_start)
        self.keep_awake = self._toggle(ex.get("keep_awake", False))
        self._row(g, "Keep the PC awake while downloading",
                  "Windows does not go to sleep while a download is running. The "
                  "screen can still turn off.", self.keep_awake)
        self.categorize = self._toggle(ex.get("categorize", True))
        self._row(g, "Organize into category folders",
                  "Auto-sort into Video / Music / Images / … subfolders by file type, "
                  "Other for the rest. A torrent is filed by its biggest file, before "
                  "it starts.", self.categorize)
        self.name_waiting = self._toggle(ex.get("name_waiting_videos", True))
        self._row(g, "Name videos while they wait",
                  "Reads the page of a queued or paused video once, so the list "
                  "shows its title and size and not \"watch.bin\". Off means it "
                  "is named when it starts.", self.name_waiting)
        self.hls_to_mp4 = self._toggle(ex.get("hls_to_mp4", False))
        self._row(g, "Save stream videos as MP4",
                  "Rewrites a finished stream video (HLS) as an ordinary MP4, so a "
                  "player can skip around in it without freezing. Needs ffmpeg. "
                  "Off keeps the file as it was downloaded.", self.hls_to_mp4)
        self.speed_limit = self._combo(["Unlimited", "1 Mb/s", "2 Mb/s", "5 Mb/s", "10 Mb/s", "25 Mb/s", "50 Mb/s", "100 Mb/s"], ex.get("speed_limit"), editable=True)
        self._row(g, "Download Speed Limit",
                  "For everything HyperFetch downloads, torrents included. "
                  "Pick one or type your own, in Mb/s.", self.speed_limit)
        self.throttle_en = self._toggle(ex.get("throttle_enabled", False))
        thr_desc = "Throttle to a slower speed during a daily time window"
        self._row(g, "Scheduled speed limit", thr_desc, self.throttle_en)
        trow = QHBoxLayout()
        self.thr_start = QTimeEdit(QTime.fromString(ex.get("throttle_start", "09:00"), "HH:mm")); self.thr_start.setDisplayFormat("HH:mm")
        self.thr_stop = QTimeEdit(QTime.fromString(ex.get("throttle_stop", "17:00"), "HH:mm")); self.thr_stop.setDisplayFormat("HH:mm")
        self.thr_limit = self._combo(["1 Mb/s", "2 Mb/s", "5 Mb/s", "10 Mb/s", "25 Mb/s"], ex.get("throttle_limit"), editable=True)
        trow.addWidget(QLabel("From")); trow.addWidget(self.thr_start)
        trow.addSpacing(8); trow.addWidget(QLabel("to")); trow.addWidget(self.thr_stop)
        trow.addSpacing(12); trow.addWidget(QLabel("limit")); trow.addWidget(self.thr_limit); trow.addStretch()
        self._row_more(g, "Scheduled speed limit", thr_desc, trow)
        self.when_complete = self._combo(["Show notification", "Open file", "Open folder",
                                          "Shut down PC", "Sleep", "Do nothing"],
                                         ex.get("when_complete"))
        self._row(g, "When download is complete", "Action when a download finishes", self.when_complete)
        self.open_complete = self._toggle(ex.get("open_on_complete", False))
        self._row(g, "Open file when complete", "Launch the file as soon as it finishes", self.open_complete)
        v.addWidget(f); v.addStretch()
        return sa

    def _p_network(self, ex):
        sa, v = self._page("Network", "Configure network and connection settings")
        f, g = self._card()
        self.conn_type = self._combo(["Default (Auto)", "Direct", "System Proxy"], ex.get("connection_type"))
        self._row(g, "Connection Type", "Select your internet connection type", self.conn_type)
        # Capped at 64, not 1000. Each connection is a real OS thread, and the
        # old range let the slider ask for a thousand of them — measured at 988
        # threads and 7.3 GB on a live app. Nothing above a few dozen downloads
        # any faster; a saved higher value still loads and is simply clamped.
        self.max_conn = self._slider(1, 64, min(64, int(ex.get("max_connections", 16) or 16)))
        self._row(g, "Max Connections", "Ceiling on parallel connections per download",
                  self.max_conn)
        self._lines_row(g, ex)
        self._proxy_url = (ex.get("proxy") or "").strip()
        self.proxy_btn = QPushButton("Configure" if not self._proxy_url else "Edit")
        self.proxy_btn.clicked.connect(self._config_proxy)
        # it did not say what torrents leave out (2026-11-12): aria2 proxies its
        # HTTP requests only
        self._row(g, "Proxy Settings", "Configure a proxy for downloads. Torrents send "
                  "only their HTTP trackers through it: UDP trackers, DHT and peers "
                  "connect directly.", self.proxy_btn)
        self.dns_https = self._toggle(ex.get("dns_https", False))
        self._row(g, "DNS over HTTPS", "Use secure DNS for resolving addresses", self.dns_https)
        self.dns_auto = self._toggle(ex.get("dns_auto", True))
        self._row(g, "Get past provider blocks",
                  "When your provider's DNS answers a site with a block page, look "
                  "that one site up over secure DNS, and send the start of each "
                  "connection to it in two pieces so the provider's filter does "
                  "not cut it. Everything else is left as it is.", self.dns_auto)
        # each rule copied too: the dialog's rows write into a rule, and with
        # the saved one shared an edit was live at once and Cancel kept it
        self._host_rules = {h: dict(r) for h, r in (ex.get("host_rules") or {}).items()
                            if isinstance(r, dict)}
        n = len(self._host_rules)
        self.hostrules_btn = QPushButton("Configure" if not n else f"Edit ({n})")
        self.hostrules_btn.clicked.connect(self._open_host_rules)
        self._row(g, "Per-host rules", "Override segments / force yt-dlp per host", self.hostrules_btn)
        v.addWidget(f); v.addStretch()
        return sa

    def _lines_row(self, g, ex):
        """Several internet connections for one download (lines.py; specs/
        2026-11-13-multi-line-downloads-design.md): the switch, and a tick for
        each line found. What is kept is the lines UNTICKED (unticked_lines):
        every other line is ticked, one plugged in later too - the saved
        ticked list of 2.8.10 is not read (it kept a phone plugged in after
        any Settings save unticked for good, 2026-11-24)."""
        import lines
        label = "Use more than one internet connection"
        desc = ("Adds speed only when each is its own internet line - a phone, "
                "another router. A phone's data counts against its plan.")
        self.multi_line = self._toggle(ex.get("multi_line", False))
        self._row(g, label, desc, self.multi_line)
        self._lines_off = list(ex.get("lines_off") or [])
        self._line_ticks = {}
        box = QVBoxLayout(); box.setSpacing(4)
        by_router = {}
        for name, ip, gw in lines.available():
            text = f"{name} ({ip})"
            if gw in by_router:
                text += f" - same router as {by_router[gw]}: adds no speed"
            else:
                by_router[gw] = name
            cb = QCheckBox(text)
            cb.setChecked(name not in self._lines_off)
            self._line_ticks[name] = cb
            box.addWidget(cb)
        if len(self._line_ticks) < 2:
            none = QLabel("No second connection found")
            none.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
            box.addWidget(none)
        self._row_more(g, label, desc, box)
        self.multi_line.toggled.connect(self._lines_enabled)
        self._lines_enabled(self.multi_line.isChecked())

    def _lines_enabled(self, on):
        for cb in self._line_ticks.values():
            cb.setEnabled(bool(on))

    def unticked_lines(self):
        """The lines unticked here, then those unticked before and not
        found now."""
        return ([n for n, cb in self._line_ticks.items() if not cb.isChecked()]
                + [n for n in self._lines_off if n not in self._line_ticks])

    def _open_host_rules(self):
        from gui2.dialogs.host_rules import HostRulesDialog
        HostRulesDialog(self, self._host_rules).exec()
        n = len(self._host_rules)
        self.hostrules_btn.setText("Configure" if not n else f"Edit ({n})")

    def _p_torrents(self, ex):
        """Everything that only torrents and magnets use, in one place: they
        were split between Network and Advanced, where nobody looking for
        "seeding" would think to look."""
        sa, v = self._page("Torrents", "Configure torrents, magnets and seeding")
        f, g = self._card()
        self.listen_port = QSpinBox(); self.listen_port.setRange(1024, 65535)
        # unset: the port the engine really uses (it showed 56666 while
        # aria2 listened on 51413, until the dialog was saved)
        import torrent
        self.listen_port.setValue(int(ex.get("listen_port") or torrent.DEFAULT_LISTEN_PORT))
        self.listen_port.setFixedWidth(130)
        self._row(g, "Listen Port", "Port for incoming (torrent) connections. "
                  "A new port is used once HyperFetch restarts.", self.listen_port)
        self.upnp = self._toggle(ex.get("upnp", True))
        # UPnP only: there is no NAT-PMP in upnp.py, and the label said so
        self._row(g, "Use UPnP", "Ask the router to open the listen port", self.upnp)
        self.disk_cache = self._toggle(ex.get("disk_cache", True))
        self._row(g, "Disk cache", "Buffer torrent writes in memory to spare the disk. "
                  "Takes effect once HyperFetch restarts.", self.disk_cache)
        self.preallocate = self._toggle(ex.get("preallocate", False))
        self._row(g, "Pre-allocate disk space", "Reserve each torrent's full size before downloading", self.preallocate)
        self.torrent_preview = self._toggle(ex.get("torrent_preview", False))
        self._row(g, "Preview while downloading",
                  "Fetch the start and end of each file first, so a partly "
                  "downloaded video plays and seeks. Slightly slower overall.",
                  self.torrent_preview)
        self.scrape_trackers = self._toggle(ex.get("scrape_trackers", True))
        self._row(g, "Check seeders of queued torrents",
                  "Ask the trackers now and then how many seeds and peers each "
                  "torrent has, shown on its card. They see this computer's "
                  "address and which torrents it wants, as they do anyway once "
                  "a torrent starts.", self.scrape_trackers)
        self.fetch_trackers = self._toggle(ex.get("fetch_trackers", True))
        self._row(g, "Keep the public tracker list up to date",
                  "Once a day, fetch the maintained lists of working public "
                  "trackers (GitHub and newTrackon) instead of keeping the list "
                  "this version came with.", self.fetch_trackers)
        self.seed_enabled = self._toggle(ex.get("seed_enabled", False))
        self._row(g, "Seed after completing",
                  "Keep sharing finished torrents. Off means you never give "
                  "back, which some private trackers ban.", self.seed_enabled)
        self.seed_ratio = QDoubleSpinBox()
        self.seed_ratio.setRange(0.0, 100.0); self.seed_ratio.setSingleStep(0.5)
        self.seed_ratio.setDecimals(1)
        self.seed_ratio.setValue(float(ex.get("seed_ratio", 1.0)))
        self.seed_ratio.setFixedWidth(80)
        self._row(g, "Stop seeding at ratio",
                  "Share this much of the download's size, then stop. 0 = no "
                  "ratio limit.", self.seed_ratio)
        self.seed_minutes = QSpinBox()
        self.seed_minutes.setRange(0, 10080); self.seed_minutes.setSuffix(" min")
        self.seed_minutes.setValue(int(ex.get("seed_minutes", 0)))
        self.seed_minutes.setFixedWidth(96)
        self._row(g, "Stop seeding after",
                  "Also stop once this long has passed. 0 = no time limit.",
                  self.seed_minutes)
        self.upload_limit = self._combo(
            ["Unlimited", "50 KB/s", "100 KB/s", "250 KB/s", "500 KB/s",
             "1 MB/s", "2 MB/s", "5 MB/s"],
            ex.get("upload_limit", "Unlimited"))
        self._row(g, "Upload speed limit",
                  "Caps what torrents send. Home connections upload far slower "
                  "than they download, so an uncapped upload slows the download "
                  "too — and everything else on the network.",
                  self.upload_limit)
        self.seed_enabled.toggled.connect(self._sync_seed_rows)
        self._sync_seed_rows(self.seed_enabled.isChecked())
        v.addWidget(f); v.addStretch()
        return sa

    def _p_browser(self, ex):
        sa, v = self._page("Browser Integration", "Integrate with your web browser")
        f, g = self._card()
        get = QPushButton("  Get Extension"); get.setIcon(themed_icon("open", "text"))
        # one store a browser: Firefox cannot install from Chrome's, nor Chrome from Mozilla's
        stores = QMenu(get)
        for store, url in utils.EXTENSION_STORES.items():
            stores.addAction(store).triggered.connect(
                lambda _=False, u=url: __import__("webbrowser").open(u))
        get.setMenu(stores)
        self.get_extension = get
        self._row(g, "Browser Extension", "Install the HyperFetch extension for Chrome, Firefox or Edge", get)
        v.addWidget(f)
        f2, g2 = self._card()
        # A "Detected" switch each for Chrome and Edge stood here: nothing
        # detected a browser, and nothing read the switch (2026-11-11).
        # on-page download-button corner — served to the extension via /ping;
        # the extension mirrors it into chrome.storage when its popup opens
        _corners = {"Top right": "top-right", "Top left": "top-left",
                    "Bottom right": "bottom-right", "Bottom left": "bottom-left"}
        self._badge_corner_map = _corners
        cur = next((k for k, val in _corners.items()
                    if val == ex.get("badge_corner", "top-right")), "Top right")
        self.badge_corner = self._combo(list(_corners), cur)
        self._row(g2, "Download button position",
                  "Corner of the on-page download button (you can also drag it on the page)",
                  self.badge_corner)
        v.addWidget(f2)
        f3, g3 = self._card()
        f3.setProperty("everyday", True)               # the pairing token: shown always
        trow = QHBoxLayout()
        tok = QLineEdit(self._token); tok.setReadOnly(True)
        tok.setAccessibleName("Browser Pairing Token")
        copy = self._copy_button(lambda: self._token)
        trow.addWidget(tok, 1); trow.addWidget(copy)
        lab = QLabel("Browser Pairing Token"); lab.setStyleSheet("font-weight:700;background:transparent;")
        g3.addWidget(lab); g3.addLayout(trow)
        # Firefox cannot pair itself; each install was allowed here, once, by
        # its code. Forgetting them is how to take that back - they ask again.
        pr = getattr(self, "_pair_requests", None)
        if pr is not None:
            forget = QPushButton()
            def _show_paired():
                n = pr.count()
                forget.setText("Forget %d" % n if n else "None paired")
                forget.setEnabled(bool(n))
            def _forget():
                pr.forget_all()
                # a new token now: the old one is what they held (B23)
                self._token = utils.get_or_create_token()
                tok.setText(self._token)
                _show_paired()
            forget.clicked.connect(_forget)
            _show_paired()
            self._row(g3, "Paired Firefox browsers",
                      "Firefox installs you allowed to send downloads here. Forget them "
                      "and each has to ask again.", forget)
        v.addWidget(f3)

        # ---- Auto Capture Links allowlist (the app is the source of truth; the
        # extension only has the on/off toggle) ----
        f4, g4 = self._card()
        cap_lab = QLabel("Auto Capture Links"); cap_lab.setStyleSheet("font-weight:700;background:transparent;")
        cap_hint = QLabel("When you click a link in your browser it is captured for "
                          "download by the app. Only the file types below are captured "
                          "(leave empty to capture everything).")
        cap_hint.setWordWrap(True)
        cap_hint.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
        exts = ex.get("capture_exts")
        if exts is None:
            exts = utils.DEFAULT_CAPTURE_EXTS
        self.capture_exts = QLineEdit(" ".join(exts))
        self.capture_exts.setPlaceholderText("e.g. zip rar 7z iso exe mp4   —   space separated; empty = capture all")
        self.capture_exts.setAccessibleName("File types to capture")
        g4.addWidget(cap_lab); g4.addWidget(cap_hint); g4.addWidget(self.capture_exts)
        v.addWidget(f4); v.addStretch()
        return sa

    @staticmethod
    def _parse_exts(text):
        """Split the capture-allowlist field into a clean, lowercase, de-dotted,
        de-duplicated extension list."""
        out = []
        for tok in (text or "").replace(",", " ").split():
            e = tok.lstrip(".").lower()
            if e and e not in out:
                out.append(e)
        return out

    @staticmethod
    def _lan_ip():
        """This PC's address on the local network.

        Opening a UDP socket towards a routable address makes the OS pick the
        interface it would actually route through, which is the one the phone
        can reach — gethostbyname often answers 127.0.0.1 or picks a virtual
        adapter on a machine with Docker or a VPN installed. Nothing is sent.
        """
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"
        finally:
            s.close()

    def _p_web(self, ex):
        """Web Client — the browser page this app serves to other devices.

        Kept apart from Browser Integration on purpose: that page is about the
        extension driving downloads INTO the app, this one is about the app
        serving a UI OUT. They share nothing, not even a secret.
        """
        import web_auth

        sa, v = self._page("Web Client",
                           "Use HyperFetch from a browser or your phone")

        f, g = self._card()
        self.web_enabled = self._toggle(web_auth.is_enabled())
        self._row(g, "Enable web client",
                  "Serve the HyperFetch page. While this is off the page says so "
                  "and no download can be read or controlled through it.",
                  self.web_enabled)
        v.addWidget(f)

        # ---- sign in ----
        f2, g2 = self._card()
        self.web_user = QLineEdit(web_auth.username())
        self.web_user.setPlaceholderText("admin")
        self.web_user.setFixedWidth(220)
        self._row(g2, "Username", "What you type on the sign-in page.",
                  self.web_user)

        self.web_pass = QLineEdit()
        self.web_pass.setEchoMode(QLineEdit.Password)
        self.web_pass.setFixedWidth(220)
        has = web_auth.has_password()
        self.web_pass.setPlaceholderText(
            "leave blank to keep current" if has else "set a password")
        self._row(g2, "Password",
                  ("A password is set. Type a new one to change it."
                   if has else
                   "No password set yet — the page cannot be used until there is one."),
                  self.web_pass)

        note = QLabel(
            "At least %d characters. A password under %d characters is fine while "
            "the page answers only this PC, but will not be accepted once it is "
            "opened to your network."
            % (web_auth.MIN_PASSWORD, web_auth.MIN_LAN_PASSWORD))
        note.setWordWrap(True)
        note.setStyleSheet(
            f"color:{COLORS['muted']};font-size:{fpx(11)};background:transparent;")
        g2.addWidget(note)
        v.addWidget(f2)

        # ---- reach it from other devices ----
        f4, g4 = self._card()
        self.web_lan = self._toggle(web_auth.lan_allowed())
        self._row(g4, "Allow access from my network",
                  "Let your phone and other devices on this network open the "
                  "page. Needs a password of at least %d characters, and takes "
                  "effect when HyperFetch restarts."
                  % web_auth.MIN_LAN_PASSWORD,
                  self.web_lan)
        v.addWidget(f4)

        # ---- where it is ----
        f3, g3 = self._card()
        from api_server import PORT as _web_port
        url = "http://127.0.0.1:%d/ui/" % _web_port
        self._web_url = url
        lab = QLabel("Address")
        lab.setStyleSheet("font-weight:700;background:transparent;")
        row = QHBoxLayout()
        box = QLineEdit(url); box.setReadOnly(True); box.setAccessibleName("Web client address")
        openb = QPushButton("  Open"); openb.setIcon(themed_icon("open", "text"))
        openb.clicked.connect(lambda: __import__("webbrowser").open(url))
        row.addWidget(box, 1)
        row.addWidget(self._copy_button(lambda: url))
        row.addWidget(openb)
        g3.addWidget(lab); g3.addLayout(row)

        # The address to type on the phone. Shown as soon as LAN access is on,
        # because "it is enabled" without an address is not actionable.
        lan_url = "http://%s:%d/ui/" % (self._lan_ip(), _web_port)
        self.lan_row = QWidget()
        lr = QVBoxLayout(self.lan_row)
        lr.setContentsMargins(0, 8, 0, 0); lr.setSpacing(6)
        lan_lab = QLabel("On your network")
        lan_lab.setStyleSheet("font-weight:700;background:transparent;")
        lrow = QHBoxLayout()
        lan_box = QLineEdit(lan_url); lan_box.setReadOnly(True)
        lan_box.setAccessibleName("Web client address on your network")
        lrow.addWidget(lan_box, 1)
        lrow.addWidget(self._copy_button(lambda: lan_url))
        lr.addWidget(lan_lab); lr.addLayout(lrow)
        g3.addWidget(self.lan_row)
        v.addWidget(f3)

        # Grey the credentials out while it is switched off, so the page cannot
        # look configurable when nothing it says would take effect.
        def _sync(on):
            for w in (self.web_user, self.web_pass, self.web_lan):
                w.setEnabled(bool(on))
            self.lan_row.setVisible(bool(on) and self.web_lan.isChecked())
        self.web_enabled.toggled.connect(_sync)
        self.web_lan.toggled.connect(lambda _=False: _sync(self.web_enabled.isChecked()))
        _sync(self.web_enabled.isChecked())

        v.addStretch()
        return sa

    def _p_appearance(self, theme, accent, ex):
        sa, v = self._page("Appearance", "Customize the look and feel")
        f, g = self._card()
        
        # Custom visual theme cards
        self._sel_theme = (theme or "dark").capitalize()
        t_row = QHBoxLayout(); t_row.setSpacing(16)
        self.t_btns = {}
        
        def _make_tcard(name):
            btn = QPushButton(name)
            btn.setFixedSize(130, 84)
            btn.setCursor(Qt.PointingHandCursor)
            bg = COLORS['surface2'] if name == "Dark" else ("#f8fafc" if name == "Light" else COLORS['surface'])
            fg = "white" if name == "Dark" else ("black" if name == "Light" else COLORS['text'])
            btn.setStyleSheet(f"QPushButton {{ background: {bg}; color: {fg}; border: 2px solid transparent; border-radius: 8px; font-weight: 700; font-size: {fpx(14)}; }}"
                              f"QPushButton:hover {{ border: 2px solid {COLORS['accent2']}; }}")
            btn.clicked.connect(lambda _, n=name: self._set_theme(n))
            return btn
            
        for n in ["Dark", "Light", "System"]:
            btn = _make_tcard(n)
            self.t_btns[n] = btn
            t_row.addWidget(btn)
        t_row.addStretch()
        self._set_theme(self._sel_theme) # apply border to active
        
        lbl = QLabel("Theme"); lbl.setStyleSheet(f"font-weight:700;color:{COLORS['text']};background:transparent;")
        g.addWidget(lbl); g.addLayout(t_row); g.addSpacing(8)
        
        # accent swatches
        srow = QHBoxLayout(); srow.setSpacing(8)
        self._accent_btns = {}
        for key, hexv in ACCENTS.items():
            b = QPushButton(); b.setFixedSize(26, 26); b.setCursor(Qt.PointingHandCursor)
            b.setAccessibleName(f"{key.title()} accent colour")     # a swatch is only a colour
            b.setStyleSheet(self._swatch_style(hexv, key == accent))
            b.clicked.connect(lambda _=False, k=key: self._pick_accent(k))
            self._accent_btns[key] = b; srow.addWidget(b)
        srow.addStretch()
        acc_l = QLabel("Accent Color"); acc_l.setStyleSheet("font-weight:700;background:transparent;")
        g.addWidget(acc_l); g.addLayout(srow)
        self.font_size = self._combo(["Small", "Medium", "Large"], ex.get("font_size"))
        self._row(g, "Font Size", "Application font size", self.font_size)
        su_cur = "Bytes (KB/s)" if ex.get("speed_units") == "bytes" else "Bits (Kb/s)"
        self.speed_units = self._combo(["Bits (Kb/s)", "Bytes (KB/s)"], su_cur)
        self._row(g, "Speed Units", "Show download speed in bits or bytes", self.speed_units)
        v.addWidget(f); v.addStretch()
        return sa

    def _p_advanced(self, verify, sched_en, sstart, sstop, ex):
        sa, v = self._page("Advanced", "Configure advanced settings")
        f, g = self._card()
        self.verify = self._toggle(verify)
        self._row(g, "Verify HTTPS Certificates", "Verify website certificates (recommended)", self.verify)
        self.sched = self._toggle(sched_en)
        self._row(g, "Scheduler", "Enable time-based scheduling", self.sched)
        srow = QHBoxLayout()
        self.t_start = QTimeEdit(QTime.fromString(sstart, "HH:mm")); self.t_start.setDisplayFormat("HH:mm")
        self.t_stop = QTimeEdit(QTime.fromString(sstop, "HH:mm")); self.t_stop.setDisplayFormat("HH:mm")
        srow.addWidget(QLabel("Start")); srow.addWidget(self.t_start)
        srow.addSpacing(12); srow.addWidget(QLabel("Stop")); srow.addWidget(self.t_stop); srow.addStretch()
        self._row_more(g, "Scheduler", "Enable time-based scheduling", srow)
        self.hash_check = self._toggle(ex.get("hash_check", False))
        self._row(g, "Enable hash verification", "Verify file integrity after download", self.hash_check)
        self.debug_log = self._toggle(ex.get("debug_log", False))
        self._row(g, "Debug logging", "Save detailed logs for troubleshooting", self.debug_log)
        self.console_btn = QPushButton("  Open Console")
        self.console_btn.setIcon(themed_icon("info", "text"))
        self.console_btn.clicked.connect(self._open_console)
        self._row(g, "Developer Console", "Live log viewer for troubleshooting", self.console_btn)
        v.addWidget(f); v.addStretch()
        return sa

    def _sync_seed_rows(self, on):
        """Grey the two limits out when seeding is off — they decide nothing
        then, and a live-looking control that does nothing is a lie."""
        self.seed_ratio.setEnabled(bool(on))
        self.seed_minutes.setEnabled(bool(on))

    def _open_console(self):
        from gui2.dialogs.console import ConsoleDialog
        # show(), not exec(): a log viewer you cannot use the app behind is
        # useless — the whole point is watching the log WHILE doing the thing
        # that misbehaves. The reference is kept on the dialog so it is not
        # garbage-collected the moment this method returns.
        # Parented to the MAIN WINDOW, not to Settings. Settings itself runs
        # modal via exec(), so a console owned by it stays blocked behind that
        # modality no matter how it is shown — the app would still be frozen.
        owner = self.parent() or self
        dlg = getattr(owner, "_console_dlg", None)
        if dlg is None:
            dlg = ConsoleDialog(owner)
            dlg.setModal(False)
            dlg.setWindowModality(Qt.NonModal)
            owner._console_dlg = dlg
            dlg.finished.connect(lambda *_: setattr(owner, "_console_dlg", None))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _p_about(self):
        sa, v = self._page("About", "")
        f, g = self._card()
        f.setProperty("everyday", True)
        title = QLabel(f"HyperFetch v{APP_VERSION}"); title.setStyleSheet(f"font-weight:800;font-size:{fpx(15)};background:transparent;")
        desc = QLabel(utils.TAGLINE); desc.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
        g.addWidget(title); g.addWidget(desc)
        brow = QHBoxLayout()
        store = utils.store_package()           # the Store updates the Store copy
        if not store:
            upd = QPushButton("Check for Updates"); upd.clicked.connect(self._check_updates)
            brow.addWidget(upd)
        crash = QPushButton("Open Crash Folder"); crash.clicked.connect(self._open_crashes)
        brow.addWidget(crash); brow.addStretch()
        g.addLayout(brow)
        self.upd_lbl = QLabel("Updates come from the Microsoft Store." if store else "")
        self.upd_lbl.setStyleSheet(f"color:{COLORS['muted']};background:transparent;")
        g.addWidget(self.upd_lbl)
        self._update_url = ""
        self.upd_btn = QPushButton("Download update"); self.upd_btn.setObjectName("primary")
        self.upd_btn.setVisible(False)
        self.upd_btn.clicked.connect(self._download_update)
        g.addWidget(self.upd_btn)
        links = QHBoxLayout()
        # they were there, connected to nothing (2026-11-04)
        lic = QPushButton("License"); lic.setObjectName("ghost")
        lic.clicked.connect(self._show_license)
        cred = QPushButton("Credits"); cred.setObjectName("ghost")
        cred.clicked.connect(self._show_credits)
        links.addWidget(lic); links.addWidget(cred)
        self.feedback_btn = None
        if feedback.available():            # HyperFetch has no Help menu: here
            self.feedback_btn = QPushButton("Send feedback…"); self.feedback_btn.setObjectName("ghost")
            self.feedback_btn.clicked.connect(lambda *_: feedback.open_form(APP_VERSION))
            links.addWidget(self.feedback_btn)
        links.addStretch()
        g.addLayout(links)
        v.addWidget(f); v.addStretch()
        return sa

    def _show_license(self):
        from gui.theme import resource_path
        try:
            with open(resource_path("LICENSE"), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            import updater
            text = "MIT License: https://github.com/%s/blob/main/LICENSE" % updater.REPO
        self._show_text("License", text)

    def _show_credits(self):
        """What the build ships, as its build listed it (third_party): the
        list was typed by hand - eleven of the two dozen (2026-11-11)."""
        import html
        import third_party
        from PySide6.QtCore import QUrl
        from gui.theme import resource_path

        def row(e):
            name = html.escape("%s %s" % (e["name"], e.get("version") or ""))
            if e.get("url"):
                name = '<a href="%s">%s</a>' % (html.escape(e["url"], quote=True), name)
            return "<p>%s &mdash; %s</p>" % (name, html.escape(e.get("licence") or "see its licence"))

        folder = QUrl.fromLocalFile(resource_path("licenses")).toString()
        notices = QUrl.fromLocalFile(resource_path("licenses", "THIRD-PARTY-NOTICES.txt")).toString()
        self._show_text("Credits", "<p>HyperFetch is built on, and ships with:</p>"
                        + "".join(row(e) for e in third_party.credits())
                        + '<p>Their licence texts are in the <a href="%s">licenses</a> folder. '
                        "It also ships two programs under the GNU GPL, aria2 (torrents) and "
                        "FFmpeg (videos), and uses Qt under the GNU LGPL: the versions "
                        "shipped and where their source is are in "
                        '<a href="%s">THIRD-PARTY-NOTICES.txt</a>.</p>' % (folder, notices),
                        rich=True)

    def _show_text(self, title, text, rich=False):
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(520, 440)
        lay = QVBoxLayout(dlg)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        if rich:
            view.setHtml(text)
        else:
            view.setPlainText(text)
        lay.addWidget(view)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dlg.reject)
        lay.addWidget(close)
        dlg.exec()

    # ---- behaviour ----
    def _swatch_style(self, hexv, sel):
        border = "white" if sel else COLORS["border2"]
        return f"QPushButton{{background:{hexv};border:2px solid {border};border-radius:13px;}}"

    def _pick_accent(self, key):
        self._accent = key
        for k, b in self._accent_btns.items():
            b.setStyleSheet(self._swatch_style(ACCENTS[k], k == key))

    def _set_theme(self, name):
        self._sel_theme = name
        for k, b in self.t_btns.items():
            bg = COLORS['surface2'] if k == "Dark" else ("#f8fafc" if k == "Light" else COLORS['surface'])
            fg = "white" if k == "Dark" else ("black" if k == "Light" else COLORS['text'])
            border = COLORS['accent'] if k == name else COLORS['border']
            b.setStyleSheet(f"QPushButton {{ background: {bg}; color: {fg}; border: 2px solid {border}; border-radius: 8px; font-weight: 700; font-size: {fpx(14)}; }}"
                            f"QPushButton:hover {{ border: 2px solid {COLORS['accent2']}; }}")


    def _pick_incomplete(self):
        d = QFileDialog.getExistingDirectory(self, "Keep unfinished downloads in",
                                             self.incomplete_dir or self.dir_lbl.text())
        if d:
            self._set_incomplete(d)

    def _set_incomplete(self, d):
        self.incomplete_dir = d
        name = os.path.basename(d.rstrip("/\\")) or d
        self.incomplete_lbl.setText(name if d else "Off")
        self.incomplete_lbl.setToolTip(d)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Default download folder", self.dir_lbl.text())
        if d:
            self.dir_lbl.setText(d)
            self._dir_shown.setText(d)

    def _config_proxy(self):
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self, "Proxy", "Proxy URL (e.g. http://host:port) — leave blank for none:",
            text=self._proxy_url)
        if not ok:
            return
        text = text.strip()
        if "://" in text and not text.lower().startswith(("http://", "https://")):
            # neither engine can use one: requests has no SOCKS support in the
            # build, and aria2 does not even start with it (2026-11-06)
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Proxy", "HyperFetch can use http:// and "
                                "https:// proxies only. That one was not saved.")
            return
        self._proxy_url = text
        self.proxy_btn.setText("Edit" if self._proxy_url else "Configure")

    def _check_updates(self):
        """Ask GitHub on a thread, the answer taken up here by a timer: asked
        on this one, the Settings window froze until GitHub answered (up to
        6 s, longer offline; 2026-11-04)."""
        self.upd_lbl.setText("Checking…"); self.upd_btn.setVisible(False)
        if getattr(self, "_upd_answer", None) is not None:
            return                              # pressed again while it asks
        import threading
        self._upd_answer = []
        if getattr(self, "_upd_timer", None) is None:
            # a bound method, not a closure over the page and the timer: that
            # cycle, collected, tore the page down under Qt and crashed
            self._upd_timer = QTimer(self)
            self._upd_timer.timeout.connect(self._take_update_answer)
        self._upd_timer.start(100)
        threading.Thread(target=self._ask_for_update, args=(self._upd_answer,),
                         name="update-check", daemon=True).start()

    @staticmethod
    def _ask_for_update(answer):
        import updater
        try:
            answer.append(updater.check_for_update(APP_VERSION, force=True))
        except Exception:
            answer.append(None)

    def _take_update_answer(self):
        if self._upd_answer:
            self._upd_timer.stop()
            info, self._upd_answer = self._upd_answer[0], None
            self._show_update(info)

    def _show_update(self, info):
        if not info:
            self.upd_lbl.setText("Failed to check for updates.")
        elif info.get("available"):
            latest = info.get("version", "")
            self._update_found = info
            # the Windows installer, else the release page
            self._update_url = info.get("installer") or info.get("url", "")
            self.upd_lbl.setText(f"Update available: {latest}")
            self.upd_btn.setText(f"Download {latest}")
            self.upd_btn.setVisible(True)
        else:
            self.upd_lbl.setText("You are on the latest version.")

    def _download_update(self):
        """Fetch the update with the app itself.

        The button used to open the installer's link in the browser. Whether
        the file then came back here depended on the browser extension catching
        it - installed, paired, its capture switched on - and when it did not,
        a download manager had sent its own update to the browser's downloads.

        It goes into this app's list, with no New Download dialog: there is
        nothing to choose about it, and a dialog would open behind this window.
        Only a release with no installer attached, or no window to add to,
        still opens the browser.
        """
        url = self._update_url
        if not url:
            return
        name = url.split("?")[0].rsplit("/", 1)[-1]
        window = self.parent()
        start = getattr(window, "_start_update", None)
        add = getattr(window, "_add_download", None)
        if not name.lower().endswith(".exe") or not (callable(start) or callable(add)):
            __import__("webbrowser").open(url)      # a release page, or no window to add to
            return
        if callable(start):
            # the window knows it for the update: it checks the file when it is
            # down and offers to run it
            start(getattr(self, "_update_found", None))
            where = ("It is downloading here, in the list. When it is down HyperFetch "
                     "offers to install it.")
        else:
            add(url, name, None, ask=False)
            where = ("Downloading it here: it is in the list. Run it when it has "
                     "finished, and the installer closes HyperFetch for you.")
        self.upd_lbl.setText(where)
        self.upd_btn.setVisible(False)              # a second click would add it again

    def _open_crashes(self):
        import os
        d = crash_reporter.crashes_dir() if hasattr(crash_reporter, "crashes_dir") else getattr(crash_reporter, "CRASH_DIR", "")
        if d and os.path.isdir(d):
            try:
                os.startfile(d)
            except OSError:
                pass

