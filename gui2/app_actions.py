"""Task action handlers + the download-card context menu for the main window.

`ActionsMixin` turns UI signals (pause/resume/cancel/move/menu) into queue
calls. Mixed into `DownloadAppV2`; runs on the live window via `self`.
"""
import os
import threading
import urllib.parse

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu, QInputDialog, QLineEdit, QApplication

import task as T
import utils
import torrent as _torrent
import yt_dl
import hls
from gui.icons import themed_icon
from gui2 import palette
from gui2 import play

# How long Move to... waits for a download's worker to let go of its files
# before it gives up (a video can be finishing its merge).
MOVE_WAIT = 60


class ActionsMixin:
    def _targets(self, t):
        """The task plus the rest of the selection when acting on a selected
        card (so pause/resume/cancel apply to all selected)."""
        sel = self.list.selected_ids()
        if t.id in sel and len(sel) > 1:
            return [x for x in (self.queue.get_task(i) for i in sel) if x]
        return [t]

    def _on_card_action(self, action, task_id):
        t = self.queue.get_task(task_id)
        if not t:
            return
        if action == "pause":
            for x in self._targets(t):
                self.queue.pause_task(x)
        elif action == "resume":
            for x in self._targets(t):
                self.queue.resume_task(x)
        elif action == "start":                 # a waiting one's ▶: Start now
            for x in self._targets(t):
                self.queue.force_start(x)
        elif action == "cancel":
            for x in self._targets(t):
                self.queue.cancel_task(x)
        elif action == "open":
            self._open_file(t)
        elif action == "folder":
            self._open_folder(t)
        elif action.startswith("select_files:"):
            indices = action.split(":", 1)[1]
            self.queue.change_torrent_files(task_id, indices)
        elif action == "trackers_changed":
            # The drawer already updated the magnet URI; persist it below.
            pass
        elif action == "details":
            self.list.set_selection({t.id})
            self.drawer.open_for(t)
            return
        elif action == "delete":
            # drawer quick-action: same confirm dialog as the bulk bar, about
            # this download - not the list's selection, which keeps only ones
            # with a card: filtered out of view, the click did nothing (B30)
            self.list.set_selection({t.id})
            self._delete_tasks([t])
            if not self.queue.get_task(t.id):        # actually removed
                self.drawer.close_drawer()
            return
        elif action == "more":
            self._card_menu(t)
            return
        self._save_state()
        self.refresh()

    def _do(self, fn, t):
        # a user action may legitimately leave the list empty
        self._allow_empty_save = True
        fn(t); self._save_state(); self.refresh()

    def _bulk(self, ts, fn):
        self._allow_empty_save = True
        for x in ts:
            fn(x)
        self._save_state(); self.refresh()

    def _refresh_address(self, t):
        new_url, ok = QInputDialog.getText(self, "Refresh Address",
                                           "Enter the new download URL:",
                                           QLineEdit.Normal, t.url)
        if ok and new_url.strip() and new_url.strip() != t.url:
            t.url = new_url.strip()
            t.error = None
            self.queue.resume_task(t)
            self._save_state()
            self.refresh()

    def _add_mirror(self, t):
        """Another link to the same file: its parts are then fetched from both
        (downloader.check_mirror, Downloader._source_for). Checked on a thread -
        one request to each server - and the answer taken up in refresh()."""
        url, ok = QInputDialog.getText(
            self, "Add another link",
            "Another link to this same file. Its parts are then fetched "
            "from both servers at once:", QLineEdit.Normal, "")
        url = (url or "").strip()
        if not ok or not url:
            return
        self._toasts.show("info", "Checking the link", "Asking that server for the file's size…")

        def check():
            import downloader
            try:
                why = downloader.check_mirror(t, url)
            except Exception as e:          # never lose the answer to a crash
                why = f"Could not check it: {e}"
            self._mirror_checks.append((t, url, why))

        threading.Thread(target=check, daemon=True, name="check-mirror").start()

    def _finish_mirror_checks(self):
        """Links checked on their threads, taken up on the window's own thread."""
        import downloader
        while self._mirror_checks:
            t, url, why = self._mirror_checks.popleft()
            if why:
                self._toasts.show("error", "Link not added", why)
                continue
            old = list(getattr(t, "mirrors", None) or [])
            if url in old:          # the same link pasted twice while both were checked
                continue
            if not t.supports_range:
                self._toasts.show("error", "Link not added",
                                  "The first link's server sends the file only whole, "
                                  "so it cannot be shared between links.")
                continue
            t.mirrors = old + [url]
            host = urllib.parse.urlsplit(url).hostname or url
            if t.segments:
                one = len(t.segments) == 1
            elif t.total_size > 0:  # not started: as the engine will split it
                segs = downloader.connections_for(t.url, t.connections or self.queue.segments)
                one = downloader.parts_for(t.total_size, segs) == 1
            else:
                one = False
            if one:
                t.log_event(f"Added a link at {host}: kept for if the first link expires "
                            "(this download uses one connection)")
                self._toasts.show("success", "Link added",
                                  f"{host} takes over “{t.filename}” if its first link expires.")
            else:
                t.log_event(f"Added a link at {host}: parts now come from "
                            f"{len(t.mirrors) + 1} servers")
                self._toasts.show("success", "Link added",
                                  f"Parts of “{t.filename}” now also come from {host}.")
            self._save_state()

    def _rename_task(self, t):
        """Change the display name — and the file on disk when it's completed.
        In-flight tasks only retarget save_path: bytes live in the id-keyed
        .hfdownload temp, so finalize simply lands on the new name. A video
        is renamed while it waits (yt_dl.rename): yt-dlp names its file as it
        starts. The name stays the user's (DownloadTask.name_chosen), so a
        video's file is called that and not by its title.

        Not a torrent: its files keep the names the torrent gives them, and
        the engine finds them by those - renamed, a move left its bytes
        behind and a recheck fetched it all again (2026-11-01)."""
        import utils
        if _torrent.is_torrent_task(t.url, t.filename):
            self._toasts.show("info", "Not renamed", _torrent.NAMES_KEPT)
            return
        new, ok = QInputDialog.getText(self, "Rename", "New file name:",
                                       QLineEdit.Normal, t.filename)
        new = yt_dl.name_for(t, utils.safe_filename((new or "").strip()))
        if not ok or not new or new == t.filename:
            return
        d = os.path.dirname(t.save_path) or "."
        if t.status == T.COMPLETED and os.path.exists(t.save_path):
            dest = utils.unique_path(d, new)
            try:
                os.rename(t.save_path, dest)
            except OSError as e:
                self._toasts.show("error", "Rename failed", str(e))
                return
            t.save_path = dest
            t.filename = os.path.basename(dest)
            t.name_chosen = yt_dl.stem(t.filename)
        elif yt_dl.is_ytdlp_task(t):
            if not yt_dl.rename(self.queue, t, new):
                self._toasts.show("info", "Pause first",
                                  "Pause this video before renaming it — yt-dlp "
                                  "named the file it is writing as it started.")
                return
        else:
            t.save_path = utils.unique_path(d, new)
            t.filename = os.path.basename(t.save_path)
            t.name_chosen = yt_dl.stem(t.filename)
        t.log_event("Renamed")
        self._save_state()
        self.refresh()

    def _move_task_files(self, t):
        """Move a download to another folder.

        Completed or partially-downloaded files are moved on disk - on a
        thread, the card showing how far (utils.move_with_progress); the
        window took the whole copy on itself and froze for a move to another
        drive. An in-flight HTTP download only needs its destination
        retargeted: the bytes live in an id-keyed .hfdownload temp until
        finalize, so nothing has to move. An unfinished torrent is the
        exception - aria2 owns its --dir and cannot be repointed mid-download -
        so it is paused for the move, its bytes and control file go along
        (torrent.move_unfinished), and it goes on there if it was running.
        """
        import utils
        from PySide6.QtWidgets import QFileDialog

        if getattr(t, "moving", False):
            return
        cur = t.save_path or ""
        start_dir = os.path.dirname(cur) if cur else self.save_dir
        dest_dir = QFileDialog.getExistingDirectory(self, "Move download to…", start_dir)
        if not dest_dir or os.path.normpath(dest_dir) == os.path.normpath(start_dir):
            return

        name = os.path.basename(cur) or t.filename
        if _torrent.is_torrent_task(t.url, t.filename):
            # a torrent's files keep their names - its seeding finds them by
            # them - so no shortened name and no "(1)": a taken one is refused
            target = os.path.join(dest_dir, name)
            if t.status == T.COMPLETED and os.path.exists(target):
                self._toasts.show("error", "Move failed", f"“{name}” is already in {dest_dir}")
                return
        else:
            target = utils.unique_path(dest_dir, name)

        if _torrent.is_torrent_task(t.url, t.filename) and t.status != T.COMPLETED:
            running = t.status in (T.DOWNLOADING, T.QUEUED)
            if running:
                self.queue.pause_task(t)
            t.moving, t.move_done, t.move_total = True, 0, 0
            # save_path stays a stand-in until it finishes: just its folder
            self._move_on_thread(t, lambda: _torrent.move_unfinished(t, dest_dir),
                                 os.path.join(dest_dir, name), dest_dir, running,
                                 "the torrent did not stop")
            return

        # a video that runs, or has pieces on disk to carry; one waiting with
        # nothing written yet only changes its destination, below
        if yt_dl.is_ytdlp_task(t) and t.status != T.COMPLETED and (
                t.status == T.DOWNLOADING or getattr(t, "_worker_alive", False)
                or (getattr(t, "yt_named", False) and not getattr(t, "unfinished_in", "")
                    and yt_dl._left(t.save_path))):
            self._move_video(t, dest_dir, os.path.join(dest_dir, name))
            return

        # An unfinished plain download has nothing of its own at its save
        # path - its bytes are in a temp file - so what is there is another
        # download's, one of its name that finished first: it was moved, and
        # recorded as this one's (2026-11-03; _payload_paths has the same rule).
        own = t.status == T.COMPLETED or yt_dl.is_ytdlp_task(t)
        if own and cur and os.path.exists(cur):
            t.move_total = utils.tree_size(cur)
            t.move_done = 0
            t.moving = True                    # the card: "Moving…", Resume waits
            # A finished torrent that seeds has its files open in aria2, and
            # Windows will not move a folder with a file in it open: "Move
            # failed - [WinError 32]" (2026-12-01). Its run lets go first, and
            # it seeds again from the new folder (_finish_moves).
            held = _torrent.is_torrent_task(t.url, t.filename)
            seeding = held and getattr(t, "_worker_alive", False)
            if seeding:
                t.request_pause()

            def move():
                if held:
                    _torrent._let_go(t)         # closed and forgotten by aria2
                    t.status = T.COMPLETED      # its run's pause said Paused
                    # aria2 writes a control file as the seeding stops; it
                    # stayed in the old folder. It seeds again after a hash
                    # check, so it needs none.
                    try:
                        os.remove(cur + ".aria2")
                    except FileNotFoundError:
                        pass
                utils.move_with_progress(cur, target, utils.move_progress(t))

            self._move_on_thread(t, move, target, dest_dir, "seed" if seeding else False,
                                 "the torrent did not stop seeding")
            return
        # with an unfinished-downloads folder set the partial stays in it,
        # whatever the destination
        partial = utils.existing_temp_path(t) if not own and not utils.INCOMPLETE_DIR else ""
        if partial and not utils.same_drive(os.path.dirname(partial), dest_dir):
            running = t.status in (T.DOWNLOADING, T.QUEUED)
            if running:
                self.queue.pause_task(t)
            t.moving, t.move_done, t.move_total = True, 0, utils.tree_size(partial)

            def move_partial():
                src = utils.existing_temp_path(t) or partial
                t.move_total = utils.tree_size(src)
                new_temp = utils.temp_path_for(t, dest_dir)
                utils.move_with_progress(src, new_temp, utils.move_progress(t))
                utils.drop_empty_temp_home(src)
                t.temp_path = new_temp

            self._move_on_thread(t, move_partial, target, dest_dir, running,
                                 "the download did not stop")
            return
        # nothing on disk yet (queued/paused HTTP): just retarget the destination
        self._moved(t, target, dest_dir)
        self.refresh()

    def _move_video(self, t, dest_dir, target):
        """A video not finished: paused if it runs - its run fixes its folder
        as it starts, and a move under it was undone as it ended - what yt-dlp
        left of it carried along (yt_dl.move_left), then on again there."""
        running = t.status in (T.DOWNLOADING, T.QUEUED)
        if running:
            self.queue.pause_task(t)
        t.moving, t.move_done, t.move_total = True, 0, 0
        self._move_on_thread(t, lambda: yt_dl.move_left(t, dest_dir), target, dest_dir,
                             running, "the video did not stop")

    def _move_on_thread(self, t, work, target, dest_dir, resume, not_stopped):
        """Every Move to... that touches files: on a thread, once the download's
        worker has let go of them (up to MOVE_WAIT s - a video can be finishing
        its merge), and the outcome handed to _finish_moves, which resumes it
        (`resume`) wherever it is then. A worker still alive fails the move with
        `not_stopped`; any error is said, and it never stays "Moving…"."""
        import time

        def run():
            end = time.monotonic() + MOVE_WAIT
            while getattr(t, "_worker_alive", False) and time.monotonic() < end:
                time.sleep(0.2)
            try:
                if getattr(t, "_worker_alive", False):
                    raise RuntimeError(not_stopped)
                work()
                said = ""
            except Exception as e:
                said = str(e) or type(e).__name__
            self._moves.append((t, target, dest_dir, said, resume))

        threading.Thread(target=run, name="move", daemon=True).start()
        self.refresh()

    def _finish_moves(self):
        """Moves the threads finished, taken up on the window's own thread."""
        while self._moves:
            t, target, dest_dir, said, resume = self._moves.popleft()
            t.moving = False
            cancelled, t.move_cancel = bool(said and getattr(t, "move_cancel", False)), False
            if cancelled:                   # the copy is gone; it is where it was
                self._toasts.show("info", "Move cancelled", f"{t.filename} stays where it was")
            elif said:
                self._toasts.show("error", "Move failed", said)
            else:
                self._moved(t, target, dest_dir)
            if resume == "seed":
                # seeding before the move: again, from where its files are now.
                # aria2 dropped the control file as it finished, and takes
                # files on disk as done only after a hash check.
                t.force_recheck = True
                self.queue.run_again(t)
            elif resume:                    # paused for the move: on again, where it is
                self.queue.resume_task(t)

    def _moved(self, t, target, dest_dir):
        t.save_path = target
        # an unfinished torrent's name is its own; save_path is a stand-in
        if not _torrent.is_torrent_task(t.url, t.filename) or t.status == T.COMPLETED:
            t.filename = os.path.basename(target)
        # the user chose this folder: the app files it nowhere else from now
        # on. Left as it was, a video went back under Video when it was named
        # and a magnet when its metadata came.
        t.sort_base = ""
        t.log_event(f"Moved to {dest_dir}")
        self._save_state()
        self._toasts.show("success", "Moved", t.filename)

    def _still_moving(self, ts):
        """True, said in a toast, when Move to... is copying any of these: a
        run started then (Restart, Force Recheck) wrote into files the move
        would delete, and Delete left the moved copy behind (B28)."""
        moving = [t for t in ts if getattr(t, "moving", False)]
        if moving:
            self._toasts.show("info", "Moving",
                              "%s is being moved - wait, or Cancel move first"
                              % (moving[0].filename or "The download"))
        return bool(moving)

    def _restart_task(self, t):
        """Re-download from byte 0. Only offered on non-running tasks so we
        never race a live worker over the temp file."""
        if t.status in (T.DOWNLOADING, T.QUEUED):
            return
        if self._still_moving([t]):
            return
        t.reset_progress()
        self.queue.add_task(t)
        self._save_state()
        self.refresh()

    # video containers worth offering to play mid-download
    _VIDEO_EXTS = play.VIDEO_EXTS

    def _play_now(self, t):
        """Open an unfinished plain download in VLC: at once when its start
        is here, else switch it to in order and open it when it is
        (_plays_due, from refresh())."""
        if not play.vlc_path():
            self._toasts.show("error", "VLC not found",
                              "Install VLC to watch a download before it finishes.")
            return
        if play.needs_whole(t):
            self._toasts.show("info", "Plays once finished",
                              "This server sends the video in one piece, "
                              "and its index is at the end.")
            return
        if play.ready(t):
            self._open_in_vlc(utils.existing_temp_path(t))
            return
        if not t.in_order:
            t.in_order = True
            t.log_event("Download in order on (Play now)")
        self._play_waiting.add(t.id)
        if t.status == T.PAUSED:
            self.queue.resume_task(t)
        self._save_state()
        self._toasts.show("info", "Getting the start first",
                          "Opens in VLC when enough of it is here.")

    def _plays_due(self):
        """Open the videos Play now is waiting for once their start is here;
        a paused, failed or removed one is waited for no more."""
        for tid in list(self._play_waiting):
            t = self.queue.get_task(tid)
            if t is None or t.status in (T.PAUSED, T.ERROR, T.CANCELLED):
                self._play_waiting.discard(tid)
            elif t.status == T.COMPLETED:
                self._play_waiting.discard(tid)
                self._open_in_vlc(t.save_path)
            elif play.ready(t):
                self._play_waiting.discard(tid)
                self._open_in_vlc(utils.existing_temp_path(t))

    def _open_in_vlc(self, path):
        """play.launch, said in words when VLC will not start (gone since,
        or refused): from refresh(), the error ended that tick unseen."""
        try:
            play.launch(path)
        except OSError as e:
            self._toasts.show("error", "Could not open VLC", str(e)[:70])

    def _playable_file(self, t):
        """The biggest video file in this torrent that has bytes on disk.

        Biggest because a release's feature file is what someone wants to watch,
        not the sample or the trailer. Requires real progress: opening a
        preallocated but empty file just hands the player zeroes.
        """
        best, best_len = "", 0
        rows = getattr(t, "file_progress", None) or []
        for f in rows:
            path = f.get("path") or ""
            if os.path.splitext(path)[1].lower() not in self._VIDEO_EXTS:
                continue
            if int(f.get("completed") or 0) <= 0:
                continue
            if int(f.get("length") or 0) >= best_len and os.path.exists(path):
                best, best_len = path, int(f.get("length") or 0)
        if best:
            return best
        if rows:
            # The engine listed every file and none of them has data yet.
            # Falling through to the disk here would hand back a preallocated,
            # empty file — the exact thing the completed>0 check rejects.
            return ""
        # Legacy engine reports no per-file progress, so fall back to the disk.
        root = t.save_path or ""
        root = root if os.path.isdir(root) else os.path.dirname(root)
        if not os.path.isdir(root):
            return ""
        try:
            for base, _dirs, files in os.walk(root):
                for name in files:
                    if os.path.splitext(name)[1].lower() not in self._VIDEO_EXTS:
                        continue
                    p = os.path.join(base, name)
                    try:
                        size = os.path.getsize(p)
                    except OSError:
                        continue
                    if size > best_len:
                        best, best_len = p, size
        except OSError:
            return ""
        return best

    def _play_partial(self, t):
        """Open the part-downloaded video in the system player."""
        path = self._playable_file(t)
        if not path:
            self._toasts.show("info", "Nothing to preview yet",
                              "No video file has data on disk yet.")
            return
        if not getattr(utils, "TORRENT_PREVIEW", False):
            # Without head/tail priority the opening pieces may simply not be
            # there yet, so say why it might not play rather than letting the
            # player fail silently.
            self._toasts.show(
                "warning", "Preview not optimised",
                "Turn on Settings → Advanced → Preview while downloading so the "
                "start of each file is fetched first.")
        try:
            os.startfile(path)
        except OSError as e:
            self._toasts.show("error", "Could not open", str(e)[:70])

    def _recheck_torrent(self, t):
        """Re-hash a torrent's data against the .torrent's piece hashes.

        The point is to repair rather than restart: aria2 keeps every piece that
        verifies and re-fetches only the ones that do not, so a payload damaged
        by a bad disk or a half-written file costs minutes instead of the whole
        download again.
        """
        if self._still_moving([t]):
            return
        t.force_recheck = True
        t.error = ""
        t.log_event("Force recheck requested")
        self._toasts.show("info", "Rechecking",
                          f"Verifying {t.filename or 'torrent'} against its piece hashes…")
        # A run may still be alive whatever the status says: a SEEDING torrent
        # reads Completed, and has given its slot back, while its thread polls
        # on. The queue knows, stops that run first, and starts the recheck
        # when it has ended.
        self.queue.run_again(t)
        self._save_state()
        self.refresh()

    def _force_recheck(self, t):
        """Re-run SHA-256 verification on a completed file in the background;
        the drawer's Integrity section shows the result on the next tick."""
        if t.status != T.COMPLETED or not os.path.isfile(t.save_path or ""):
            return
        t.hash_status = ""
        t.sha256 = ""

        def work():
            from downloader import Downloader
            try:
                Downloader(t)._verify_hash(always_digest=True)
            except Exception:
                t.hash_status = "nohash"
        import threading
        threading.Thread(target=work, daemon=True).start()

    def _set_task_limit(self, t, bps):
        t.speed_limit = bps
        try:
            t._limiter.set_limit(bps)
        except Exception:
            pass
        self._save_state()

    def _move_task(self, t, where):
        self.queue.move(t, where); self.refresh()

    def _move_task_to_queue(self, t, name):
        self.queue.move_to_queue(t, name); self._save_state(); self.refresh()

    def _menu(self):
        m = QMenu(self)
        c = palette.COLORS
        m.setStyleSheet(
            f"QMenu{{background:{c['surface']};color:{c['text']};border:1px solid {c['border']};padding:4px;}}"
            f"QMenu::item{{padding:7px 16px;border-radius:6px;}}"
            f"QMenu::item:selected{{background:{c['surface2']};}}")
        return m

    def _card_menu(self, t):
        sel = self.list.selected_ids()
        # bulk menu when right-clicking inside a multi-selection
        ico = lambda n: themed_icon(n, "text")
        if t.id in sel and len(sel) > 1:
            ts = [x for x in (self.queue.get_task(i) for i in sel) if x]
            m = self._menu()
            m.addAction(ico("pause"), f"Pause {len(ts)} selected", lambda: self._bulk(ts, self.queue.pause_task))
            m.addAction(ico("play"), f"Resume {len(ts)} selected", lambda: self._bulk(ts, self.queue.resume_task))
            m.addSeparator()
            # through _delete_tasks, so it confirms and can delete the files —
            # calling queue.remove_task here did neither
            m.addAction(ico("trash"), f"Delete {len(ts)} selected…",
                        lambda: self._delete_tasks(ts))
            m.exec(self.cursor().pos())
            return

        m = self._build_card_menu(t)
        m.exec(self.cursor().pos())

    def _build_card_menu(self, t):
        """Assemble the context menu WITHOUT showing it.

        Split from _card_menu so it can be tested: exec() blocks on real input,
        so any test that opened the menu would hang, and the only way to cover
        it was to call the individual handlers instead. That is precisely how a
        NameError in one branch shipped — right-click raised before the menu
        appeared, and every handler test still passed.
        """
        ico = lambda n: themed_icon(n, "text")
        # Defined up here because the very first branch below needs it. It used
        # to be initialised further down, so adding the Play-preview branch
        # raised NameError and the context menu simply never opened.
        is_tor = _torrent.is_torrent_task(t.url, t.filename)

        m = self._menu()
        if t.status == T.COMPLETED:
            m.addAction(ico("open"), "Open File", lambda: self._open_file(t))
            m.addAction(ico("folder"), "Open Folder", lambda: self._open_folder(t))
            m.addSeparator()
        elif t.status == T.DOWNLOADING and is_tor and self._playable_file(t):
            # The point of head/tail piece priority: a video with its start
            # already fetched is watchable now. Without somewhere to click, that
            # setting only ever produced a differently-ordered download.
            m.addAction(ico("video"), "Play preview", lambda: self._play_partial(t))
            m.addAction(ico("folder"), "Open Folder", lambda: self._open_folder(t))
            m.addSeparator()
        elif t.status in (T.DOWNLOADING, T.PAUSED) and play.can_play(t):
            # a plain video: in order, opened in VLC as it comes
            m.addAction(ico("video"), "Play now", lambda: self._play_now(t))
            m.addAction(ico("folder"), "Open Folder", lambda: self._open_folder(t))
            m.addSeparator()
        if t.status in (T.DOWNLOADING, T.QUEUED):      # pause_task takes a waiting one too
            m.addAction(ico("pause"), "Pause", lambda: self._do(self.queue.pause_task, t))
        if t.status in (T.PAUSED, T.ERROR, T.SCHEDULED):
            m.addAction(ico("play"), "Resume", lambda: self._do(self.queue.resume_task, t))
            if t.status in (T.PAUSED, T.ERROR):
                m.addAction(ico("link"), "Refresh Address", lambda: self._refresh_address(t))
        if t.status in (T.QUEUED, T.PAUSED, T.SCHEDULED, T.ERROR):
            m.addAction(ico("force"), "Force Download", lambda: self._do(self.queue.force_start, t))
        if (t.status != T.COMPLETED and not is_tor and not yt_dl.is_ytdlp_task(t)
                and not hls.is_hls(t.url, t.filename)):
            m.addAction(ico("link"), "Add another link…", lambda: self._add_mirror(t))
        if t.status != T.COMPLETED:
            sl = m.addMenu("Set Speed Limit")
            for label, bps in (("Unlimited", 0), ("100 Kb/s", 100 * 1000 // 8),
                               ("500 Kb/s", 500 * 1000 // 8), ("1 Mb/s", 1000 * 1000 // 8),
                               ("5 Mb/s", 5 * 1000 * 1000 // 8)):
                sl.addAction(label, lambda b=bps: self._set_task_limit(t, b))
        if t.status == T.QUEUED:
            m.addSeparator()
            for ic_name, label, where in (("arrow-top", "Move to top", "top"), ("arrow-up", "Move up", "up"),
                                          ("arrow-down", "Move down", "down"), ("arrow-bottom", "Move to bottom", "bottom")):
                m.addAction(ico(ic_name), label, lambda w=where: self._move_task(t, w))
        if len(self.queue.queues) > 1:
            qm = m.addMenu("Move to Queue")
            for q in self.queue.queues.values():
                act = qm.addAction(q.name)
                if getattr(t, "queue_name", "Main") == q.name:
                    act.setEnabled(False)
                act.triggered.connect(lambda _=False, n=q.name: self._move_task_to_queue(t, n))
        m.addSeparator()
        if not is_tor:                  # a torrent's files keep its names (_rename_task)
            m.addAction(ico("document"), "Rename", lambda: self._rename_task(t))
        if getattr(t, "moving", False):
            # a copy to another drive can take minutes; it stops at the next
            # block, and what was copied is removed (utils.move_progress)
            m.addAction(ico("close"), "Cancel move", lambda: setattr(t, "move_cancel", True))
        else:
            m.addAction(ico("folder"), "Move to…", lambda: self._move_task_files(t))
        if t.status in (T.PAUSED, T.ERROR, T.CANCELLED, T.COMPLETED) and not is_tor:
            m.addAction(ico("history"), "Restart", lambda: self._restart_task(t))
        if t.status == T.COMPLETED and not is_tor:
            m.addAction(ico("check"), "Force Recheck", lambda: self._force_recheck(t))
        if is_tor and t.status in (T.COMPLETED, T.PAUSED, T.ERROR):
            m.addAction(ico("check"), "Force Recheck",
                        lambda: self._recheck_torrent(t))
        m.addSeparator()
        m.addAction(ico("info"), "Properties", lambda: (self.list.set_selection({t.id}), self.drawer.open_for(t)))
        m.addAction(ico("link"), "Copy URL", lambda: QApplication.clipboard().setText(t.url or ""))
        m.addAction(ico("trash"), "Delete…", lambda: self._delete_tasks([t]))
        return m

    def _on_selection_changed(self, ids):
        self._update_action_bar(ids)
        # when the details drawer is open, selecting another single card retargets it
        if self.drawer.isVisible() and len(ids) == 1:
            t = self.queue.get_task(next(iter(ids)))
            if t:
                self.drawer.retarget(t)

    def _update_action_bar(self, ids):
        """The bulk-action bar, for what the selection is NOW: it is called
        again on every refresh, as downloads start, finish and fail under it.
        Each state gets its own: running or waiting - Pause; paused or failed
        - Resume; not running - Start now; one finished file - Open; one of
        anything - its Folder. Remove and Clear always."""
        bar = getattr(self, "action_bar", None)
        if bar is None:
            return
        ts = [x for x in (self.queue.get_task(i) for i in ids) if x]
        if not ts:
            bar.hide()
            return
        st = {x.status for x in ts}
        bar.set_count(len(ts))
        bar.set_applicable(
            open_=(len(ts) == 1 and T.COMPLETED in st),
            folder=len(ts) == 1,
            pause=bool(st & {T.DOWNLOADING, T.QUEUED}),       # what pause_task takes
            resume=bool(st & {T.PAUSED, T.ERROR}),
            force=bool(st & {T.QUEUED, T.PAUSED, T.ERROR, T.SCHEDULED}),
            move=(len(self.queue.queues) > 1 and T.QUEUED in st),
        )
        self._position_action_bar()      # a button may have come or gone: its width with it
        if not bar.isVisible():
            bar.show(); bar.raise_()

    def _bar_folder(self):
        ts = [x for x in (self.queue.get_task(i) for i in self.list.selected_ids()) if x]
        if len(ts) == 1:
            self._open_folder(ts[0])

    def _bar_bulk(self, fn):
        ts = [x for x in (self.queue.get_task(i) for i in self.list.selected_ids()) if x]
        if ts:
            self._bulk(ts, fn)

    def _bar_open(self):
        ts = [x for x in (self.queue.get_task(i) for i in self.list.selected_ids()) if x]
        if len(ts) == 1 and ts[0].status == T.COMPLETED:
            self._open_file(ts[0])

    def _bar_move_menu(self):
        ts = [x for x in (self.queue.get_task(i) for i in self.list.selected_ids()) if x]
        if not ts or len(self.queue.queues) <= 1:
            return
        m = self._menu()
        for q in self.queue.queues.values():
            m.addAction(q.name, lambda n=q.name: self._bulk(ts, lambda x: self.queue.move_to_queue(x, n)))
        m.exec(self.action_bar.move_btn.mapToGlobal(self.action_bar.move_btn.rect().bottomLeft()))

    def mousePressEvent(self, e):
        # A press no widget took - the header row, the title, the margins -
        # comes up to the window: blank space, like the list's own empty space.
        # The drawer and the bar keep theirs.
        w = self.childAt(e.position().toPoint())
        own = [x for x in (getattr(self, "drawer", None), getattr(self, "action_bar", None)) if x]
        if e.button() == Qt.LeftButton and not any(
                w is not None and (x is w or x.isAncestorOf(w)) for x in own):
            self._on_blank_clicked()
        super().mousePressEvent(e)

    def _on_blank_clicked(self):
        # left-click on empty list space clears the selection and closes the drawer
        if self.drawer.isVisible():
            self.drawer.close_drawer()
        self.list.clear_selection()

    def _open_file(self, t):
        target = t.save_path
        if not os.path.exists(target):
            folder = os.path.dirname(t.save_path) or "."
            target = folder if (_torrent.is_torrent_task(t.url, t.filename) and os.path.isdir(folder)) else ""
        if not target:
            return
        try:
            os.startfile(target)
        except OSError:
            pass

    def _open_folder(self, t):
        path = os.path.normpath(t.save_path)
        try:
            if os.path.isdir(path):
                os.startfile(path)
            elif os.path.exists(path):
                import subprocess
                subprocess.Popen(["explorer", "/select,", path])
            else:
                os.startfile(os.path.dirname(path) or ".")
        except OSError:
            pass
