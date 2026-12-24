"""Priority download queue with bounded concurrency and a scheduler.

Shared by the GUI and the Flask API server so browser-triggered downloads show
up in the same list. Uses a Condition (no busy-spin) and tracks every task in
``self.tasks`` for the GUI to render.
"""
import time
import heapq
import swarm
import logging
import threading

import task as T
import utils
from downloader import Downloader
import torrent as _torrent

log = logging.getLogger("hyperfetch.queue")
_select_lock = threading.Lock()   # change_torrent_files: one select-file at a time (B32)



class Queue:
    def __init__(self, name, max_concurrent=3):
        self.name = name
        self.max_concurrent = max_concurrent
        self.active = 0

class QueueManager:
    def __init__(self, queues=None, segments=8):
        self._heap = []                  # ready-to-run tasks (priority ordered)
        self.tasks = []                  # every task ever added, for the GUI
        self.unreadable = []             # saved rows restore could not read, kept as they were
        self.changed_elsewhere = False   # the web page changed the list: the window saves it
        self.queues = {}
        for q in (queues or [{"name": "Main", "max_concurrent": 3}]):
            self.queues[q["name"]] = Queue(q["name"], q["max_concurrent"])
        self.active = 0
        self.segments = segments

        self.cond = threading.Condition()
        self._stop = False
        self._housekeeping_wake = threading.Event()

        threading.Thread(target=self._scheduler, daemon=True).start()

    # ------------------------------------------------------------- public
    def add_task(self, task: "T.DownloadTask", start=True):
        """Register a task. start=False keeps it listed but not scheduled
        (used for 'Download Later' and for state restored from disk)."""
        with self.cond:
            if task not in self.tasks:
                self.tasks.append(task)
            if start:
                task.status = T.QUEUED
                if getattr(task, "_worker_alive", False):
                    # One worker a task. The one it has is ending, or has been
                    # asked to (run_again), and queues the task as it goes.
                    task._run_again = True
                else:
                    self._push(task)
            self.cond.notify()
        return task

    def _push(self, task):
        """Put a task in the pending order at its place by number (the "#" on
        its card, T.number_key): a new one goes last, and one resumed or
        given back goes before the first waiting one with a higher number -
        it used to join the end (asked 2026-10-28). Moves made by hand keep
        their place. Call with the lock held."""
        if task in self._heap:
            return
        line = sorted(self._heap)
        mine = T.number_key(task)
        # after the last waiting one with a lower number: in a line moved by
        # hand the first higher number can be the one put at the top, and the
        # resumed one went in ahead of it and of lower numbers (B42)
        at = 1 + max((i for i, t in enumerate(line) if T.number_key(t) < mine), default=-1)
        line.insert(at, task)
        for rank, t in enumerate(line):
            t.priority = rank
        self._heap[:] = line                   # in order, so already a heap

    def restore(self, rows):
        """Load saved tasks and resume anything that was in flight.

        Lives here rather than in the window because a headless server has no
        window and would otherwise come back with every download paused and
        nobody watching. Returns (restored, skipped).

        `_auto_resume` is set by `DownloadTask.from_dict` for anything that was
        downloading when the app stopped. Whether it actually restarts is the
        owner's business: a site account's downloads wait for that person to
        press resume, because this machine should not silently resume work on
        behalf of somebody who is not here.
        """
        import task as T_
        restored = skipped = 0
        waiting = []
        for d in rows or []:
            try:
                t = T_.DownloadTask.from_dict(d)
            except (KeyError, TypeError, ValueError, AttributeError):
                # written back as it was (the window's _save_state): dropped,
                # the next two saves took it out of the list and its backup
                self.unreadable.append(d)
                skipped += 1
                continue
            local = not (getattr(t, "owner", "") or "")
            self.add_task(t, start=False)
            restored += 1
            if getattr(t, "_auto_resume", False) and local:
                self.force_start(t)
            elif t.status == T_.QUEUED and local:
                waiting.append(t)
        # One waiting for a slot waits in line again. It came back listed as
        # Queued and never started (2026-11-02) - and Resume passes over one
        # that reads Queued. In line once the ones that were running have their
        # slots: put in as it was read, one earlier in the list started first
        # and those were started on top of it, past the limit (2026-11-03).
        for t in waiting:
            self.add_task(t)
        if skipped:
            log.warning("%d saved download(s) could not be restored", skipped)
        log.info("restored %d download(s), %d skipped", restored, skipped)
        return restored, skipped

    def start_housekeeping(self, save_dir, interval=24 * 60 * 60, delay=30,
                           sweep=None):
        """Run `sweep(self, save_dir)` on a plain thread, forever.

        A QTimer only ticks while a Qt event loop is running, so retention was
        a promise only the desktop app could keep. `delay` matters as much as
        `interval`: a machine that is only on for an hour a day would otherwise
        never reach the first sweep.

        The sweeper is passed in rather than imported here, which is what keeps
        the users site out of the desktop. This used to do `import site_limits`
        inside the loop; PyInstaller follows a nested import perfectly well, so
        the desktop build shipped the whole users site — accounts, quotas,
        audit — while its spec said nothing about them and its test only read
        the spec.

        Returns None without starting anything when there is no sweeper, which
        is the desktop case: no site accounts, nothing to retain, and no reason
        to wake a thread every 24 hours to discover that.
        """
        if sweep is None:
            return None

        def loop():
            first = True
            while not self._stop:
                self._housekeeping_wake.wait(delay if first else interval)
                if self._stop:
                    return
                first = False
                try:
                    sweep(self, save_dir)
                except Exception:
                    log.exception("retention sweep failed")

        t = threading.Thread(target=loop, name="hyperfetch-retention", daemon=True)
        t.start()
        return t

    def move(self, task, where):
        """Reorder a QUEUED task within the pending order.

        ``where`` is ``'top'`` | ``'up'`` | ``'down'`` | ``'bottom'``. Only
        affects tasks still waiting in the heap for a free slot; running,
        paused and finished tasks are untouched.
        """
        with self.cond:
            if task not in self._heap:
                return
            ordered = sorted(self._heap)          # current queue order
            i = ordered.index(task)
            n = len(ordered)
            j = {"top": 0, "bottom": n - 1,
                 "up": max(0, i - 1), "down": min(n - 1, i + 1)}.get(where, i)
            if j == i:
                return
            ordered.insert(j, ordered.pop(i))
            for rank, t in enumerate(ordered):    # 0..n-1 → new add appends after
                t.priority = rank
            heapq.heapify(self._heap)
            
            # Sync `self.tasks` so the visual order in the GUI updates
            queued_indices = [idx for idx, t in enumerate(self.tasks) if t in ordered]
            for idx, t in zip(queued_indices, ordered):
                self.tasks[idx] = t
                
            self.cond.notify()

    def get_task(self, task_id):
        """Look a task up by its id (used by the context menu)."""
        return next((t for t in self.tasks if t.id == task_id), None)

    def resume_task(self, task: "T.DownloadTask"):
        """Re-queue a paused/errored task; keeps its segments to resume from disk."""
        if getattr(task, "moving", False):
            return                          # its files are on their way elsewhere
        # A stalled torrent sits in QUEUED waiting out its backoff. An explicit
        # Resume is the user overruling that, so drop the delay and let it run
        # now — otherwise the click looks like it did nothing.
        if float(getattr(task, "retry_after", 0) or 0) > time.time():
            task.retry_after = 0.0
            task.stall_count = 0
            with self.cond:
                self.cond.notify_all()
            if task.status == T.QUEUED:
                return                      # already in the heap, now eligible
        if task.status in (T.DOWNLOADING, T.QUEUED, T.COMPLETED):
            return
        task.clear_pause()
        self.add_task(task)

    def run_again(self, task: "T.DownloadTask"):
        """Run a task once more from where it stands, whatever state it is in:
        Force Recheck on a torrent.

        A torrent that is seeding reads Completed and has handed its download
        slot back, yet its worker is still polling aria2. Started again beside
        that worker, the new run took the torrent away from it, and the old
        one wrote "Paused - Torrent engine restarted" over a recheck that was
        going fine (tests/test_one_worker_per_task.py has the whole timeline).
        So a live worker is asked to stop, and the task is queued when it has.
        """
        with self.cond:
            if task in self._heap:
                return                      # already waiting for its turn
            task.retry_after = 0.0          # asked for by hand: no backoff
            if getattr(task, "_worker_alive", False):
                task.request_pause()        # cleared again when it has stopped
            else:
                task.clear_pause()
            self.add_task(task)

    def while_waiting(self, task, change):
        """Make a change to a task only while it waits - queued, paused or
        scheduled, and no worker has it. True when `change()` was called.

        With the lock held, so the scheduler cannot start the task half-way
        through. A worker notes where its file goes as it starts; a name or
        folder written just after would point somewhere else than the file
        (yt_dl.NameScout names waiting videos through this). `change` must
        be quick: everything that needs the lock waits for it.
        """
        with self.cond:
            if (task not in self.tasks or getattr(task, "_worker_alive", False)
                    or task.status not in (T.QUEUED, T.PAUSED, T.SCHEDULED)):
                return False
            change()
            return True

    def pause_task(self, task: "T.DownloadTask"):
        with self.cond:
            if task.status in (T.DOWNLOADING, T.QUEUED):
                task.request_pause()
                task._run_again = False     # a worker that is ending leaves it be
                self._drop_from_heap(task)
                if task.status == T.QUEUED:
                    task.status = T.PAUSED

    def cancel_task(self, task: "T.DownloadTask"):
        task.request_cancel()
        task._run_again = False
        self._drop_from_heap(task)
        if task.status in (T.QUEUED, T.PAUSED, T.DOWNLOADING):
            task.status = T.CANCELLED
        if not getattr(task, "_worker_alive", False):
            # nobody is running to take its partial along (a running worker
            # does): one beside the destination is not swept as a leftover
            utils.remove_temp(getattr(task, "temp_path", ""))
            if task.status != T.COMPLETED:
                if self._is_torrent(task):
                    _torrent.cleanup_artifacts(task)
                import yt_dl                # a video's partial is yt-dlp's own
                yt_dl.discard_left(task, tries=1)

    def remove_task(self, task: "T.DownloadTask"):
        self.cancel_task(task)
        with self.cond:
            if task in self.tasks:
                self.tasks.remove(task)
            self.cond.notify_all()

    def force_start(self, task: "T.DownloadTask"):
        """Force start a task immediately, bypassing concurrency limits."""
        with self.cond:
            if (task.status in (T.DOWNLOADING, T.COMPLETED, T.CANCELLED)
                    or getattr(task, "moving", False)):
                return
            task.clear_pause()
            self._drop_from_heap(task)
            if task not in self.tasks:
                self.tasks.append(task)
            task.status = T.QUEUED # Transition state
            if getattr(task, "_worker_alive", False):
                # Its last worker is still ending. It queues the task as it
                # goes, which is as soon as this one can start anyway.
                task._run_again = True
                return

            q = self.queues.get(task.queue_name)
            if not q:
                q = Queue(task.queue_name, 3)
                self.queues[task.queue_name] = q
            q.active += 1
            self.active += 1
            task._slot_queue = q.name
            task._worker_alive = True

            threading.Thread(target=self._execute, args=(task, q.name),
                             daemon=True).start()
            self.cond.notify_all()

    def change_torrent_files(self, task_id, indices_str):
        """Choose which files of a torrent to download.

        Recorded on the TASK first, and pushed to aria2 only if it happens to be
        running. It used to do the opposite — return early unless there was a
        live gid, and never store anything — so the choice was lost the moment
        the drawer closed: nothing had been told to aria2 for a paused torrent,
        and nothing was passed on the next add either. Reopening the Files tab
        showed everything ticked again.

        A finished torrent given more files is not finished: it runs again,
        added afresh with a hash check (force_recheck) - aria2 dropped its
        control file as it completed and refuses the files without one - so
        only what is not on disk is fetched. Ticking them used to record the
        choice and nothing more, and the Files tab showed them 100% (2026-10-30).
        """
        with self.cond:
            task = self.get_task(task_id)
            if not task:
                return
            rows = getattr(task, "file_progress", None) or []
            count = len(rows) or len(getattr(task, "files", None) or [])
            had = _torrent.picked(task.selected_files, count)
            task.selected_files = indices_str or ""
            more = (task.status == T.COMPLETED
                    and bool(_torrent.picked(task.selected_files, count) - had))
            if more:
                # what it finished with is whole, whatever aria2 last said of it
                for n, f in enumerate(rows, 1):
                    if n in had:
                        f["completed"] = int(f.get("length") or 0)
            gid = getattr(task, "gid", None)
            if more or (not gid and task.status != T.COMPLETED):
                # aria2 works these out only while it runs: the card kept the
                # old size and percent until the next start (2026-10-29)
                got = _torrent.chosen_totals(task)
                if got:
                    task.total_size, task.downloaded = got
            if more:
                task.force_recheck = True
                # new bytes, a new finish: announced when they are done, as a
                # recheck alone is not (gui2.app._check_completions)
                task.completed_at = 0.0
                task.log_event("More files chosen")
                self.run_again(task)            # a seeding run is stopped first
                return
        if not gid:
            return                       # applied by _rpc_add when it next runs

        def tell():
            # off the caller's thread: the drawer's tick is the window's, and
            # a busy aria2 takes up to 15 s a call, more behind the daemon's
            # lock - the window froze (B32). One at a time, each sending the
            # newest choice, so two quick ticks cannot land out of order.
            with _select_lock:
                try:
                    import aria2d
                    aria2d.DAEMON.call("aria2.changeOption", gid,
                                       {"select-file": task.selected_files})
                except Exception as e:
                    log.warning("failed to change select-file for %s: %s", task_id, e)
        threading.Thread(target=tell, name="aria2-select", daemon=True).start()

    def move_to_queue(self, task, qname):
        """Re-assign a task to a different queue and wake the scheduler.
        The bare field write the GUI used to do never notified, so a QUEUED
        task moved into a queue with free capacity could sit idle (the
        scheduler parks on cond.wait with no timeout)."""
        with self.cond:
            task.queue_name = qname
            if qname not in self.queues:
                self.queues[qname] = Queue(qname, 3)
            self.cond.notify_all()

    def delete_queue(self, name):
        """Remove a queue and move its tasks to the Main queue."""
        with self.cond:
            if name in self.queues and name != "Main":
                old = self.queues.pop(name)
                main = self.queues.get("Main")
                if not main:
                    main = Queue("Main", 3)
                    self.queues["Main"] = main
                main.active += old.active
                for task in self.tasks:
                    if getattr(task, "queue_name", "Main") == name:
                        task.queue_name = "Main"
                    if getattr(task, "_slot_queue", None) == name:
                        task._slot_queue = "Main"
                self.cond.notify_all()

    def add_queue(self, name, max_concurrent=3):
        """Create a named queue. Returns True if created, False if it already
        exists or the name is blank."""
        name = (name or "").strip()
        if not name:
            return False
        with self.cond:
            if name in self.queues:
                return False
            self.queues[name] = Queue(name, max(1, int(max_concurrent)))
            self.cond.notify_all()
        return True

    def set_max_concurrent(self, qname, n):
        """Change a queue's concurrency cap at runtime and admit waiting tasks
        if the cap was raised. Without the notify a raised cap would only take
        effect on the next add/complete event."""
        with self.cond:
            q = self.queues.get(qname)
            if q:
                q.max_concurrent = max(1, int(n))
                self.cond.notify_all()

    def shutdown(self):
        with self.cond:
            self._stop = True
            self._housekeeping_wake.set()
            self.cond.notify_all()

    def wait_active(self, timeout):
        """Block until every running worker has finished (or ``timeout`` seconds).
        Returns True if everything drained, False if the timeout fired.
        Used by the GUI's close handler so a graceful exit waits for in-flight
        writes/flushes instead of letting daemon threads die mid-write."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self.cond:
            while self.active > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.cond.wait(timeout=remaining)
            return True

    # ------------------------------------------------------------- internal
    def _drop_from_heap(self, task):
        with self.cond:
            if task in self._heap:
                self._heap.remove(task)
                heapq.heapify(self._heap)
            self.cond.notify()

    @staticmethod
    def _is_torrent(task):
        return _torrent.is_torrent_task(task.url, task.filename)

    def torrent_speed_limit(self):
        """The torrents' part of the download speed limit right now, in bytes
        a second (0: no limit), with the bucket set to let the rest through.

        Two engines keep the one limit - see utils.share_speed_limit. Every
        running torrent asks this as it polls aria2 and passes the answer on
        (torrent.py), so the parts follow what is running within a second; it
        is worked out once more when a download ends, because when the last
        torrent stops nobody is left to ask.
        """
        limit = int(utils.global_limiter.limit_bps or 0)
        if limit <= 0:
            return 0
        running = [t for t in list(self.tasks) if t.status == T.DOWNLOADING]
        torrents = [t for t in running if self._is_torrent(t)]
        rate = sum(int(getattr(t, "tor_download", 0) or 0) for t in torrents)
        http, torrent = utils.share_speed_limit(
            limit, len(running) - len(torrents), len(torrents), rate)
        utils.global_limiter.set_share(http)
        return torrent

    def _next_ready(self):
        """Return a runnable task or None.

        In the heap's order - by number (_push), or where it was moved by
        hand - the first task whose queue has room starts; one waiting out a
        backoff is passed over until it is due. A torrent with seeders no
        longer starts ahead of a lower number: the user asked for the number
        order, dead swarm or not (2026-10-28) - a stuck torrent gives its slot
        back by itself (torrent.py), and waits out its backoff meanwhile.
        """
        if not self._heap:
            return None, None

        now = time.time()
        soonest = None                 # when the next backed-off task is due
        order = sorted(self._heap)     # the heap's own order
        ready_task = None
        for task in order:
            # A torrent that yielded its slot with a dead swarm waits out its
            # backoff. Without this it would be picked straight back up and
            # would simply block the queue again.
            due = float(getattr(task, "retry_after", 0) or 0)
            if due > now:
                soonest = due if soonest is None else min(soonest, due)
                continue
            q = self.queues.get(task.queue_name)
            if not q:
                q = Queue(task.queue_name, 3)
                self.queues[task.queue_name] = q
            # the queue's own limit, torrents and all: torrents running in
            # another queue kept one here waiting with a slot free (counted
            # against this queue's limit; 2026-11-01)
            if q.active < q.max_concurrent:
                ready_task = task
                break

        if ready_task is not None:
            self._heap.remove(ready_task)
            heapq.heapify(self._heap)

        # wake by ourselves when the earliest backoff expires; nothing else will
        wait = None
        if ready_task is None and soonest is not None:
            wait = max(0.1, soonest - now)
        return ready_task, wait

    def _live_candidate_waiting(self, task, qname):
        """Whether a torrent that could take ``task``'s slot is waiting: in the
        same queue, not backed off, and not known to have no seeders. A torrent
        stuck without seeders gives way only to such a one (torrent.py)."""
        now = time.time()
        with self.cond:
            return any(
                t is not task and self._is_torrent(t) and t.queue_name == qname
                and float(getattr(t, "retry_after", 0) or 0) <= now
                and not swarm.is_known_dead(t, now)
                for t in self._heap)

    def _scheduler(self):
        while True:
            with self.cond:
                while not self._stop:
                    task, wait = self._next_ready()
                    if task is not None:
                        break
                    self.cond.wait(timeout=wait)   # sleeps until notify or timeout
                if self._stop:
                    return
                q = self.queues.get(task.queue_name)
                if not q:
                    q = Queue(task.queue_name, 3)
                    self.queues[task.queue_name] = q
                q.active += 1
                self.active += 1
                task._slot_queue = q.name
                task._worker_alive = True
            # Bind the slot to the queue we charged it against (q.name), passed
            # explicitly — reading task.queue_name again in _execute would let a
            # mid-download "Move to Queue" decrement a DIFFERENT queue than the
            # one incremented here, leaking a slot in one and going negative in
            # the other.
            threading.Thread(target=self._execute, args=(task, q.name),
                             daemon=True).start()

    def _release_slot(self, task, started_queue):
        """Give the queue slot back while the worker thread keeps running.

        A seeding torrent has finished downloading — aria2 shares it in the
        background whether or not we are still polling it — but the poll loop
        stays alive so pause, remove and the live upload figure keep working.
        Charging that against the DOWNLOAD concurrency meant a handful of
        seeding torrents blocked everything queued behind them, with no way out
        but pausing each one by hand. Reported after a Force Recheck put five
        finished torrents straight into seeding at once.

        Idempotent, and bound to the queue the slot was actually charged
        against, so it cannot decrement a different one after a Move to Queue.
        """
        with self.cond:
            if getattr(task, "_slot_released", False):
                return
            task._slot_released = True
            q = self.queues.get(getattr(task, "_slot_queue", None) or started_queue)
            if q:
                q.active -= 1
            self.active -= 1
            log.info("slot released early for %s (seeding)", task.filename)
            self.cond.notify_all()

    def _execute(self, task, started_queue):
        task._slot_released = False
        # the engine calls this when the torrent finishes and starts seeding
        task._release_slot = lambda: self._release_slot(task, started_queue)
        # a torrent stuck without seeders asks this before giving way (torrent.py)
        task._better_waiting = lambda: self._live_candidate_waiting(task, getattr(task, "_slot_queue", None) or started_queue)
        # a torrent asks this for aria2's part of the download speed limit
        task._speed_share = self.torrent_speed_limit
        try:
            if not task.cancel_requested:
                log.info("start: %s (%s) queue=%s", task.filename, task.id[:8], started_queue)
                Downloader(task, segments=getattr(task, "connections", 0) or self.segments).run()
                log.info("end: %s status=%s%s", task.filename, task.status,
                         f" error={task.error}" if task.error else "")
        except Exception:
            log.exception("task crashed: %s", task.filename)
        finally:
            # Safety net: a task must NEVER linger in a running state. run() sets
            # DOWNLOADING up front and only reaches a terminal status at the end,
            # so if any engine crashed — or returned without setting one (e.g. an
            # unexpected error between the last byte and finalize) — the task would
            # otherwise sit in the Active group forever at 100% / 0 b/s with only a
            # Pause button and no way out. Force a terminal status here so the card
            # always leaves Active. Honor a pending pause/cancel; otherwise Error
            # (resumable from the bytes already on disk).
            # A stalled torrent gave its slot back on purpose — it is waiting,
            # not finished, so it must not be forced to a terminal status here.
            #
            # All under the lock: whoever starts this task next either sees the
            # worker still alive, and leaves the task for it to queue (again),
            # or sees it gone. Decided outside the lock, a Resume could land in
            # between and the task would be queued by nobody.
            with self.cond:
                again = bool(getattr(task, "_run_again", False)) and not task.cancel_requested
                task._run_again = False
                stalled = bool(getattr(task, "_stall_yield", False))
                # the note is this run's: left on the task when a pause
                # overrode it, it queued the next run again however that ended
                task._stall_yield = False
                if stalled and (task.cancel_requested or task.pause_requested):
                    stalled = False                      # the user overrode it
                if stalled:
                    task.status = T.QUEUED
                elif again:
                    # asked to run once more while this worker was alive; what
                    # stopped this run was meant for this run
                    task.clear_pause()
                    task.status = T.QUEUED
                elif task.status in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED):
                    if task.cancel_requested:
                        task.status = T.CANCELLED
                    elif task.pause_requested:
                        task.status = T.PAUSED
                    else:
                        task.status = T.ERROR
                        task.error = task.error or "Download ended unexpectedly — Resume to retry"
                    log.warning("forced terminal status for %s -> %s", task.filename, task.status)
                task._worker_alive = False
                if stalled or again:
                    self._push(task)
                # a seeding torrent already handed its slot back; decrementing
                # again here would let the queue run over its own limit
                if not getattr(task, "_slot_released", False):
                    q = self.queues.get(getattr(task, "_slot_queue", None) or started_queue)
                    if q:
                        q.active -= 1
                    self.active -= 1
                task._slot_queue = None
                task._slot_released = False
                task._release_slot = None
                task._better_waiting = None
                task._speed_share = None
                # notify_all (not notify) so a closeEvent's wait_active waiter
                # always wakes — a single notify can wake the scheduler instead,
                # leaving wait_active parked until its full timeout fires.
                self.cond.notify_all()
            try:
                self.torrent_speed_limit()       # one download fewer to share with
            except Exception:
                log.exception("could not share the speed limit out again")
