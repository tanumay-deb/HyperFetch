"""Keyboard shortcuts + multi-select bulk actions for the main window.

`ShortcutsMixin` wires Delete / Space / Return / Ctrl+A (scoped to the download
list) and the selection-aware behaviours they trigger.
"""
import os
import threading

from PySide6.QtCore import Qt

import task as T

_PENDING_LOCK = threading.Lock()


def _pending_path():
    import utils
    return os.path.join(utils.app_data_dir(), "pending_deletes.json")


def _path_stamp(path):
    """(size, mtime) of `path` on disk — for a folder, total size and its
    newest file's mtime — or None when `path` is not there."""
    try:
        if os.path.isdir(path):
            size = 0
            newest = None
            for root, _, files in os.walk(path):
                for fn in files:
                    st = os.stat(os.path.join(root, fn))
                    size += st.st_size
                    if newest is None or st.st_mtime > newest:
                        newest = st.st_mtime
            if newest is None:
                newest = os.stat(path).st_mtime
            return (size, newest)
        st = os.stat(path)
        return (st.st_size, st.st_mtime)
    except OSError:
        return None


def _entry_for(path):
    stamp = _path_stamp(path)
    if stamp is not None:
        return {"path": path, "size": stamp[0], "mtime": stamp[1]}
    return {"path": path}


def _note_pending(add=(), done=(), stamp=True):
    """The paths "Delete from disk" was asked for and has not dealt with
    yet, kept in app data with their size and modification time (B4). A
    delete waits for the download's engine to let go of its files; the app
    closed meanwhile left them on disk and said nothing (2026-11-11). The
    next start deals with what is listed (ShortcutsMixin._resume_deletes).
    `stamp=False` skips walking/statting on the caller's thread so the window
    does not freeze on large folders; `_delete_files` stamps them on its own
    thread first thing."""
    import utils
    done_set = set(done)
    add_list = list(add)
    add_set = set(add_list)
    with _PENDING_LOCK:
        raw = utils.load_json(_pending_path(), [])
        left = []
        for e in (raw if isinstance(raw, list) else []):
            p = e.get("path") if isinstance(e, dict) else (e if isinstance(e, str) else None)
            if not isinstance(p, str) or p in done_set or p in add_set:
                continue
            left.append(e if isinstance(e, dict) else {"path": p})
        for p in add_list:
            if isinstance(p, str) and not any(x.get("path") == p for x in left):
                left.append(_entry_for(p) if stamp else {"path": p})
        if left:
            utils.save_json(_pending_path(), left)
        else:
            try:
                os.remove(_pending_path())
            except OSError:
                pass


