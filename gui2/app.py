"""The HyperFetch main window (DownloadAppV2).

Owns the backend wiring (settings, QueueManager, state restore, embedded Flask
server, 500ms refresh) behind a widget-based view: Sidebar | (top bar + grouped
DownloadList). Task actions, settings application, keyboard shortcuts, and the
tray/scheduler live in mixins (gui2/app_settings.py, app_actions.py,
app_shortcuts.py, app_system.py) to keep this file focused on the view.

Run with:  python main.py
"""
import json
import os
import time
import threading
import urllib.parse
from collections import deque

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLineEdit, QPushButton, QButtonGroup,
    QComboBox, QMenu, QApplication, QDialog, QInputDialog, QMessageBox,
    QLabel, QSystemTrayIcon, QLayout, QAbstractButton
)
from PySide6.QtCore import (
    Qt, QTimer, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve, QByteArray, QEvent,
    QPoint, QUrl
)
from PySide6.QtGui import QIcon, QKeySequence, QShortcut, QAction, QFont

import task as T
import utils
import pairing
import plain_errors
import scrape
import torrent as _torrent
import yt_dl
from queue_manager import QueueManager
from api_server import run_server, PORT

from gui.theme import APP_VERSION, apply_theme, resource_path, human_speed
from gui.icons import themed_icon
from gui2.dialogs.settings import SettingsDialogV2
from gui2.dialogs.complete import CompleteDialog
from gui2.dialogs.pair import show_next as show_pair_question
from gui2.notify import AddedNotifier, YieldNotifier
from gui2.toast import ToastManager
from gui2 import gc_guard, palette
from gui2.sidebar import Sidebar, wide_width
from gui2.download_list import DownloadList
from gui2.details_drawer import DetailsDrawer
from gui2.status_bar import SessionCount, StatusBar
from gui2.dialogs.new_download import NewDownloadDialog
from gui2.app_settings import SettingsMixin
from gui2.app_actions import ActionsMixin
from gui2.app_shortcuts import ShortcutsMixin
from gui2.app_system import SystemMixin
from gui2.app_update import UpdateMixin
from gui2.dialogs import whats_new



# Placeholder names the engine uses before it knows better. A magnet has no
# filename in its URL, so filename_from_url invents one, and the "Added"
# toast announced "download.bin" instead of what the user just clicked.
_PLACEHOLDER_NAMES = ("download.bin", "magnet_.bin", "torrent", "magnet.bin")


def _in_filter(t, flt):
    """Whether a download belongs under a sidebar entry: a state, or the
    category it is listed under (utils.category_of)."""
    return (flt == "All"
            or (flt == "Active" and t.status in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED))
            or (flt == "Paused" and t.status == T.PAUSED)
            or (flt == "Completed" and t.status == T.COMPLETED)
            or (flt == "Failed" and t.status in (T.ERROR, T.CANCELLED))
            or utils.category_of(t) == flt)


def _display_name(url, filename=""):
    """The best human name available for a freshly added download."""
    name = (filename or "").strip()
    if name and name.lower() not in _PLACEHOLDER_NAMES:
        return name
    dn = _torrent.magnet_name(url or "")
    if dn:
        return dn
    return name or utils.filename_from_url(url or "") or (url or "")[:60]


def _unwrapped(word):
    """A word of a sentence without what the sentence put around it - "(", a
    full stop, quotes - keeping a ")" the word opened: "wiki/Foo_(bar)"."""
    w = word.lstrip("(<[\"'")
    while w and w[-1] in ".,;:!?)>]\"'":
        if w[-1] == ")" and w.count("(") >= w.count(")"):
            break
        w = w[:-1]
    return w


SORT_KEYS = ["Added", "Name", "Size", "Progress", "Speed", "Seeds", "Peers"]
OPEN_GATHER = 1.0    # s with no more opened files before those that came are added
MANY_AFTER = 10.0    # s after several were added that one more joins them quietly


def _seeds_peers(t, now):
    """(seeds, peers) a torrent is known to have: live while it runs, else
    what its trackers last said (swarm.py). -1 for unknown and for anything
    that is not a torrent, so those go last."""
    import swarm
    if not _torrent.is_torrent_task(t.url, t.filename):
        return -1, -1
    if t.status == T.DOWNLOADING:
        return int(t.tor_seeds or 0), int(t.tor_conns or 0)
    seeds = swarm.known_seeds(t, now)
    fresh = now - float(getattr(t, "swarm_at", 0) or 0) <= swarm.FRESH_FOR
    peers = getattr(t, "swarm_peers", None) if fresh else None
    return (-1 if seeds is None else int(seeds)), (-1 if peers is None else int(peers))