class ShortcutsMixin:
    def _setup_shortcuts(self):
        from PySide6.QtGui import QKeySequence, QShortcut
        self._list_shortcuts()
        # command palette — application-wide so it opens from anywhere
        sc_cmd = QShortcut(QKeySequence("Ctrl+K"), self)
        sc_cmd.activated.connect(self._open_command_palette)

    def _list_shortcuts(self):
        """The list's keys. They belong to the list, and go with it when the
        window is built again (_reskin)."""
        from PySide6.QtGui import QKeySequence, QShortcut
        for seq, fn in (("Delete", self._del_selected),
                        ("Space", self._space_selected),
                        ("Return", self._enter_selected)):
            sc = QShortcut(QKeySequence(seq), self.list)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

        sc_all = QShortcut(QKeySequence("Ctrl+A"), self.list)
        sc_all.setContext(Qt.WidgetWithChildrenShortcut)
        sc_all.activated.connect(self._select_all_cards)

    def _select_all_cards(self):
        if not hasattr(self, "list") or not hasattr(self.list, "_cards"):
            return
        for w in self.list._cards.values():
            if hasattr(w, "chk"):
                w.chk.setChecked(True)

    def _sel_tasks(self):
        return [x for x in (self.queue.get_task(i) for i in self.list.selected_ids()) if x]

    def _keyed(self):
        """(button, tasks) for a key of the list's: what the keyboard is on.
        The keys are shortcuts, and a shortcut fires before the focused
        widget sees the key: Delete with the focus ring on b.zip removed the
        selected a.zip, Space on b's checkbox paused a (B27). A box or button
        in the list takes Space and Return itself (button set); a card the
        ring is on is what the keys act on - all the selected when it is one
        of them, as before."""
        from PySide6.QtWidgets import QAbstractButton, QApplication
        from gui2.download_card import DownloadCardWidget
        w = QApplication.focusWidget()
        if w is None or not self.list.isAncestorOf(w):
            return None, self._sel_tasks()
        card = w
        while card is not None and not isinstance(card, DownloadCardWidget):
            card = card.parentWidget()
        button = w if isinstance(w, QAbstractButton) else None
        if card is None or card.task_id in self.list.selected_ids():
            return button, self._sel_tasks()
        t = self.queue.get_task(card.task_id)
        return button, [t] if t else []

    def _del_selected(self):
        self._delete_tasks(self._keyed()[1])

    def _delete_tasks(self, ts):
        """Confirm, then remove — the single entry point for deleting anything.

        Every route here has to ask first: the context menu's Remove used to
        call queue.remove_task straight, so it neither confirmed nor offered to
        delete the files, and the same word meant two different things
        depending on where you clicked it.
        """
        ts = [t for t in (ts or []) if t]
        if not ts or self._still_moving(ts):
            return

        finished = sum(1 for t in ts if t.status in (T.COMPLETED, T.ERROR, T.CANCELLED))
        downloading = len(ts) - finished

        from gui2.dialogs.delete import DeleteDialog
        dlg = DeleteDialog(finished=finished, downloading=downloading, parent=self)
        if not dlg.exec():
            return

        delete_disk = dlg.deleteDisk.isChecked()
        jobs = []
        for t in ts:
            # read first: an unfinished torrent's files are known by aria2's
            # control file, which the removal and cleanup below take away
            targets = self._payload_paths(t) if delete_disk else []
            self.queue.remove_task(t)
            # always clear the engine's leftovers (aria2 .aria2 control file
            # + our saved metadata) — they are useless once the task is gone
            try:
                import torrent as _tor
                if _tor.is_torrent_task(t.url, t.filename):
                    _tor.cleanup_artifacts(t)
            except Exception:
                pass
            if targets:
                jobs.append((t, targets))

        # the user asked for this, so an empty result is legitimate
        self._allow_empty_save = True
        self._save_state()
        self.refresh()
        if jobs:
            # A running download's files are still open: deleted once its
            # engine lets go, off this thread (it froze the window, 2026-11-04).
            # Record paths only here; _delete_files measures them on its thread.
            _note_pending(add=[p for _, paths in jobs for p in paths], stamp=False)
            threading.Thread(target=self._delete_files, args=(jobs,),
                             name="delete", daemon=True).start()

    def _resume_deletes(self):
        """As the app starts: delete what "Delete from disk" had not dealt
        with when it last closed (_note_pending), on a thread - but nothing a
        download in the list now points at, nor a path whose size or
        modification time has changed since the delete was asked (B4)."""
        def resume():
            import logging
            import utils
            raw = utils.load_json(_pending_path(), [])
            entries = []
            for e in (raw if isinstance(raw, list) else []):
                if isinstance(e, str):
                    entries.append({"path": e})
                elif isinstance(e, dict) and isinstance(e.get("path"), str):
                    entries.append(e)
            if not entries:
                return
            owned = set()
            for t in list(self.queue.tasks):
                for p in [getattr(t, "save_path", "") or ""] + self._payload_paths(t):
                    if p:
                        owned.add(os.path.normcase(os.path.abspath(p)))
            keep, drop, skipped = [], [], []
            log = logging.getLogger("hyperfetch.gui")
            for e in entries:
                p = e["path"]
                if os.path.normcase(os.path.abspath(p)) in owned:
                    drop.append(p)
                    continue
                if "size" in e and "mtime" in e:
                    now = _path_stamp(p)
                    if now is None:
                        drop.append(p)
                        continue
                    if now != (e["size"], e["mtime"]):
                        log.info("skipping pending delete of %s: file on disk "
                                 "changed since the delete was asked", p)
                        skipped.append((
                            os.path.basename(p) or p,
                            "it changed after you asked to delete it, so it was kept",
                        ))
                        drop.append(p)
                        continue
                elif os.path.lexists(p):
                    # noted, then closed before its size and time were: the
                    # file there may be another's now, and nothing can say
                    # (sweep 3, 2026-11-25)
                    log.info("skipping pending delete of %s: closed before it "
                             "could be checked", p)
                    skipped.append((
                        os.path.basename(p) or p,
                        "HyperFetch closed before it could check it, so it was kept",
                    ))
                    drop.append(p)
                    continue
                else:
                    drop.append(p)              # gone already
                    continue
                keep.append(p)
            if drop:
                _note_pending(done=drop)
            if skipped:
                self._deletes.append(skipped)
            if keep:
                self._delete_files([(None, keep)])

        threading.Thread(target=resume, name="delete", daemon=True).start()

    def _delete_files(self, jobs):
        """[(task, paths)] of downloads just removed: wait for each one's
        worker to end and, for a torrent, for aria2 to close its files and
        forget it (torrent._let_go), then delete. On a thread; what could not
        be deleted goes to _finish_deletes. A task of None: paths left from
        the last time the app ran (_resume_deletes), nothing to wait for."""
        import time
        import torrent as _tor
        to_stamp = [p for t, paths in jobs if t is not None for p in paths]
        if to_stamp:
            _note_pending(add=to_stamp)
        failed = []
        for t, targets in jobs:
            end = time.monotonic() + 60
            while t is not None and getattr(t, "_worker_alive", False) and time.monotonic() < end:
                time.sleep(0.2)
            if t is not None and _tor.is_torrent_task(t.url, t.filename):
                ih = _tor.task_infohash(t)
                if ih and any(x is not t and _tor.task_infohash(x) == ih
                              for x in list(self.queue.tasks)):
                    _note_pending(done=targets)
                    continue                # added again meanwhile: its files now
                try:
                    _tor._let_go(t)
                    _tor.cleanup_artifacts(t)   # aria2 writes its control file as it stops
                except Exception:
                    pass
            if t is not None:
                _note_pending(add=targets)
            for path in targets:
                err = self._remove_path(path, attempts=10, delay=0.5)
                if err:
                    failed.append((os.path.basename(path) or path, self._why_not_deleted(err)))
                _note_pending(done=[path])      # dealt with: gone, or said why not
        self._deletes.append(failed)

    @staticmethod
    def _why_not_deleted(err):
        """What to tell the user of a delete that failed. It always said
        "another program has them open" - also of a file Windows refused for
        want of permission, or one marked read-only (2026-11-11)."""
        win = getattr(err, "winerror", None)
        if win in (32, 33):                  # sharing / lock violation
            return "another program has them open"
        if win == 5 or (win is None and isinstance(err, PermissionError)):
            return "Windows refused: no permission, or they are read-only"
        return str(getattr(err, "strerror", "") or err)

    def _finish_deletes(self):
        """What delete threads could not delete, said on the window's thread."""
        while self._deletes:
            failed = self._deletes.popleft()
            if failed:
                # Never silent: "delete from disk" that quietly did nothing is
                # worse than an error, because the files are still taking up
                # space and the user believes they are gone.
                why = {}
                for name, reason in failed:          # by reason, in order
                    why.setdefault(reason, []).append(name)
                self._toasts.show(
                    "error", "Could not delete some files",
                    " ".join("%s%s — %s." % (", ".join(names[:3]),
                                             "…" if len(names) > 3 else "", reason)
                             for reason, names in why.items())
                    + " They are still on disk.")

    @staticmethod
    def _payload_paths(t):
        """Everything on disk that belongs to this download.

        save_path alone is not enough. For a torrent it stays at the
        placeholder the task was created with — literally
        "…\\Downloads\\download.bin" — until _resolve_save_path runs on
        COMPLETION. So for anything paused or unfinished it names a file that
        never existed, and "also delete from disk" quietly removed nothing while
        the real payload, a folder named after the torrent beside it, stayed put.

        The torrent's real entry is its filename, which the engine sets from the
        first non-[METADATA] file it sees.
        """
        import torrent as _tor
        import yt_dl
        tor = _tor.is_torrent_task(t.url, t.filename)
        if t.status != T.COMPLETED and not tor and not yt_dl.is_ytdlp_task(t):
            # an unfinished plain download has nothing at its save path - its
            # bytes are in a temp file, which remove_task takes - so what is
            # there is another file: one of the same name that finished first
            return []
        # An unfinished torrent's files have aria2's control file beside them
        # (<name>.aria2) until it finishes. One of its name without that is
        # somebody else's - the file aria2 refused to start over, say - and was
        # deleted with it (2026-11-01).
        # One that finished once (completed_at) points at its own files, also
        # while a Force Recheck or more ticked files queue it again.
        unproven = tor and t.status != T.COMPLETED and not t.completed_at

        def ours(p):
            return not unproven or os.path.isfile(p + ".aria2")

        out = []
        save = getattr(t, "save_path", "") or ""
        base = os.path.dirname(save) or "."
        if save and os.path.exists(save) and ours(save):
            out.append(save)

        name = (getattr(t, "filename", "") or "").strip()
        # "torrent" and "download" are the engine's own placeholders; joining
        # either would point at something that is not this download's payload
        # A torrent still being written in the unfinished-downloads folder is
        # there, not in its own folder (task.unfinished_in).
        work = getattr(t, "unfinished_in", "") or ""
        if work and name and name.lower() not in ("torrent", "download", "download.bin"):
            payload = os.path.join(work, name)
            real = os.path.abspath(payload)
            if (real.startswith(os.path.abspath(work) + os.sep) and os.path.exists(real)
                    and ours(payload) and real not in map(os.path.abspath, out)):
                out.append(payload)
        if name and name.lower() not in ("torrent", "download", "download.bin"):
            payload = os.path.join(base, name)
            real = os.path.abspath(payload)
            # never step outside the download folder, and never delete the
            # folder itself — one bad join here would take the lot
            if (os.path.abspath(base) != real
                    and real.startswith(os.path.abspath(base) + os.sep)
                    and os.path.exists(real) and ours(payload)
                    and real not in map(os.path.abspath, out)):
                out.append(payload)
        return out

    @staticmethod
    def _remove_path(path, attempts=5, delay=0.4):
        """Delete a file or a whole torrent folder, retrying briefly. None
        when it is gone, else the error that kept it.

        remove_task only ASKS the engine to stop; aria2 still has the files open
        for a moment after, and on Windows an open handle makes the delete fail
        outright. One attempt therefore left the payload on disk exactly when
        the user had just asked for it to go.
        """
        import shutil
        import time as _time
        for attempt in range(attempts):
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)         # not ignore_errors: we report
                else:
                    os.remove(path)
                return None
            except OSError as e:
                if not os.path.exists(path):
                    return None                 # something else got there first
                if attempt == attempts - 1:
                    return e                    # what stopped it, for the message
                _time.sleep(delay)

    def _space_selected(self):
        button, ts = self._keyed()
        if button is not None:
            button.click()                  # the box or button the keyboard is on
            return
        for t in ts:
            if t.status == T.DOWNLOADING:
                self.queue.pause_task(t)
            elif t.status in (T.PAUSED, T.ERROR, T.SCHEDULED):
                self.queue.resume_task(t)
        self._save_state(); self.refresh()

    def _enter_selected(self):
        button, ts = self._keyed()
        if button is not None:
            button.click()
            return
        if len(ts) == 1:
            t = ts[0]
            self._open_file(t) if t.status == T.COMPLETED else self.drawer.open_for(t)