class DownloadAppV2(SettingsMixin, ActionsMixin, ShortcutsMixin, SystemMixin, UpdateMixin,
                    QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.setWindowTitle("HyperFetch")
        self.setMinimumSize(940, 560)
        self.resize(1180, 720)               # default; _restore_window overrides if saved
        self.setAcceptDrops(True)
        from gui2.brand import brand_icon
        self.setWindowIcon(brand_icon())     # same logo as the in-app brand + settings

        self._settings_path = os.path.join(utils.app_data_dir(), "settings.json")
        self._state_path = os.path.join(utils.app_data_dir(), "downloads.json")
        self._load_settings()

        self.queue = QueueManager(queues=self.queues_config, segments=self.segments)
        self._sync_concurrency()             # aria2's limit, before it starts
        # Resolve magnet names/sizes for tasks that are only queued or paused,
        # so a queue of magnets is not a list of identical placeholders.
        self._meta = _torrent.MetadataPrefetcher(lambda: self.queue.tasks)
        self._meta.start()
        # Ask trackers how many seeders each waiting torrent has, for the cards
        # and for whom a stuck torrent gives way to (scrape.py). Settings -> Torrents.
        self._scout = scrape.SwarmScout(lambda: self.queue.tasks,
                                        enabled_fn=self._scrape_enabled)
        self._scout.start()
        # Keep the public tracker list fresh from maintained lists (trackers.py).
        import trackers
        self._trackers = trackers.Refresher(
            enabled_fn=lambda: bool(self._extras.get("fetch_trackers", True)))
        self._trackers.start()
        # Give a waiting video its title and folder, as a waiting magnet gets
        # its name: a row of "watch.bin" says nothing about what is in the list.
        self._names = yt_dl.NameScout(lambda: self.queue.tasks, self.queue.while_waiting,
                                      enabled_fn=self._naming_enabled)
        self._names.start()
        self._names_saved = 0         # how many of its names the saved list has
        self.pending = deque()
        # before anything can refresh(): _restore_window does, for a saved
        # filter (2.8.2 died on start without it)
        self._moves = deque()       # (task, target, folder, error) from move threads
        self._mirror_checks = deque()   # (task, link, why not) from link checks
        self._deletes = deque()         # [names not deleted] from delete threads
        # Firefox installs asking to pair, and the ones allowed (pairing.py).
        # The server records the asking; refresh() puts the question.
        self.pair_requests = pairing.PairRequests(
            os.path.join(utils.app_data_dir(), "paired_browsers.json"))
        self.pair_requests.on_new_token.append(self._token_changed)   # Forget (B23)
        self._pair_dlg = None
        self._added_notifier = AddedNotifier()   # "Download added" notifications
        self._yield_notifier = YieldNotifier()   # a torrent gave its slot back
        self._speed = {}              # id -> (last_dl, last_t, bps)
        self._spark = {}              # id -> deque(bps) for the live card sparkline
        self._session = SessionCount()    # this session's totals, for the status bar
        self._filter = "All"
        self._search = ""
        self._completed_seen = None
        self._init_update()           # a new version: gui2/app_update.py
        # ids of torrents that completed while seeding: aria2 still had their
        # files open, so they are filed into a category once it lets go
        self._unfiled = set()
        self._power_dlg = None       # live shutdown countdown, if one is armed
        self._errored_seen = None
        self._sidebar_collapsed = False
        self._scheduler_active = False
        self._clip_last = ""
        self._quit_requested = False

        # Font size must be applied BEFORE the UI is built: widgets bake their
        # font size into inline styles at construction, exactly like theme
        # colours. Applying it afterwards (as this used to) left every already
        # constructed widget at the default size, which is why the setting
        # appeared to do nothing.
        palette.set_font_scale(self._extras.get("font_size", "Medium"))
        self._build_ui()
        self._setup_tray()
        self._setup_shortcuts()
        self._apply_appearance()
        self._load_state()
        self._release_proxy_holds()     # held in an earlier run, put right since
        self._resume_deletes()          # "Delete from disk" the last close cut short
        self._proxy_hold_due = True     # said once, by the first refresh() after this
        self._start_server()
        self._play_waiting = set()          # Play now: ids waiting for their start
        self._restore_window()

        self._tick_errors = set()   # distinct refresh failures already logged
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(500)

        # Kept on self: a closure connected to a signal is not always strongly
        # referenced by PySide6, and one collected early would disable the very
        # timer this wrapping exists to protect — silently, which is the whole
        # problem being fixed.
        self._sched_slot = self._guarded(self._check_scheduler)
        self._autosave_slot = self._guarded(self._autosave_tick)

        self._sched_timer = QTimer(self)
        self._sched_timer.timeout.connect(self._sched_slot)
        self._sched_timer.start(60000)
        QTimer.singleShot(1000, self._sched_slot)

        # autosave: periodic state flush while anything is active, so a crash /
        # force-kill never loses more than ~30s of progress (segment counters
        # drive resume; a stale save re-downloads the gap otherwise)
        self._autosave = QTimer(self)
        self._autosave.timeout.connect(self._autosave_slot)
        self._autosave.start(30000)
        self.refresh()

        if not self._extras.get("welcomed"):     # first run -> pairing onboarding
            QTimer.singleShot(500, self._show_welcome)
        # First start after an update -> its notes. Recorded only as they show:
        # --selftest (real app-data, no event loop) uses nothing up.
        if whats_new.due(self._extras, utils.APP_VERSION):
            QTimer.singleShot(800, self._show_whats_new)
        elif self._extras.get("last_version") != utils.APP_VERSION:
            self._extras["last_version"] = utils.APP_VERSION
            self._save_settings()

    def _show_whats_new(self):
        # Start in tray / minimized (with Windows, at login): not a window
        # alone on the desktop - it waits for the main window to open
        self._whats_new_waiting = not self.isVisible() or self.isMinimized()
        version = utils.APP_VERSION
        if self._whats_new_waiting or self._extras.get("last_version") == version:
            return                                   # out of sight, or shown already
        self._extras["last_version"] = version
        self._save_settings()
        text = whats_new.notes_for(version)
        if not text:
            return
        dlg = whats_new.WhatsNewDialog(self, version, text)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setWindowModality(Qt.NonModal)       # shown, never exec()'d
        self._whats_new = dlg
        dlg.show()

    def _flash_taskbar(self):
        """Make the taskbar button glow when something finishes or fails.

        Only when the window is not the active one — flashing a window the
        user is already looking at is just noise. Qt maps alert() to Windows'
        FlashWindowEx, so this is the standard "needs attention" highlight
        rather than anything custom.
        """
        try:
            if not self.isActiveWindow():
                QApplication.alert(self, 3000)
        except Exception:
            pass                   # cosmetic only; never break completion

    def _show_welcome(self):
        from gui2.dialogs.welcome import WelcomeDialog
        WelcomeDialog(self, self.pair_token, on_open_settings=self._open_settings).exec()
        self._extras["welcomed"] = True
        self._save_settings()

    # ------------------------------------------------------------- settings/state
    def _load_state(self):
        import logging
        import time as _time
        _log = logging.getLogger("hyperfetch.gui")
        self._state_load_failed = False

        # A file that EXISTS but reads as empty is a failure, not an empty list.
        # utils.load_json returns its default on any OSError, and on Windows a
        # read can be briefly denied while another process swaps the file via
        # os.replace — so a transient lock looked exactly like "no downloads",
        # and the next save then wrote [] over the real data. Retry before
        # believing it.
        path = self._state_path

        def _read(p):
            """(rows, ok). Reads the raw text itself rather than asking whether
            the file 'exists' first: os.path.isfile/getsize are a snapshot, and
            the file is swapped by os.replace on every save, so a launch that
            races a save could see it vanish between the two calls (getsize
            would even raise).

            ok is False ONLY when the file could not be read or parsed. An empty
            list is a VALID state — it is what "delete everything" saves — and
            must never be mistaken for a failed read. It used to be: `[]` on disk
            was indistinguishable from a blocked read, so the recovery path below
            loaded the .bak, and because the backup is rotated from the CURRENT
            file on the very save that emptied it, the .bak held exactly the
            downloads the user had just deleted. They came back on every launch.
            """
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = f.read()
            except FileNotFoundError:
                return [], True          # first run: genuinely no list yet
            except (OSError, UnicodeError):
                return [], False         # exists but unreadable -> stay safe
            if not raw.strip():
                return [], False         # a saved empty queue is valid JSON: []
            try:
                data = json.loads(raw)
            except ValueError:
                return [], False         # present but unparsable -> a failure
            if not isinstance(data, list):
                return [], False         # wrong shape -> not "no downloads"
            return data, True

        def _set_aside(p):
            """Rename a list that opens but does not parse — and a .bak that is
            no better — out of the way, so the app can save again. Returns the
            new name, or None when the file cannot even be opened: locked or
            denied is not garbage, and then nothing is moved.

            Refusing to save was right for one launch. For every launch after
            it, it lost everything downloaded since: after a power cut zeroed
            the list and its backup on 8 September, the app came up empty and
            saved nothing for two weeks. The original is kept, not deleted.
            """
            try:
                with open(p, "rb") as f:
                    f.read(1)
            except OSError:
                return None
            stamp = _time.strftime("%Y%m%d-%H%M%S")
            kept = "%s.corrupt-%s" % (p, stamp)
            try:
                os.replace(p, kept)
            except OSError:
                return None
            bak = p + ".bak"
            if os.path.exists(bak) and not _read(bak)[1]:
                try:
                    os.replace(bak, "%s.corrupt-%s" % (bak, stamp))
                except OSError:
                    pass
            return kept

        recovered = False
        rows, ok = _read(path)
        if not ok:
            for _ in range(5):
                _time.sleep(0.2)
                rows, ok = _read(path)
                if ok:
                    _log.warning("download list read succeeded on retry — the "
                                 "first attempt was blocked (concurrent save?)")
                    break
            else:
                # Last resort: the rotated copy from the previous save. Better
                # to restore a slightly stale list than to show the user nothing.
                recovered = True
                backup = path + ".bak"
                rows, backup_ok = _read(backup)
                if backup_ok and os.path.isfile(backup):
                    _log.warning("recovered %d download(s) from %s.bak after the "
                                 "main list could not be read", len(rows), path)
                else:
                    kept = _set_aside(path)
                    if kept:
                        _log.error("the download list at %s could not be read, and "
                                   "neither could its backup — kept as %s, and a new "
                                   "list is started", path, kept)
                    else:
                        # Never overwrite what we could not read. Without this
                        # guard a single failed read becomes permanent data loss
                        # the moment anything triggers a save.
                        self._state_load_failed = True
                        _log.error("could not read the download list at %s (%d "
                                   "bytes on disk) — saving is disabled this session "
                                   "so the file is not overwritten", path,
                                   (os.path.getsize(path) if os.path.exists(path)
                                    else -1))
        # Restore lives in QueueManager so a headless server does the same
        # thing. The window only reports what happened.
        utils.leave_shared_temp(rows)          # the Store copy's, before any runs
        _restored, skipped = self.queue.restore(rows)
        self._held_rows = bool(self.queue.tasks)   # see _save_state
        # One line that says where the list came from and how much of it
        # survived. Without it, "the app opened with an empty list" and "the
        # user has no downloads" look identical — which is exactly what made a
        # failed restore impossible to tell apart from a fresh install.
        _log.info("restored %d/%d download(s) from %s",
                  len(rows) - skipped, len(rows), self._state_path)
        if skipped:
            _log.warning("%d download(s) in %s could not be restored",
                         skipped, self._state_path)
        # What a crash left behind in this installation's own temp folder,
        # once it is a day old - and nobody else's (utils.sweep_orphan_temps:
        # this used to remove every temp file the list did not name, another
        # HyperFetch's downloads among them).
        if recovered or skipped:
            return  # incomplete ownership information: keep resumable files
        for path in utils.sweep_orphan_temps({t.id for t in self.queue.tasks}):
            _log.info("removed a temp file no download owns: %s", os.path.basename(path))

    def _save_state(self):
        # Refuse to write when the list could not be READ this session: the
        # in-memory list is empty only because the load failed, and saving it
        # would destroy the real file. This is the difference between a display
        # glitch and permanent data loss.
        if getattr(self, "_state_load_failed", False):
            import logging
            logging.getLogger("hyperfetch.gui").warning(
                "skipping state save — the download list failed to load, so the "
                "file on disk is the only good copy")
            return
        # serialize per-task: one broken task must never freeze the whole state
        # file (a silently-failing save resurrects days-old statuses on restart)
        rows = []
        previous = None
        for t in self.queue.tasks:
            if t.status == T.CANCELLED:
                continue
            try:
                rows.append(t.to_dict())
            except Exception:
                import logging
                logging.getLogger("hyperfetch.gui").exception(
                    "state save: cannot serialize task %s", getattr(t, "id", "?"))
                if previous is None:
                    previous = {}
                    for path in (self._state_path, self._state_path + ".bak"):
                        saved = utils.load_json(path, [])
                        if isinstance(saved, list):
                            for row in saved:
                                if isinstance(row, dict) and isinstance(row.get("id"), str):
                                    previous.setdefault(row["id"], row)
                if t.id in previous:
                    rows.append(previous[t.id])     # its last saved row stays
                # Never saved: nothing on disk to keep. Skipped, and the rest
                # is saved - stopping the whole save here kept every other
                # download's progress off disk until a restart (2026-12-06).
        rows += self.queue.unreadable       # what restore could not read stays on disk
        if rows:
            self._held_rows = True          # emptied later, that is the user's doing
        # THE rule that breaks the empty-list loop, whatever caused it.
        #
        # Once downloads.json became "[]", every later launch read an empty list
        # and wrote "[]" straight back — and because the backup is rotated from
        # the CURRENT file, that empty list poisoned the .bak too, destroying the
        # only recovery copy. So: an empty list may never replace a non-empty
        # one on disk. Clearing the list is always the result of a user action
        # (Remove / Clear): those in the window set _allow_empty_save, and a
        # session that held downloads (_held_rows) emptied its own list - by
        # the command palette's Clear completed or the web page's Remove too,
        # which set nothing, and the list was back at the next start
        # (2026-11-02). Refused: a session that never held one.
        if (not rows and not getattr(self, "_allow_empty_save", False)
                and not getattr(self, "_held_rows", False)):
            try:
                with open(self._state_path, "r", encoding="utf-8") as f:
                    on_disk = json.loads(f.read() or "[]")
            except Exception:
                on_disk = []
            if on_disk:
                import logging
                logging.getLogger("hyperfetch.gui").error(
                    "refusing to save an empty download list over %d on disk — "
                    "this session restored nothing, which is a load failure, not "
                    "an empty queue", len(on_disk))
                return
        utils.save_json(self._state_path, rows, keep_backup=True)
        self._allow_empty_save = False      # one-shot permission

    def _say_proxy_hold(self):
        """Once, as the app starts: downloads are held because Settings' proxy
        is one their engine cannot use - torrents (torrent.proxy_refused),
        ordinary downloads and streams (utils.proxy_unusable). Only when the
        list has one to hold; its card says so too."""
        tor, plain = _torrent.proxy_refused(), utils.proxy_unusable()
        is_tor = lambda t: _torrent.is_torrent_task(t.url, t.filename)  # noqa: E731
        torrents = bool(tor) and any(is_tor(t) for t in self.queue.tasks)
        others = bool(plain) and any(
            t.status != T.COMPLETED and not is_tor(t) and not yt_dl.is_ytdlp_task(t)
            for t in self.queue.tasks)
        if torrents or others:
            what = ("Torrents and downloads" if torrents and others
                    else "Torrents" if torrents else "Downloads")
            self._toasts.show(
                "error", what + " are on hold",
                "Settings has a proxy HyperFetch cannot use (%s://…), so they are not "
                "started: they would fail or go around it. Set an http:// proxy under "
                "Settings → Network → Proxy Settings, or clear it."
                % utils.odd_proxy_scheme(), secs=15)

    def _save_web_changes(self):
        """What the web page changed - a rename, a remove, a limit, a pause -
        is saved now (api_server marks it). Nothing in the window did it, and
        _autosave_tick writes only while a download runs."""
        if getattr(self.queue, "changed_elsewhere", False):
            self.queue.changed_elsewhere = False    # first: one made meanwhile is kept
            self._save_state()

    def _autosave_tick(self):
        # flush only while something is in flight — an idle list changes via
        # user actions, and those already save. Or when a waiting video was
        # given its name: nobody did anything, and a list of paused videos
        # that lost its names would have every page read again at each start.
        named = self._names.named
        if named != self._names_saved or any(
                t.status in (T.DOWNLOADING, T.QUEUED) for t in self.queue.tasks):
            self._names_saved = named
            self._save_state()

    def _start_server(self):
        """Bring up the localhost server the extension talks to.

        Retries the bind rather than giving up on the first failure. Relaunching
        shortly after a close leaves the port held for a few seconds by the
        outgoing process's sockets, and a single attempt would lose the race —
        the app then ran with no server at all, so /pair was unreachable and
        auto-pairing silently never happened. That is the "sometimes the
        extension doesn't pair when I start from a terminal" symptom.
        """
        import logging
        _log = logging.getLogger("hyperfetch.gui")

        # Written by the serve thread below when it gives up, read by
        # refresh() on the GUI thread — declared before the thread starts so
        # there is nothing to race with.
        self._server_error = ""
        self._server_error_shown = False

        def serve():
            deadline = time.time() + 20
            attempt = 0
            last = None
            while time.time() < deadline:
                attempt += 1
                try:
                    run_server(self.queue, self.save_dir, PORT,
                               pending=self.pending, token=self.pair_token,
                               pair_requests=self.pair_requests)
                    return                      # only returns if it stops serving
                # SystemExit as well as OSError: werkzeug catches the bind error
                # itself and calls sys.exit(1), and SystemExit derives from
                # BaseException, not Exception — so `except OSError` never saw
                # the one failure this loop exists to ride out, and the thread
                # died on the first attempt without retrying or logging.
                except (OSError, SystemExit) as e:
                    last = e
                    if attempt == 1:
                        _log.warning("port %s busy (%s) — retrying while the "
                                     "previous instance releases it", PORT, e)
                    time.sleep(1.0)
            _log.error("local server could not start on port %s (%s) — the "
                       "browser extension and Browser Access cannot reach this "
                       "window", PORT, last)
            # Picked up by refresh() on the GUI thread; showing a toast from
            # here would be touching widgets from the wrong thread. Until this
            # existed the failure was silent — the window looked healthy and
            # only the phone knew anything was wrong.
            self._server_error = (
                "Another program is using port %s, so the browser extension "
                "and Browser Access cannot reach HyperFetch." % PORT)
        threading.Thread(target=serve, daemon=True).start()


        # No retention here. It exists for the users site's storage quotas,
        # which a desktop install does not have — this used to start a thread
        # that woke every 24 hours to sweep accounts that never existed, and
        # the import behind it dragged the whole users site into the build.

    # ------------------------------------------------------------- UI
    def _build_ui(self):
        made = set(self.children())          # what is here already is not the UI's
        self.setStyleSheet(palette.qss())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        outer.addLayout(root, 1)

        self.sidebar = Sidebar()
        self.sidebar.filterChanged.connect(self._set_filter)
        self.sidebar.newDownload.connect(self._new_download)
        self.sidebar.openSettings.connect(self._open_settings)
        self.sidebar.toggleCollapse.connect(self._toggle_sidebar)
        self.sidebar.manageQueues.connect(self._open_queues)
        self.sidebar.openHistory.connect(self._open_history)
        self.sidebar.updateClicked.connect(self._on_update_clicked)
        root.addWidget(self.sidebar)
        # animate min AND max together so the width is exact every frame (child
        # min-widths can't fight it) -> a smooth slide instead of a jumpy reflow
        self._anim_min = QPropertyAnimation(self.sidebar, b"minimumWidth")
        self._anim_max = QPropertyAnimation(self.sidebar, b"maximumWidth")
        self.sidebar_anim = QParallelAnimationGroup(self)
        for a in (self._anim_min, self._anim_max):
            a.setDuration(palette.motion(260))      # 0: Windows' Animation effects is off
            a.setEasingCurve(QEasingCurve.InOutCubic)
            self.sidebar_anim.addAnimation(a)
        self._sidebar_target = wide_width()
        self.sidebar_anim.finished.connect(self._on_sidebar_anim_done)

        main = QWidget()
        main.setObjectName("mainPane")
        mlay = QVBoxLayout(main)
        mlay.setContentsMargins(22, 18, 22, 14)
        mlay.setSpacing(14)

        # top bar
        top = QHBoxLayout()
        top.setSpacing(10)
        # (sidebar show/hide lives in the sidebar header — no duplicate here)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search downloads…")
        self.search.setAccessibleName("Search downloads")
        self.search.setToolTip("Search by name/URL, or filter with tokens:\n"
                               "status:downloading · category:video · size:>100mb\n"
                               "date:today · date:7d · ext:zip")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._on_search)
        if palette.FONT_SCALE >= 1.5:
            # large words (Font Size x Windows text size): the filters fill the
            # row, and the search box was squeezed to "Se..." - it goes above
            mlay.addWidget(self.search)
        else:
            top.addWidget(self.search, 1)

        # filter pills
        self.pills = {}
        self.pill_group = QButtonGroup(self)
        for i, label in enumerate(["All", "Active", "Paused", "Completed", "Failed"]):
            b = QPushButton(label)
            b.setObjectName("pill")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            if i == 0:
                b.setChecked(True)
            self.pill_group.addButton(b, i)
            self.pills[label] = b
            b.clicked.connect(lambda _=False, k=label: self._set_filter(k))
            top.addWidget(b)

        self.sort = QPushButton("Sort: Added (▼)")
        self.sort.setObjectName("pill")
        self.sort.setCursor(Qt.PointingHandCursor)
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self.sort)
        menu.setStyleSheet(f"QMenu {{ background: {palette.COLORS['surface']}; color: {palette.COLORS['text']}; border: 1px solid {palette.COLORS['border']}; }} QMenu::item:selected {{ background: {palette.COLORS['surface2']}; }}")
        for label in SORT_KEYS:
            action = menu.addAction(label)
            action.triggered.connect(lambda checked=False, k=label: self._on_sort_changed(k))
        self.sort.setMenu(menu)
        self._last_sort_idx = 0
        top.addWidget(self.sort)

        # Downloads other people queued through the web client are hidden by
        # default: this window is the machine owner's, and it should not fill
        # up with somebody else's transfers. One click when you want to look.
        self.web_toggle = QPushButton("Web")
        self.web_toggle.setObjectName("pill")
        self.web_toggle.setCheckable(True)
        self.web_toggle.setCursor(Qt.PointingHandCursor)
        self.web_toggle.setToolTip("Show downloads queued from the web client")
        self.web_toggle.setChecked(bool(self._extras.get("show_web_downloads", False)))
        self.web_toggle.toggled.connect(self._on_show_web)
        self.web_toggle.setVisible(False)      # only once such a download exists
        top.addWidget(self.web_toggle)
        
        self.del_btn = QPushButton("Delete")
        self.del_btn.setObjectName("delBtn")
        self.del_btn.setStyleSheet(f"color: {palette.COLORS['on_error']}; background: {palette.COLORS['error_fill']}; font-weight: 600; padding: 6px 16px; border-radius: 6px; border: none;")
        self.del_btn.setCursor(Qt.PointingHandCursor)
        self.del_btn.clicked.connect(self._del_selected)
        top.addWidget(self.del_btn)
        
        mlay.addLayout(top)

        self.list = DownloadList()
        self.list.action.connect(self._on_card_action)
        self.list.selectionChanged.connect(self._on_selection_changed)
        self.list.quickAction.connect(self._quick_action)
        self.list.blankClicked.connect(self._on_blank_clicked)
        mlay.addWidget(self.list, 1)

        root.addWidget(main, 1)

        # what this session moved, the version, a theme switch (asked 2026-10-29)
        self.status_bar = StatusBar()
        self.status_bar.themeClicked.connect(self._toggle_theme)
        outer.addWidget(self.status_bar)

        # details drawer overlays the right edge of the whole window
        self.drawer = DetailsDrawer(self)
        self.drawer.action.connect(self._on_card_action)
        self._toasts = ToastManager(self)

        # contextual bulk-action bar — a FLOATING overlay over the bottom of the
        # list (child of the window, not in the layout), so showing it never
        # reflows the rows: the item you clicked stays put.
        from gui2.action_bar import ActionBar
        self.action_bar = ActionBar(self)
        self.action_bar.hide()
        self.action_bar.openClicked.connect(self._bar_open)
        self.action_bar.folderClicked.connect(self._bar_folder)
        self.action_bar.pauseClicked.connect(lambda: self._bar_bulk(self.queue.pause_task))
        self.action_bar.resumeClicked.connect(lambda: self._bar_bulk(self.queue.resume_task))
        self.action_bar.forceClicked.connect(lambda: self._bar_bulk(self.queue.force_start))
        self.action_bar.removeClicked.connect(self._del_selected)
        self.action_bar.clearClicked.connect(lambda: self.list.clear_selection())
        self.action_bar.moveClicked.connect(self._bar_move_menu)
        self.drawer.installEventFilter(self)   # the bar moves aside for it: see eventFilter

        # drag-drop overlay (shown while a link hovers over the window)
        self._drag_overlay = QLabel("Drop a link to add", self)
        self._drag_overlay.setAlignment(Qt.AlignCenter)
        self._drag_overlay.setStyleSheet(
            f"background: rgba(124,92,255,0.12); color: {palette.COLORS['text']};"
            f"border: 2px dashed {palette.COLORS['accent']}; border-radius: 16px;"
            "font-size: 20px; font-weight: 700;")
        self._drag_overlay.hide()
        # The window's buttons take focus from Tab, not from a click: the focus
        # ring (palette) is the keyboard's, and a click leaves focus where it was.
        for b in self.findChildren(QAbstractButton):
            if b.focusPolicy() == Qt.StrongFocus:
                b.setFocusPolicy(Qt.TabFocus)
        # Start in the list (its keys: arrows, Space, Delete), not on the first
        # button - which, with the ring, the window opened showing as picked.
        self.list.setFocus()
        # what _reskin takes down and builds again (the layout goes on its own)
        self._ui_parts = [c for c in self.children()
                          if c not in made and not isinstance(c, QLayout)]

    def _on_show_web(self, on):
        self._extras["show_web_downloads"] = bool(on)
        self._save_settings()
        self.refresh()

    def _on_sort_changed(self, key):
        """Toggle ascending/descending when the same sort is clicked again."""
        idx = SORT_KEYS.index(key)
        
        if not hasattr(self, "_sort_asc"):
            self._sort_asc = False
            
        if idx == getattr(self, "_last_sort_idx", 0):
            self._sort_asc = not getattr(self, "_sort_asc", False)
        else:
            self._sort_asc = False
            self._last_sort_idx = idx
            
        arrow = "▲" if self._sort_asc else "▼"
        self.sort.setText(f"Sort: {key} ({arrow})")
        self.refresh()

    # ------------------------------------------------------------- filtering
    def _set_filter(self, key):
        self._filter = key
        self.sidebar.set_active(self._filter)
        self._sync_pills()
        self.refresh()

    def _sync_pills(self):
        """The status pill that says the filter, or none for a category: a
        filter set by the sidebar, the palette or a start with a saved one
        left "All" lit over a filtered list (B29)."""
        b = self.pills.get(self._filter)
        if b is not None:
            b.setChecked(True)
            return
        self.pill_group.setExclusive(False)       # an exclusive group keeps one lit
        for p in self.pills.values():
            p.setChecked(False)
        self.pill_group.setExclusive(True)

    def _on_search(self, text):
        self._search = text.strip().lower()
        self.refresh()

    def _status_bar_last(self):
        """Tab ends at the status bar. Qt puts a widget made later at the end of
        the Tab order, so the cards (made as they come) followed the status
        bar, and Tab went list -> theme button -> cards (2026-12-06)."""
        bar = getattr(self, "status_bar", None)
        if bar is None:
            return
        stops = [w for w in (bar.feedback, bar.theme_btn) if w is not None]
        prev = self.previousInFocusChain()          # the end of the window's Tab order
        if prev is stops[-1]:
            return
        for w in stops:
            QWidget.setTabOrder(prev, w)
            prev = w

    def _sl_map(self):
        """{task id: serial number} ranked by when each download was ADDED.

        Only unfinished downloads are numbered: a finished card shows no number,
        and counting it made 12 running ones read #20-#31. Numbering is
        computed over every unfinished task, not just the visible
        ones, and independently of the sort — a card's "#3" identifies it, so it
        must not change when the user re-sorts or filters the list. `added` is
        persisted, so the numbers survive a restart too; `seq` breaks ties for
        tasks stamped in the same instant. The queue starts waiting downloads
        in this same order (T.number_key)."""
        ordered = sorted((t for t in self.queue.tasks if t.status != T.COMPLETED), key=T.number_key)
        return {t.id: i for i, t in enumerate(ordered, 1)}

    def _visible_tasks(self):
        # Owner first, so the count on every other filter reflects what is
        # actually on screen rather than including hidden web downloads.
        owned = [t for t in self.queue.tasks if not (getattr(t, "owner", "") or "")]
        web = len(self.queue.tasks) - len(owned)
        show_web = False
        if hasattr(self, "web_toggle"):
            # The button only appears once there is something behind it.
            self.web_toggle.setVisible(web > 0)
            self.web_toggle.setText("Web (%d)" % web if web else "Web")
            show_web = self.web_toggle.isChecked()
        source = self.queue.tasks if show_web else owned

        tasks = [t for t in source if _in_filter(t, getattr(self, "_filter", "All"))]
                 
        if getattr(self, "_search", ""):
            from gui2 import search
            tasks = search.filter_tasks(tasks, self._search)

        idx = getattr(self, "_last_sort_idx", 0)
        asc = getattr(self, "_sort_asc", False)
        
        if idx == 1:   # Name
            tasks.sort(key=lambda t: t.filename.lower(), reverse=not asc)
        elif idx == 2: # Size
            tasks.sort(key=lambda t: t.total_size, reverse=not asc)
        elif idx == 3: # Progress
            tasks.sort(key=lambda t: t.percent, reverse=not asc)
        elif idx == 4: # Speed
            tasks.sort(key=lambda t: self._speed.get(t.id, (0,0,0.0))[2], reverse=not asc)
        elif idx in (5, 6): # Seeds, Peers
            now = time.time()
            tasks.sort(key=lambda t: _seeds_peers(t, now)[idx - 5], reverse=not asc)
        else:          # Added (default)
            tasks.sort(key=lambda t: getattr(t, "added", 0), reverse=not asc)
        return tasks

    # ------------------------------------------------------------- refresh loop
    def _guarded(self, fn):
        """Wrap a timer slot so a failure inside it cannot vanish.

        Every one of these is driven by a QTimer, and PySide6 prints an
        exception raised in a slot to stderr before carrying on with the next
        timeout. A frozen windowed build has no stderr and the crash handler
        does not see slot exceptions, so the slot simply stops doing its job
        with nothing anywhere to say so.

        That is not a theoretical worry here. `_autosave_tick` is what writes
        downloads.json; if it throws, the file silently stops tracking the
        queue, the app keeps running normally, and the next launch restores
        whatever was last written successfully — which reads, to the person
        using it, as old downloads coming back from the dead.
        """
        import logging

        def run():
            try:
                fn()
            except Exception as e:
                key = "%s:%s:%s" % (getattr(fn, "__name__", "?"), type(e).__name__, e)
                if key not in self._tick_errors:
                    self._tick_errors.add(key)
                    logging.getLogger("hyperfetch.gui").exception(
                        "the %s timer raised — it has stopped doing its work, "
                        "and for the autosave that means downloads.json is no "
                        "longer being written", getattr(fn, "__name__", "?"))
        return run

    def _tick(self):
        """Run refresh() and make a failure in it audible.

        PySide6 prints an exception raised inside a slot to stderr and carries
        on with the next timeout. A frozen windowed build has no stderr, and
        the crash handler does not see slot exceptions either — so a throw in
        here left no trace anywhere while the timer kept firing. Everything
        after the throw simply stopped happening, `_check_completions` (and so
        the history record for every finished download) among it, and the parts
        that run earlier kept updating so the window still looked alive.

        Logged once per distinct failure: at 500ms a repeating throw would
        otherwise write two lines a second for as long as the app is open.
        """
        try:
            self.refresh()
        except Exception as e:
            import logging
            key = "%s:%s" % (type(e).__name__, e)
            if key not in self._tick_errors:
                self._tick_errors.add(key)
                logging.getLogger("hyperfetch.gui").exception(
                    "the 500ms refresh raised — everything after the failure "
                    "in it is being skipped, including the completion check "
                    "that writes history")

    def refresh(self):
        self._drain_pending()
        self._finish_moves()
        self._plays_due()
        self._finish_mirror_checks()
        self._finish_deletes()
        self._save_web_changes()
        bar = getattr(self, "action_bar", None)
        if bar is not None and bar.isVisible():   # statuses change under a selection
            self._update_action_bar(self.list.selected_ids())
        self._keep_awake(self._extras.get("keep_awake", False)
                         and any(t.status == T.DOWNLOADING for t in self.queue.tasks))
        self._update_tick()
        self._ask_pairing()
        self._notify_added()
        self._notify_yields()
        if getattr(self, "_proxy_hold_due", False) and hasattr(self, "_toasts"):
            self._proxy_hold_due = False
            self._say_proxy_hold()
        if (self._server_error and not self._server_error_shown
                and hasattr(self, "_toasts")):
            self._server_error_shown = True
            self._toasts.show("error", "Local server not running",
                              self._server_error, secs=12)
        now = time.time()
        conns = 0
        peer_conns = 0
        seeds = 0
        any_torrent = False
        total_bps = 0.0
        for t in self.queue.tasks:
            last_dl, last_t, bps = self._speed.get(t.id, (t.downloaded, now, 0.0))
            if t.status == T.DOWNLOADING and now > last_t:
                inst = (t.downloaded - last_dl) / (now - last_t)
                bps = 0.7 * bps + 0.3 * max(0.0, inst) if bps else max(0.0, inst)
            elif t.status != T.DOWNLOADING:
                bps = 0.0
                self._spark.pop(t.id, None)        # reset trend when not running
            self._speed[t.id] = (t.downloaded, now, bps)
            if t.status == T.DOWNLOADING:
                hist = self._spark.setdefault(t.id, deque(maxlen=40))
                hist.append(bps)
                total_bps += bps
                if _torrent.is_torrent_task(t.url, t.filename):
                    any_torrent = True
                    # A seeding torrent's peers are people downloading FROM us,
                    # so they do not belong in a total that reads as "what this
                    # app is pulling from". The card still shows them per-row.
                    # (Seeding also flips the task to COMPLETED, so this is
                    # belt and braces — but the intent should not be implicit.)
                    if not getattr(t, "seeding", False):
                        peer_conns += getattr(t, "tor_conns", 0)
                        seeds += getattr(t, "tor_seeds", 0)
                else:
                    conns += getattr(t, "http_conns", 0)

        self._session.tick(self.queue.tasks)
        self.status_bar.set_totals(self._session.down, _torrent.sent_this_session())
        speeds = {tid: v[2] for tid, v in self._speed.items()}
        histories = {tid: list(dq) for tid, dq in self._spark.items()}
        self.list.set_tasks(self._visible_tasks(), speeds, histories, self._sl_map(),
                            listed=len(self.queue.tasks))
        self._status_bar_last()
        self.sidebar.set_counts(self._counts())
        # seeders only mean something when a torrent is running; an HTTP-only
        # list would just show a permanent 0 that explains nothing. Seeds /
        # Peers counts the torrents' connections only: an ordinary download's
        # were counted as peers ("2 / 11" for 2 seeds, 3 peers; 2026-11-03).
        if any_torrent:
            self.sidebar.set_stats(total_bps, peer_conns, seeds)
        else:
            self.sidebar.set_stats(total_bps, conns, None)
        self._update_live_title(total_bps)
        if getattr(self, "_active_settings_dlg", None):
            self._active_settings_dlg.update_live(total_bps, conns)
        if self.drawer.isVisible() and self.drawer._tid:
            dt = self.queue.get_task(self.drawer._tid)
            if dt:
                self.drawer.update_live(dt, speeds.get(dt.id, 0.0))
            else:
                self.drawer.close_drawer()
        self._check_completions()

    def _open_command_palette(self):
        from gui2.command_palette import CommandPalette
        sel = self._sel_tasks if hasattr(self, "_sel_tasks") else (lambda: [])

        def pause_all():
            # the waiting ones too: each pause freed a slot, and the next one
            # waiting started in it (2026-11-03)
            for t in self.queue.tasks:
                if t.status in (T.DOWNLOADING, T.QUEUED):
                    self.queue.pause_task(t)
            self._save_state(); self.refresh()

        def resume_all():
            for t in self.queue.tasks:
                if t.status in (T.PAUSED, T.ERROR):
                    self.queue.resume_task(t)
            self._save_state(); self.refresh()

        def clear_completed():
            for t in [x for x in self.queue.tasks if x.status == T.COMPLETED]:
                self.queue.remove_task(t)
            self._save_state(); self.refresh()

        actions = [
            ("New Download", "add url link", "plus", self._new_download),
            ("Pause all", "stop halt", "pause", pause_all),
            ("Resume all", "start continue", "play", resume_all),
            ("Clear completed", "remove finished done", "trash", clear_completed),
            ("Open Settings", "preferences config", "settings", self._open_settings),
            ("Manage Queues", "queue concurrency", "queue", self._open_queues),
            ("Download History", "stats past completed", "history", self._open_history),
            ("Filter: All", "show everything", "folder", lambda: self._set_filter("All")),
            ("Filter: Active", "downloading", "download", lambda: self._set_filter("Active")),
            ("Filter: Paused", "", "pause", lambda: self._set_filter("Paused")),
            ("Filter: Completed", "done finished", "check", lambda: self._set_filter("Completed")),
            ("Filter: Failed", "error", "alert", lambda: self._set_filter("Failed")),
        ]
        dlg = CommandPalette(self, actions)
        # center near the top of the window
        g = self.geometry()
        dlg.move(g.center().x() - dlg.width() // 2, g.top() + 90)
        dlg.exec()

    def _update_live_title(self, total_bps):
        """Surface aggregate speed + active count in the window title and tray
        tooltip, so progress is visible even when the window is in the background."""
        active = sum(1 for t in self.queue.tasks if t.status == T.DOWNLOADING)
        if active:
            title = f"↓ {human_speed(total_bps)}  ·  {active} active — HyperFetch"
        else:
            title = "HyperFetch"
        if title != getattr(self, "_title_cache", None):
            self.setWindowTitle(title)
            self._title_cache = title
        if getattr(self, "tray", None):
            self.tray.setToolTip(title)

    @staticmethod
    def _folder_category(path, limit=2000):
        """Category for a torrent payload folder, from its biggest file.

        Biggest rather than most-common: a release folder is full of small
        samples, subtitles and nfos, and it is the one large file that says what
        the download actually is.
        """
        best_name, best_size = "", -1
        seen = 0
        try:
            for base, _dirs, files in os.walk(path):
                for name in files:
                    seen += 1
                    if seen > limit:                  # pathological torrents
                        break
                    try:
                        size = os.path.getsize(os.path.join(base, name))
                    except OSError:
                        continue
                    if size > best_size:
                        best_name, best_size = name, size
                if seen > limit:
                    break
        except OSError:
            return "Other"
        return utils.category_for(best_name) if best_name else "Other"

    def _maybe_categorize(self, t):
        """Move a completed file that landed in a base folder into its category
        subfolder. Covers engines that only learn the real filename/extension
        during the download (yt-dlp media pages, extensionless URLs, single-file
        torrents) — add-time categorisation can't classify those, so we fix it
        up on completion. Multi-file torrents resolve save_path to a FOLDER,
        which the isfile guard below leaves in place; already-categorised files
        are skipped too.

        t.sort_base says who chose the folder. A folder: the app did, and the
        download belongs in that folder's category subfolder - Other when
        nobody can name its type. "": the user did, so it stays. None: a
        download from before this was recorded, filed the way it always was."""
        if not self._extras.get("categorize", True):
            return
        base = getattr(t, "sort_base", None)
        if base == "":
            return
        path = getattr(t, "save_path", "") or ""
        if getattr(t, "seeding", False):
            # aria2 still has the payload open to share it; moving the folder
            # now would break the seed and can fail outright on Windows
            return
        if os.path.isdir(path):
            # A multi-file torrent resolves to a FOLDER, which this used to skip
            # entirely — so torrents were never filed into category folders. The
            # folder has no extension of its own, so the biggest file inside
            # decides: a season pack is Video because the episodes are.
            cat = self._folder_category(path)
        elif os.path.isfile(path):
            cat = utils.category_for(t.filename)
        else:
            return
        cur_dir = os.path.dirname(path)
        if base:
            dest_dir = os.path.join(base, cat)
            if (os.path.normcase(os.path.abspath(cur_dir))
                    == os.path.normcase(os.path.abspath(dest_dir))):
                return                              # already where it belongs
        else:
            if cat == "Other":
                return
            if os.path.basename(cur_dir).lower() == cat.lower():
                return                              # already inside its category folder
            dest_dir = os.path.join(cur_dir, cat)
        try:
            os.makedirs(dest_dir, exist_ok=True)
            dest = utils.unique_path(dest_dir, os.path.basename(path))
            # A rename, and nothing else: it stays where it is if that fails.
            # shutil.move copied instead - on this thread, a player holding the
            # file - and for a folder then deleted the originals until it hit
            # the open one, the task left on what remained (2026-11-03).
            utils._take_name(path, dest)
            t.save_path = dest
            t.filename = os.path.basename(dest)
            self._save_state()
        except OSError:
            return
        # A download with no name to go by waits in Other and leaves it when
        # its real name is known. An Other emptied that way is litter in the
        # download folder. rmdir only ever takes an EMPTY folder, and only a
        # category folder directly under the one the app sorts into is tried.
        names = {c.lower() for c in utils.CATEGORIES} | {"other"}
        if (base and os.path.basename(cur_dir).lower() in names
                and os.path.normcase(os.path.abspath(os.path.dirname(cur_dir)))
                == os.path.normcase(os.path.abspath(base))):
            try:
                os.rmdir(cur_dir)
            except OSError:
                pass                                # still holds something

    def _counts(self):
        tasks = self.queue.tasks
        c = {"All": len(tasks)}
        listed = [utils.category_of(t) for t in tasks]     # once a task, not once a category
        for key in list(utils.CATEGORIES) + ["Other"]:
            c[key] = listed.count(key)
        c["Active"] = sum(1 for t in tasks if t.status in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED))
        c["Paused"] = sum(1 for t in tasks if t.status == T.PAUSED)
        c["Completed"] = sum(1 for t in tasks if t.status == T.COMPLETED)
        c["Failed"] = sum(1 for t in tasks if t.status in (T.ERROR, T.CANCELLED))
        return c

    def _check_completions(self):
        done = {t.id for t in self.queue.tasks if t.status == T.COMPLETED}
        errd = {t.id for t in self.queue.tasks if t.status in (T.ERROR, T.CANCELLED)}
        # What was announced, by when it finished: a torrent leaves Completed
        # for a recheck or a move and comes back with the same completed_at -
        # announced again, it popped up, went into history twice and armed
        # "Shut down when done" (2026-12-01). Restart clears completed_at.
        if getattr(self, "_announced", None) is None:
            self._announced = {}
        if self._completed_seen is None:           # seed on first tick; no popups on restore
            self._completed_seen, self._errored_seen = done, errd
            self._busy_seen = {t.id for t in self.queue.tasks
                               if t.status in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED)}
            self._announced = {t.id: t.completed_at for t in self.queue.tasks
                               if t.status == T.COMPLETED}
            return
        wc = self._extras.get("when_complete", "Show notification")
        fresh = set()
        for t in self.queue.tasks:
            if not t.completed_at:
                self._announced.pop(t.id, None)     # Restart, more files: a new finish
            if (t.status == T.COMPLETED and t.id not in self._completed_seen
                    and self._announced.get(t.id, -1) == t.completed_at):
                pass                                # back from a recheck or a move
            elif t.status == T.COMPLETED and t.id not in self._completed_seen:
                self._announced[t.id] = t.completed_at
                fresh.add(t.id)
                if getattr(t, "seeding", False):
                    self._unfiled.add(t.id)
                else:
                    self._maybe_categorize(t)  # re-home late-resolved files (yt-dlp etc.)
                if not self._is_update(t):
                    # as a browser marks a download - not the app's own update,
                    # checked against GitHub's SHA-256 (it would read "unknown
                    # publisher" at every install: HyperFetch is not signed)
                    if os.path.isdir(t.save_path or ""):
                        # a torrent's folder may hold thousands of files: not
                        # on the window's thread (a file is marked here, before
                        # "Open file" below can start it)
                        threading.Thread(target=utils.mark_from_internet,
                                         args=(t.save_path,), daemon=True).start()
                    else:
                        utils.mark_from_internet(t.save_path)
                try:
                    import history
                    history.record(t)
                except Exception:
                    # never let a history failure break the completion flow —
                    # but never hide it either: swallowing this silently meant a
                    # download could finish with nothing recorded and no clue why
                    import logging
                    logging.getLogger("hyperfetch.gui").exception(
                        "history.record failed for %s", getattr(t, "filename", "?"))
                if self._is_update(t):
                    # the app's own installer: checked and offered, in place of
                    # the usual "Download Complete"
                    self._update_finished(t)
                    continue
                if wc != "Do nothing":
                    self._toasts.show("success", "Download Complete", t.filename or "download")
                    self._flash_taskbar()
                    if self.tray and self.tray.isVisible():
                        self.tray.showMessage("Download Complete", t.filename or "download",
                                              QSystemTrayIcon.Information, 4000)
                if wc == "Open file" or self._extras.get("open_on_complete"):
                    if utils.runs_code(t.save_path):
                        # a program, a script, a shortcut: shown, never run
                        # by the app itself (utils.RUNS_CODE)
                        self._open_folder(t)
                    else:
                        self._open_file(t)
                elif wc == "Open folder":
                    self._open_folder(t)
                # One at a time: twenty files finishing one after another
                # opened twenty windows (2026-11-03). The rest are told by the
                # toast above while one is open.
                if (wc != "Do nothing" and not self._extras.get("skip_complete_popup")
                        and getattr(self, "_complete_dlg", None) is None):
                    dlg = CompleteDialog(self, t)
                    self._complete_dlg = dlg
                    dlg.viewInList.connect(lambda *_: self._set_filter("All"))
                    dlg.finished.connect(
                        lambda *_, d=dlg: self._remember_skip_complete(d))
                    dlg.finished.connect(lambda *_: setattr(self, "_complete_dlg", None))
                    # gone once closed: kept, each finished download left a
                    # hidden dialog under the window for the session (B44)
                    dlg.finished.connect(dlg.deleteLater)
                    dlg.show()
            elif t.status == T.ERROR and t.id not in self._errored_seen:
                if wc != "Do nothing":
                    self._toasts.show("error", "Download Failed",
                                      (plain_errors.plain(t.error) or t.filename or "")[:60])
                    self._flash_taskbar()
                    if self.tray and self.tray.isVisible():
                        self.tray.showMessage("Download Failed", t.filename or "download",
                                              QSystemTrayIcon.Critical, 4000)
        # A torrent that completed while seeding was skipped above, and its
        # completion is not news on any later tick — so without this it was
        # never filed at all. It goes the first tick after the seeding stops.
        for t in self.queue.tasks:
            if t.id in self._unfiled and not getattr(t, "seeding", False):
                self._unfiled.discard(t.id)
                if t.status == T.COMPLETED:
                    self._maybe_categorize(t)
        self._unfiled &= {t.id for t in self.queue.tasks}
        # Persist terminal transitions IMMEDIATELY. Saving only on user actions
        # left a window where a finished download was still "Downloading" on
        # disk — kill/crash the app there and it resurrected as Paused.
        if done != self._completed_seen or errd != self._errored_seen:
            self._save_state()
        # a failure ends a download too: armed only on a completion, an
        # overnight queue whose last download failed left the PC on (2026-11-02)
        # The app's own update is none of them: its finish put the countdown
        # over the "Update ready" question (2026-11-11).
        ours = {t.id for t in self.queue.tasks if self._is_update(t)}
        # one its engine stopped - Paused with no pause asked: "Torrent engine
        # stopped - Resume to continue" - has ended too, and the PC stayed on
        # all night after it (B31); a pause the user asked for has not
        was_busy = getattr(self, "_busy_seen", set())
        stopped = {t.id for t in self.queue.tasks
                   if t.status == T.PAUSED and not t.pause_requested and t.id in was_busy}
        self._busy_seen = {t.id for t in self.queue.tasks
                           if t.status in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED)}
        newly_ended = (bool(fresh - ours) or bool(errd - self._errored_seen - ours)
                       or bool(stopped - ours))
        self._completed_seen, self._errored_seen = done, errd
        if newly_ended and wc in ("Shut down PC", "Sleep"):
            self._maybe_power_off(wc)

    def _remember_skip_complete(self, dlg):
        """Honour "Don't show this again" on the completion popup, whichever
        button closed it — the checkbox is a preference, not a submission."""
        if getattr(dlg, "skip_next", None) is not None and dlg.skip_next.isChecked():
            self._extras["skip_complete_popup"] = True
            self._save_settings()

    def _maybe_power_off(self, wc):
        """Arm the shutdown countdown once the WHOLE queue is finished.

        Deliberately not per-download: the point is an overnight queue, and
        powering off after the first of forty files would be absurd. Paused
        tasks do not hold it back — the user parked those on purpose, and one
        forgotten pause would otherwise disable the feature permanently.
        """
        if getattr(self, "_power_dlg", None) is not None:
            return                                  # already counting down
        busy = (T.DOWNLOADING, T.QUEUED, T.SCHEDULED)
        # nor does the app's own update hold it back (_check_completions)
        if any(t.status in busy and not self._is_update(t) for t in self.queue.tasks):
            return
        from gui2.dialogs.shutdown import ShutdownDialog
        action = "Sleep" if wc == "Sleep" else "Shut down"
        dlg = ShutdownDialog(self, action=action)
        self._power_dlg = dlg
        dlg.finished.connect(lambda *_: setattr(self, "_power_dlg", None))
        dlg.finished.connect(dlg.deleteLater)            # gone once closed (B44)
        # raise it above a minimised/tray'd window — an invisible countdown is
        # exactly the thing this dialog exists to prevent
        self._show_from_tray()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _scrape_enabled(self):
        """The Settings -> Torrents switch, read on each of the scout's rounds.
        Off too while torrents are held for a proxy aria2 cannot use: the
        scrapes went straight from this address with each held torrent's
        infohash (B40)."""
        return bool(self._extras.get("scrape_trackers", True)) and not _torrent.proxy_refused()

    def _naming_enabled(self):
        """Settings -> Downloads -> "Name videos while they wait", read on each
        of the name scout's rounds."""
        return bool(self._extras.get("name_waiting_videos", True))

    def _notify_added(self):
        """Downloads added while you were not looking at HyperFetch get a Windows
        notification, one per burst (gui2/notify.py). Looking means any of its
        windows is active - the new card, or a dialog about it, is in front of you."""
        note = self._added_notifier.tick(
            self.queue.tasks, looking=QApplication.activeWindow() is not None,
            enabled=self._extras.get("notify_added", True))
        if note and self.tray and self.tray.isVisible():
            self.tray.showMessage(note[0], note[1], QSystemTrayIcon.Information, 4000)

    def _notify_yields(self):
        """A torrent gave its slot back - no peers, or no seeders while a live
        one waited - and what started in its place (gui2/notify.py). Said in
        the window and in Windows: done silently it looks like the list was
        reordered behind your back."""
        note = self._yield_notifier.tick(self.queue.tasks)
        if not note:
            return
        self._toasts.show("info", note[0], note[1])
        if self.tray and self.tray.isVisible():
            self.tray.showMessage(note[0], note[1], QSystemTrayIcon.Information, 5000)

    def _ask_pairing(self):
        """A Firefox install asking to pair: put the question, one at a time.
        The window comes forward for it - the person has just clicked in
        Firefox and is waiting on this, possibly with the window in the tray."""
        if self._pair_dlg is not None:
            return
        dlg = show_pair_question(self, self.pair_requests)
        if dlg is None:
            return
        self._pair_dlg = dlg
        dlg.finished.connect(lambda *_: setattr(self, "_pair_dlg", None))
        self._show_from_tray()
        dlg.raise_()
        dlg.activateWindow()

    def _drain_pending(self):
        if getattr(self, "_draining_pending", False):
            return
        self._draining_pending = True
        try:
            while self.pending:
                item = self.pending.popleft()
                if item.get("focus"):
                    # a second app launch asked us to come forward (single-instance)
                    self._show_from_tray()
                    continue
                url = item.get("url", "")
                if not url:
                    continue
                if item.get("opened"):
                    # opened from Explorer: one process a file, a second or
                    # two apart - gathered, so twenty are one add, not twenty
                    # New Download boxes (2026-12-01)
                    if getattr(self, "_opened", None) is None:
                        self._opened = []
                    self._opened.append(url)
                    self._opened_at = time.monotonic()
                    continue
                # ask=False for the web page: nobody may be at this PC to answer
                self._add_download(url, item.get("filename", ""), item.get("headers"), flash=True,
                                   ask=item.get("ask", True), hls_master=item.get("hls_master", ""),
                                   orig_url=item.get("orig_url", ""))
        finally:
            self._draining_pending = False
        if getattr(self, "_opened", None) and time.monotonic() - self._opened_at >= OPEN_GATHER:
            got, self._opened = self._opened, []
            self._add_many(got, flash=True)

    def _token_changed(self, tok):
        """Forget made a new pairing token: Settings and Welcome show this one."""
        self.pair_token = tok

    def _open_at_start(self, target):
        """The file or magnet the app was started with goes the way of the
        ones handed over after it: twenty .torrent files opened with the app
        closed - the first starts it - were one New Download box and a toast
        for nineteen (audit, 2026-12-01). One alone still gets the box."""
        self.pending.append({"url": target, "filename": "", "headers": {}, "opened": True})

    def _add_many(self, urls, flash=False):
        """Add what came together - .torrent files opened at once from
        Explorer, dropped on the window, picked in Open Torrent. One goes
        through New Download as ever; several go in as they are, with one
        toast. So does one that comes just after several: the last of twenty
        opened files can lag behind the rest."""
        urls = [u for u in urls if u]
        now = time.monotonic()
        if len(urls) == 1 and now - getattr(self, "_many_at", float("-inf")) > MANY_AFTER:
            self._add_download(urls[0], "", None, flash=flash)
            return
        if not urls:
            return
        self._many_at = now
        before = len(self.queue.tasks)
        for u in urls:
            DownloadAppV2._continue_add_download(self, self._quick_values(u, "", None), u, "", False)
        added = len(self.queue.tasks) - before   # one already listed says so itself
        if added:
            self._toasts.show("info", "Added", _display_name(urls[0], "") if len(urls) == 1
                              else "%d download%s" % (added, "s" * (added > 1)))

    # ------------------------------------------------------------- actions
    @staticmethod
    def _looks_like_url(s):
        s = (s or "").strip()
        low = s.lower()
        # a .torrent only as a file on this PC: a name in a sentence, or one
        # copied while renaming a file, is not a download
        return (low.startswith(("http://", "https://", "magnet:"))
                or (low.endswith(".torrent") and os.path.isfile(s)))

    def _open_queues(self):
        from gui2.dialogs.queues import QueueManagerDialog
        QueueManagerDialog(self, self.queue).exec()
        # Main's limit is Settings' "Concurrent Downloads" too: changed here
        # and not there, the next Settings save put the old one back
        self.max_concurrent = self.queue.queues["Main"].max_concurrent
        self._sync_concurrency()
        self._save_settings()        # persist queue list + concurrencies
        self.refresh()

    def _open_history(self):
        from gui2.dialogs.history import HistoryDialog
        HistoryDialog(self).exec()

    def _new_download(self):
        clip = QApplication.clipboard().text().strip()
        prefill = clip if self._looks_like_url(clip) else ""
        self._add_download(prefill, "", None, flash=False)

    def _quick_action(self, kind):
        """Empty-state quick buttons: new / paste / torrent / magnet."""
        if kind in ("new", "paste"):
            self._new_download()                 # New Download dialog (prefills clipboard URL)
        elif kind == "torrent":
            from PySide6.QtWidgets import QFileDialog
            fs, _ = QFileDialog.getOpenFileNames(self, "Open Torrent", self.save_dir,
                                                 "Torrent files (*.torrent)")
            self._add_many(fs)                   # one: New Download on its Torrent tab
        elif kind == "magnet":
            clip = QApplication.clipboard().text().strip()
            # use the clipboard magnet if present (opens on the Magnet tab), else
            # the normal dialog so the user can paste one
            self._add_download(clip if clip.lower().startswith("magnet:") else "", "", None)

    def _quick_values(self, url, suggested, headers):
        """The dialog's answers, without the dialog — for "Don't show this
        again". Mirrors its defaults exactly, so turning the prompt off changes
        how a download is added, never where it lands."""
        from yt_dl import is_ytdlp_url
        queues = list(self.queue.queues.keys()) or ["Main"]
        dq = self._extras.get("default_queue")
        return {
            "url": url,
            "save_dir": self.save_dir,
            "filename": "" if _torrent.is_torrent_task(url, suggested) else (suggested or ""),
            "category": "Auto",
            "queue": dq if dq in queues else queues[0],
            "priority": 0,
            "connections": self.segments,
            "start_now": bool(self._extras.get("auto_start", True)),
            "use_ytdlp": is_ytdlp_url(url),
            "yt_format": "",
            "headers": dict(headers or {}),
            "skip_dialog": True,
        }

    def _add_download(self, url, suggested, headers, flash=False, ask=True,
                      hls_master="", orig_url=""):
        """Add a download, through the New Download dialog unless the user has
        switched that off - or `ask` is False: the app's own update, which
        there is nothing to choose about (Settings -> About), and a link from
        the web page, which nobody at this PC may be there to answer.

        From the browser: `hls_master`, the playlist a stream's quality was
        picked from (hls.py), and `orig_url`, the link a download started at
        before it was sent to a signed one (kept as a second link)."""
        queues = list(self.queue.queues.keys()) or ["Main"]
        if url and (not ask or self._extras.get("skip_new_download_dialog")):
            v = self._quick_values(url, suggested, headers)
            before = len(self.queue.tasks)
            DownloadAppV2._continue_add_download(
                self, v, url, suggested, ask, hls_master, orig_url)
            # nothing was shown, so say something: an invisible add is
            # indistinguishable from a click that did not register - once it
            # is in: said first, a duplicate read "Added" too (B45)
            if len(self.queue.tasks) > before:
                self._toasts.show("info", "Added", _display_name(url, v["filename"]))
            return
        dlg = NewDownloadDialog(self if isinstance(self, QWidget) else None,
                                self.save_dir, queues, self.segments,
                                url=url, suggested=suggested, headers=headers,
                                categorize=self._extras.get("categorize", True))
        dq = self._extras.get("default_queue")      # Settings -> Downloads
        if dq and dq in queues:
            dlg.q.setCurrentText(dq)
        dlg.start_now.setChecked(bool(self._extras.get("auto_start", True)))
        if flash:
            dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            self.raise_(); self.activateWindow()
        dlg._add_ctx = (url, suggested, ask, hls_master, orig_url)
        dlg.setWindowModality(Qt.NonModal)
        if not hasattr(self, "_add_dialogs"):
            self._add_dialogs = []
        self._add_dialogs.append(dlg)
        dlg.finished.connect(self._on_new_download_finished)
        dlg.show()

    def _on_new_download_finished(self, result=0):
        dlgs = getattr(self, "_add_dialogs", None) or []
        sender = self.sender() if hasattr(self, "sender") else None
        dlg = sender if sender in dlgs else (dlgs[0] if dlgs else None)
        if dlg in dlgs:
            dlgs.remove(dlg)
        if dlg is None:
            return
        ctx = getattr(dlg, "_add_ctx", None)
        v = dlg.values() if result == QDialog.Accepted else None
        dlg.setParent(None)
        dlg.deleteLater()
        if v is None or not ctx:
            return
        if v.get("skip_dialog"):
            self._extras["skip_new_download_dialog"] = True
            self._save_settings()
        DownloadAppV2._continue_add_download(self, v, *ctx)

    def _continue_add_download(self, v, url, suggested, ask=True,
                               hls_master="", orig_url=""):
        if not v["url"]:
            return
        # One torrent is one download, however it comes - a magnet, a .torrent
        # file, a .torrent link: two tasks with one infohash are two
        # downloaders writing the same payload. So the second add stops here,
        # and the trackers it brings are offered to the first.
        # task_infohash, not the task's link: a .torrent's original file is
        # often deleted once it is added, and a link has no file at all until
        # it is fetched - the infohash saved on the task outlives both.
        torrent_data = None                # the .torrent's bytes, if there is one
        if _torrent.is_web_torrent(v["url"], v.get("filename", "")):
            torrent_data = self._fetch_torrent(v["url"], v["headers"])
            if torrent_data is None:
                return                     # could not be had; the toast said why
        elif _torrent.is_torrent(v["url"], v.get("filename", "")):
            try:
                with open(_torrent.local_torrent_path(v["url"]), "rb") as f:
                    torrent_data = f.read()
            except OSError:
                pass                       # the engine will say it is gone
        incoming_hash = (_torrent.infohash_of(torrent_data) if torrent_data
                         else _torrent.infohash_for(v["url"], v.get("filename", "")))
        if incoming_hash:
            existing_torrent = next(
                (x for x in self.queue.tasks
                 if _torrent.task_infohash(x) == incoming_hash
                 and x.status != T.CANCELLED), None)
            if existing_torrent:
                if not ask:                    # nobody to put the question to
                    self._toasts.show("info", "Already in the list", existing_torrent.filename)
                    return
                self._torrent_again(existing_torrent, v["url"], torrent_data)
                return
        # duplicate detection — same URL already in the list. A cancelled task is
        # not a duplicate: the user threw it away, and re-adding it is the normal
        # way to start over.
        def same(x):
            if utils.same_link(x.url, v["url"]):
                return True
            # A stream whose sound is a playlist of its own went to yt-dlp from
            # its master (hls._to_ytdlp): its link is the master now, and the
            # page's button sends one quality of it again (2026-11-04)
            # - that quality only, when the task kept which it was (item 7)
            return bool(hls_master and v["url"] == url and getattr(x, "use_ytdlp", False)
                        and utils.same_link(x.url, hls_master)
                        and (not getattr(x, "hls_variant", "")
                             or utils.same_link(x.hls_variant, v["url"])))

        existing = next((x for x in self.queue.tasks
                         if same(x) and x.status != T.CANCELLED), None)
        if existing and not ask:
            # the web page's add waited on this box at the PC (2026-11-03);
            # the one in the list is what was asked for
            self._toasts.show("info", "Already in the list", existing.filename)
            return
        create_args = (v, url, suggested, hls_master, orig_url, torrent_data, incoming_hash)
        if existing:
            box = QMessageBox(self if isinstance(self, QWidget) else None)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("Already added")
            box.setText(f"This URL is already in the list as “{existing.filename}”.")
            box.setInformativeText(f"It is currently {str(existing.status).lower()}.")
            show_btn = box.addButton("Show Existing", QMessageBox.AcceptRole)
            again_btn = box.addButton("Add Anyway", QMessageBox.DestructiveRole)
            box.addButton("Cancel", QMessageBox.RejectRole)
            box.setDefaultButton(show_btn)
            box._dup_ctx = ("url", existing, show_btn, again_btn, create_args)
            box.setWindowModality(Qt.NonModal)
            if not hasattr(self, "_dup_boxes"):
                self._dup_boxes = []
            self._dup_boxes.append(box)
            box.finished.connect(self._on_dup_box_finished)
            box.show()
            return
        DownloadAppV2._create_download_task(self, *create_args)

    def _create_download_task(self, v, url, suggested, hls_master, orig_url,
                              torrent_data, incoming_hash):
        # A folder typed in New Download that is not there yet is made below;
        # it was swapped for the default folder without a word (2026-11-03).
        # Only a full path: a relative one would land beside the app.
        base = v["save_dir"] if os.path.isabs(v["save_dir"] or "") else self.save_dir
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            # its drive is not there (unplugged, a network share that is
            # down): the download was lost - and one from the browser was
            # cancelled there already, the server having said "queued"
            fallback = utils.default_download_dir()
            self._toasts.show("error", "Download folder not available",
                              f"{base} cannot be reached; saving to {fallback}.", secs=10)
            base = fallback
        # The app's own copy of a .torrent, kept now: the original is often
        # deleted once it is added, and a link's is only what was fetched.
        kept = ""
        if torrent_data:
            incoming_hash, kept = _torrent.keep_torrent(torrent_data)
        # A name the user typed is a file's name, kept as typed. Not the one
        # the dialog filled in: that is a guess from the link or the
        # browser's, read as a link's name is - and a video's title says more.
        base_suggested = v.get("suggested", suggested)
        typed = ("" if v["filename"].strip() == (base_suggested or "").strip()
                 else utils.typed_filename(v["filename"]))
        filename = typed or utils.filename_from_url(v["url"], v["filename"] or base_suggested)
        # Category "Auto" with sorting on: the app files it by type under base,
        # a torrent by what its metadata says it holds - at once for a
        # .torrent, when the metadata arrives for a magnet. A category picked
        # by hand always wins, and is never moved afterwards.
        folder, sort_base = utils.place_download(
            base, kept or v["url"], filename, v["category"],
            self._extras.get("categorize", True))
        save_path = utils.unique_path(folder, filename)
        qname = v["queue"] if v["queue"] in self.queue.queues else "Main"
        t = T.DownloadTask(v["url"], save_path, filename=filename,
                           headers=v["headers"], priority=v["priority"],
                           queue_name=qname)
        t.sort_base = sort_base
        if incoming_hash:
            t.infohash = incoming_hash              # which torrent it is, for good
        t.use_ytdlp = v.get("use_ytdlp", False)     # route through yt-dlp engine
        t.yt_format = v.get("yt_format", "")        # chosen quality/format string
        if typed:                                   # a video's file keeps it, not its title
            t.name_chosen = yt_dl.stem(os.path.basename(save_path))
        if v["connections"] != self.segments:       # this download's, not every later one's
            t.connections = v["connections"]
        if v["url"] == url:                         # the browser's link, not one typed over it
            t.hls_master = hls_master
            if orig_url and orig_url != url and utils.is_signed(url):
                # The browser was sent on to a signed link, and those run out
                # (GitHub's within the hour): a paused one could not go on. The
                # link it started at signs a new one, so it is kept as a second
                # link, which takes over when the first is refused (downloader).
                t.mirrors = [orig_url]
                t.log_event("Kept the page's own link too (%s): the browser's is signed "
                            "and runs out" % (urllib.parse.urlsplit(orig_url).hostname or "?"))
        if v["start_now"]:
            self.queue.add_task(t)
        else:
            t.status = T.PAUSED
            self.queue.add_task(t, start=False)
        self._save_state()
        self.refresh()

    def _show_existing(self, task):
        """Bring a download in the list into view, its drawer open."""
        self._set_filter("All")
        self.list.set_selection({task.id})
        self.drawer.open_for(task)

    def _fetch_torrent(self, url, headers):
        """The .torrent behind a web link, as bytes - or None when it cannot
        be had, and a toast says why. Fetched on a thread, the window kept
        live meanwhile: a slow site must not freeze it."""
        import threading
        from PySide6.QtCore import QEventLoop
        got = {}

        def fetch():
            try:
                got["data"] = _torrent.fetch_torrent(url, headers)
            except _torrent.CannotStart as e:
                got["error"] = str(e)
            except Exception as e:             # never leave the loop waiting
                got["error"] = "Could not get the .torrent: %s" % e

        worker = threading.Thread(target=fetch, name="torrent-fetch", daemon=True)
        worker.start()
        loop = QEventLoop()
        tick = QTimer()
        tick.timeout.connect(lambda: worker.is_alive() or loop.quit())
        tick.start(50)
        if worker.is_alive():
            loop.exec()
        tick.stop()
        if "data" not in got:
            self._toasts.show("error", "Could not add the torrent",
                              got.get("error", "Could not get the .torrent"))
            return None
        return got["data"]

    def _torrent_again(self, existing, url, data):
        """The torrent `existing` is, added again (`url`; `data`: its .torrent's
        bytes, None for a magnet). Says so, and offers the trackers it brings
        that the one in the list does not have - nothing changes unless the
        user says. A private torrent takes none (BEP 27)."""
        brought = (_torrent.magnet_trackers(url) if _torrent.is_magnet(url)
                   else _torrent.trackers_in(data or b""))
        known = {tr.lower() for tr in _torrent.trackers_of(existing)}
        new = []
        for tr in brought:
            if tr.lower() not in known:
                known.add(tr.lower())
                new.append(tr)
        private = bool(new) and _torrent.is_private_task(existing)
        box = QMessageBox(self if isinstance(self, QWidget) else None)
        box.setWindowTitle("Torrent already added")
        box.setText(f"This torrent is already in the list as '{existing.filename}'.")
        load_btn = None
        if new and not private:
            box.setIcon(QMessageBox.Question)
            box.setInformativeText(
                f"The new {'magnet' if _torrent.is_magnet(url) else '.torrent'} has "
                f"{len(new)} tracker{'s' if len(new) != 1 else ''} the one in the "
                "list does not.")
            load_btn = box.addButton("Load Trackers", QMessageBox.AcceptRole)
        else:
            box.setIcon(QMessageBox.Information)
            box.setInformativeText(
                "It is a private torrent: it talks only to its own trackers."
                if private else "Its tracker list is already up to date.")
        show_btn = box.addButton("Show Existing", QMessageBox.ActionRole)
        box.addButton("Keep Existing" if load_btn else "OK", QMessageBox.RejectRole)
        box.setDefaultButton(load_btn or show_btn)
        box._dup_ctx = ("torrent", existing, new, load_btn, show_btn)
        box.setWindowModality(Qt.NonModal)
        if not hasattr(self, "_dup_boxes"):
            self._dup_boxes = []
        self._dup_boxes.append(box)
        box.finished.connect(self._on_dup_box_finished)
        box.show()

    def _finish_torrent_again(self, clicked, existing, new, load_btn, show_btn):
        if clicked is show_btn:
            self._show_existing(existing)
            return
        if load_btn is None or clicked is not load_btn:
            return
        # aria2 cannot be handed trackers for a download it already holds;
        # the engine adds the torrent again with them (torrent.add_trackers),
        # and the toast says when.
        added, now = _torrent.add_trackers(existing, new)
        if not added:
            return
        existing.log_event(f"Imported {len(added)} tracker(s)")
        self._save_state()
        self.refresh()
        self._toasts.show(
            "success", "Trackers imported",
            f"Added {len(added)} tracker(s) to {existing.filename}. "
            + ("Reconnecting to use them." if now
               else "They will be used the next time it starts."))

    def _on_dup_box_finished(self, *_):
        boxes = getattr(self, "_dup_boxes", None) or []
        sender = self.sender() if hasattr(self, "sender") else None
        box = sender if sender in boxes else (boxes[0] if boxes else None)
        if box in boxes:
            boxes.remove(box)
        if box is None:
            return
        ctx = getattr(box, "_dup_ctx", None)
        clicked = box.clickedButton()
        box.setParent(None)
        box.deleteLater()
        if not ctx:
            return
        if ctx[0] == "torrent":
            _, existing, new, load_btn, show_btn = ctx
            DownloadAppV2._finish_torrent_again(
                self, clicked, existing, new, load_btn, show_btn)
        elif ctx[0] == "url":
            _, existing, show_btn, again_btn, create_args = ctx
            if clicked is show_btn:
                self._show_existing(existing)
            elif clicked is again_btn:
                DownloadAppV2._create_download_task(self, *create_args)

    def _open_settings(self):
        cur_accent = palette.chosen_accent()     # not the colour painted (B35)
        dlg = SettingsDialogV2(
            self, save_dir=self.save_dir, max_concurrent=self.max_concurrent,
            segments=self.segments, verify_tls=self.verify_tls, pair_token=self.pair_token,
            theme=self.theme, accent=cur_accent, sched_en=self.scheduler_enabled,
            sched_start=self.scheduler_start, sched_stop=self.scheduler_stop,
            extras=getattr(self, "_extras", {}), pair_requests=self.pair_requests,
            queues=list(self.queue.queues.keys()), on_show_all=self._remember_show_all)
        self._active_settings_dlg = dlg
        res = dlg.exec()
        self._active_settings_dlg = None
        if res != QDialog.Accepted:
            return
        self._apply_settings(dlg.values())

    def _remember_show_all(self, on):
        """Settings' "Show all settings" switch, saved as it is flipped: kept
        only by Save Changes, a close with Reset brought it back off (asked
        2026-11-16). A bound method, not a closure (CLAUDE.md, Qt slots)."""
        self._extras["settings_show_all"] = bool(on)
        self._save_settings()

    def _position_action_bar(self):
        """Float the bulk-action bar near the bottom-centre of the list, clear of
        the details drawer when it's open. Pure overlay — never touches list layout."""
        bar = getattr(self, "action_bar", None)
        if not bar:
            return
        tl = self.list.mapTo(self, QPoint(0, 0))
        lw, lh = self.list.width(), self.list.height()
        right_inset = self.drawer.width() if (hasattr(self, "drawer") and self.drawer.isVisible()) else 0
        margin = 16
        avail = lw - right_inset - 2 * margin
        # words when they fit beside the drawer, icons when they do not
        bar.set_compact(False)
        if bar.sizeHint().width() > avail:
            bar.set_compact(True)
        bh = bar.sizeHint().height()
        # never narrower than the bar's real content (sizeHint) — a hardcoded
        # floor truncated button labels ("Resum…") when the sidebar + drawer
        # squeezed the list. May overhang the drawer inset on tiny windows;
        # readable beats clipped.
        bw = min(max(bar.sizeHint().width(), min(720, avail)), lw - 2 * margin)
        x = tl.x() + margin + max(0, (avail - bw) // 2)
        y = tl.y() + lh - bh - margin
        bar.setGeometry(x, y, bw, bh)
        bar.raise_()                    # over the drawer, should it still overhang

    def eventFilter(self, obj, e):
        # The bar is placed beside the details drawer: again as that opens,
        # closes or is resized - it stayed squeezed beside a closed one.
        if (obj is self.drawer and e.type() in (QEvent.Show, QEvent.Hide, QEvent.Resize)
                and self.action_bar.isVisible()):
            self._position_action_bar()
        return super().eventFilter(obj, e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "drawer"):
            self.drawer.reposition()
        if hasattr(self, "_toasts"):
            self._toasts.reposition()
        if getattr(self, "action_bar", None) and self.action_bar.isVisible():
            self._position_action_bar()
        if getattr(self, "_drag_overlay", None) and self._drag_overlay.isVisible():
            self._drag_overlay.setGeometry(self.rect().adjusted(40, 40, -40, -40))

    # ------------------------------------------------------------- window state
    def _restore_window(self):
        g = self._extras.get("geometry")
        if g:
            try:
                self.restoreGeometry(QByteArray.fromBase64(g.encode()))
            except Exception:
                pass
        lf = self._extras.get("last_filter")
        if lf:
            self._set_filter(lf)

    def _check_clipboard(self):
        if not self._extras.get("clipboard_monitor", False):
            return
        txt = QApplication.clipboard().text().strip()
        if txt and txt != self._clip_last and self._looks_like_url(txt):
            self._clip_last = txt
            if not any(utils.same_link(x.url, txt) for x in self.queue.tasks):
                self._toasts.show("info", "Link detected", "Use + New Download to add it.")

    # ------------------------------------------------------------- sidebar collapse
    def _toggle_sidebar(self):
        self._sidebar_collapsed = not self._sidebar_collapsed
        target = 72 if self._sidebar_collapsed else wide_width()
        self._sidebar_target = target
        # Collapsing: hide labels BEFORE shrinking so text never clips mid-slide.
        # Expanding: keep the rail look until the slide finishes (see _on_sidebar_anim_done),
        # otherwise labels pop in at narrow width and clip during the widen.
        if self._sidebar_collapsed:
            self.sidebar.set_collapsed(True)
        cur = self.sidebar.width()
        self.sidebar.setMinimumWidth(0)
        self.sidebar.setMaximumWidth(16777215)        # free both bounds before tween
        self.sidebar_anim.stop()
        for a in (self._anim_min, self._anim_max):
            a.setStartValue(cur)
            a.setEndValue(target)
        self.sidebar_anim.start()

    def _on_sidebar_anim_done(self):
        self.sidebar.setFixedWidth(self._sidebar_target)
        if not self._sidebar_collapsed:
            self.sidebar.set_collapsed(False)         # reveal labels only once fully wide

    # ------------------------------------------------------------- drag & drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasText() or e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_overlay.setGeometry(self.rect().adjusted(40, 40, -40, -40))
            self._drag_overlay.show()
            self._drag_overlay.raise_()

    def dragLeaveEvent(self, _e):
        self._drag_overlay.hide()

    def dropEvent(self, e):
        self._drag_overlay.hide()
        md = e.mimeData()
        # every file dropped, not the first: a file as its path, a link as
        # sent - toString() decodes %20 to a space, another link to the list
        urls = [u.toLocalFile() if u.isLocalFile() else u.toString(QUrl.FullyEncoded)
                for u in md.urls()]
        # of the files on this PC only torrents: an .mp4 dropped by mistake
        # became a download of a path, failing (audit, 2026-12-01)
        local = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        skipped = [p for p in local if not p.lower().endswith(".torrent")]
        urls = [u for u in urls if u not in skipped]
        if skipped:
            self._toasts.show("info", "Not added",
                              "Only .torrent files can be added from this PC")
        # text only when nothing else came: Qt fills a file drop's text with
        # the files' addresses, which left out above came back as one link
        if not md.urls() and md.hasText():
            # a selection of several links, one a line, is several links: as
            # one text it was a single address with a line break in it; and
            # of a sentence only its links - every word was a download
            urls = [w for w in map(_unwrapped, md.text().split())
                    if DownloadAppV2._looks_like_url(w)]
            if not urls:
                self._toasts.show("info", "Not added", "No link in the dropped text")
        self._add_many(urls)

    # ------------------------------------------------------------- window events
    def changeEvent(self, e):
        if e.type() == QEvent.WindowStateChange and self.isMinimized():
            if self.tray and self.tray.isVisible() and self._extras.get("minimize_tray", True):
                QTimer.singleShot(0, self.hide)
        elif e.type() == QEvent.WindowStateChange and getattr(self, "_whats_new_waiting", False):
            QTimer.singleShot(300, self._show_whats_new)      # restored
        elif e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._check_clipboard()
        super().changeEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_whats_new_waiting", False):        # opened from the tray
            QTimer.singleShot(300, self._show_whats_new)

    def closeEvent(self, e):
        # explicit Quit (tray menu) always exits
        if self._quit_requested:
            self._shutdown(e)
            return
        beh = self._extras.get("close_behavior", "Ask every time")
        have_tray = bool(self.tray and self.tray.isVisible())
        if beh == "Minimize to tray" and have_tray:
            e.ignore(); self.hide(); return
        if beh == "Exit" or not have_tray:
            self._shutdown(e); return

        # Ask: Minimize / Exit / Cancel (+ remember choice)
        from PySide6.QtWidgets import QCheckBox
        box = QMessageBox(self)
        box.setWindowTitle("Close HyperFetch")
        box.setIcon(QMessageBox.Question)
        box.setText("Minimize HyperFetch to the tray, or exit completely?")
        mini = box.addButton("Minimize to tray", QMessageBox.AcceptRole)
        quit_b = box.addButton("Exit", QMessageBox.DestructiveRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        remember = QCheckBox("Remember my choice")
        box.setCheckBox(remember)
        box.exec()
        clicked = box.clickedButton()
        if clicked is mini:
            if remember.isChecked():
                self._extras["close_behavior"] = "Minimize to tray"
                self._save_settings()
            e.ignore(); self.hide()
        elif clicked is quit_b:
            if remember.isChecked():
                self._extras["close_behavior"] = "Exit"
            self._shutdown(e)
        else:                                   # Cancel / dialog dismissed
            e.ignore()

    def _close_router_ports(self):
        """Close the router port mappings this run opened (upnp.unmap). Only
        Settings switching UPnP off did: one the router would only take with
        no end outlived the app for good, and the laptop on the same network
        was refused that port (B49). On a thread, waited for 3 s at most: a
        router that does not answer must not hold up quitting."""
        import sys
        up = sys.modules.get("upnp")         # imported only once UPnP was used
        if up is None or not getattr(up, "_held", None):
            return
        th = threading.Thread(target=up.unmap, name="upnp-close", daemon=True)
        th.start()
        th.join(3.0)

    def _session_ending(self):
        """Windows ends the session (logoff, shut down, restart): Qt sends
        aboutToQuit and the process is ended straight after, with no window
        closed - _shutdown never ran, so the list was as the 30 s autosave
        last wrote it, the window's place and filter not saved, and aria2
        ended with no chance to write its control files. A normal quit has
        done all of this in _shutdown already."""
        if getattr(self, "_shut_down", False):
            return
        self._shut_down = True
        self._save_state()
        self._extras["geometry"] = bytes(self.saveGeometry().toBase64().data()).decode()
        self._extras["last_filter"] = self._filter
        self._save_settings()
        try:
            import aria2d
            aria2d.DAEMON.shutdown(wait=0, force=False)
        except Exception:
            pass

    def _shutdown(self, e):
        # Vanish first, tidy up after. Everything below runs on the GUI thread —
        # pausing tasks, stopping the scheduler, telling the aria2 daemon to
        # close — and until it finishes the window just sits there looking
        # frozen. Hiding up front makes the click feel instant while the same
        # work still completes before the process exits.
        self._shut_down = True                  # _session_ending has nothing left to do
        self.hide()
        if self.tray:
            self.tray.hide()
        QApplication.processEvents()
        self._save_state()
        self._extras["geometry"] = bytes(self.saveGeometry().toBase64().data()).decode()
        self._extras["last_filter"] = self._filter
        self._save_settings()
        # graceful: pause active downloads, shutdown scheduler, wait for writes
        for t in self.queue.tasks:
            if t.status in (T.DOWNLOADING, T.QUEUED):
                t.request_pause()
        self._scout.stop()
        self._trackers.stop()
        self._names.stop()
        self.queue.shutdown()
        # stop the shared aria2 daemon we own. It outlives its parent if left
        # alone (it survives a killed parent), so an explicit shutdown is what
        # keeps it from holding the BitTorrent port after the app is gone.
        # force=False: hard-killing it here is what leaves payloads with no
        # .aria2 control file, which aria2 then refuses to resume.
        try:
            import aria2d
            aria2d.DAEMON.shutdown(wait=0, force=False)
        except Exception:
            pass
        self._close_router_ports()
        self.queue.wait_active(2.0)
        super().closeEvent(e)
        # End the application, not just the window. Qt quits by itself only
        # when the last *visible* window closes, and from the tray this window
        # is already hidden - so Quit there used to end nothing, and the
        # process stayed in Task Manager with no window and no tray icon.
        QApplication.quit()


def run_v2(open_targets=()):
    import sys
    app = QApplication.instance() or QApplication(sys.argv)
    from PySide6.QtGui import QFont
    app.setFont(QFont("Segoe UI", 10))
    win = DownloadAppV2()
    # Qt objects die on this thread only: the collector is taken off the
    # download, torrent and server threads and run from a timer here instead
    gc_guard.keep_on_gui_thread(win)
    # launch behavior (Settings -> General -> On application launch)
    launch = win._extras.get("launch", "Show main window")
    if open_targets:
        # a file open always surfaces the window: honouring "Start in tray"
        # here would make the app appear to vanish
        win.show(); win.raise_(); win.activateWindow()
    elif launch == "Start in tray" and win.tray and win.tray.isVisible():
        pass                                   # stay hidden in the tray
    elif launch == "Start minimized":
        win.showMinimized()
    else:
        win.show()
    # .torrent files / magnet: links passed on the command line: added as
    # those handed over later are (one: New Download; several: together)
    for t in open_targets:
        win._open_at_start(t)
    # a logoff, shut down or restart ends the process with no window closed
    app.aboutToQuit.connect(win._session_ending)
    return app.exec()


def _self_test_v2():
    """Headless smoke check: construct, tick once, exit 0."""
    import sys
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)
    win = DownloadAppV2()
    win.refresh()
    
    # Extended UI testing
    from gui2.dialogs.settings import SettingsDialogV2
    from gui2.dialogs.complete import CompleteDialog
    from gui2.palette import ACCENTS, COLORS
    import task as T
    
    cur_accent = next((k for k, v in ACCENTS.items() if v == COLORS["accent"]), "purple")
    s_dlg = SettingsDialogV2(
        win, save_dir=win.save_dir, max_concurrent=win.max_concurrent,
        segments=win.segments, verify_tls=win.verify_tls, pair_token=win.pair_token,
        theme=win.theme, accent=cur_accent, sched_en=win.scheduler_enabled,
        sched_start=win.scheduler_start, sched_stop=win.scheduler_stop,
        extras=getattr(win, "_extras", {}))
        
    dt = T.DownloadTask("http://test.com", "test.bin")
    c_dlg = CompleteDialog(win, dt)

    # YouTube's challenge solver is in the build (yt-dlp-ejs: its scripts are
    # data files) - without it a signed-in YouTube request gets no formats
    try:
        import yt_dlp_ejs.yt.solver as solver
        solver_ok = bool(solver.core() and solver.lib())
    except Exception:
        solver_ok = False
    if not solver_ok:
        print("selftest: YouTube's challenge solver (yt-dlp-ejs) is missing")
        return 1

    # the What's new window's text is in the build (2.8.8 and before had none)
    import updater
    version = utils.APP_VERSION
    if updater._parse_semver(version) > (2, 8, 8) and not whats_new.notes_for(version):
        print(f"selftest: notes/{version}.md is missing")
        return 1

    print(f"v2 selftest OK v{APP_VERSION}")
    return 0
