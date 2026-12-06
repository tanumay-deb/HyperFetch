"""QueueManager scheduling — deterministic, no network (worker is faked)."""
import time
import threading

import pytest

import task as T
import queue_manager
import utils
from queue_manager import QueueManager


class FakeDownloader:
    """Stand-in for the real Downloader: simulates a ~0.6s download that honors
    pause/cancel, so we can test scheduling without touching the network."""
    instances = []

    def __init__(self, task, segments=8):
        self.t = task
        FakeDownloader.instances.append(task)

    def run(self):
        self.t.status = T.DOWNLOADING
        for _ in range(12):
            if self.t.cancel_requested:
                self.t.status = T.CANCELLED
                return
            if self.t.pause_requested:
                self.t.status = T.PAUSED
                return
            time.sleep(0.05)
        self.t.status = T.COMPLETED


@pytest.fixture
def fake_worker(monkeypatch):
    FakeDownloader.instances = []
    monkeypatch.setattr(queue_manager, "Downloader", FakeDownloader)
    yield FakeDownloader


def _wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_repeated_add_has_one_pending_entry():
    q = QueueManager()
    t = T.DownloadTask("https://example.test/file", "file")
    with q.cond:
        try:
            q.add_task(t)
            q.add_task(t)
            assert q._heap.count(t) == 1
        finally:
            q.shutdown()


def test_shutdown_wakes_retention_worker():
    q = QueueManager()
    worker = q.start_housekeeping(".", delay=3600, sweep=lambda *_: None)
    q.shutdown()
    worker.join(1)
    assert not worker.is_alive()


def test_concurrency_cap(fake_worker):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 2}])
    peak = [0]
    stop = threading.Event()

    def sampler():
        while not stop.is_set():
            peak[0] = max(peak[0], q.active)
            time.sleep(0.01)
    s = threading.Thread(target=sampler, daemon=True)
    s.start()

    tasks = [q.add_task(T.DownloadTask("u", f"p{i}")) for i in range(6)]
    assert _wait(lambda: all(t.status == T.COMPLETED for t in tasks))
    stop.set()
    s.join(timeout=1)
    q.shutdown()
    assert peak[0] <= 2


def test_torrent_cap_does_not_throttle_normal_downloads(fake_worker):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 8}])
    torrents = [q.add_task(T.DownloadTask(
        f"magnet:?xt=urn:btih:{i:040x}", f"torrent-{i}")) for i in range(5)]
    direct = q.add_task(T.DownloadTask("https://example.test/file.zip", "file.zip"))
    peak = [0]
    stop = threading.Event()

    def sampler():
        while not stop.is_set():
            peak[0] = max(peak[0], sum(t.status == T.DOWNLOADING for t in torrents))
            time.sleep(0.01)

    monitor = threading.Thread(target=sampler, daemon=True)
    monitor.start()
    assert _wait(lambda: direct.status == T.COMPLETED), "direct download was blocked by torrent cap"
    assert _wait(lambda: all(t.status == T.COMPLETED for t in torrents))
    stop.set()
    monitor.join(timeout=1)
    q.shutdown()
    assert peak[0] <= 8          # the queue's own limit, the only one there is


def test_pause_queued_never_runs(fake_worker):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    block = q.add_task(T.DownloadTask("u", "block"))
    later = q.add_task(T.DownloadTask("u", "later"))
    q.pause_task(later)              # pause before it gets a slot
    assert _wait(lambda: block.status == T.COMPLETED)
    time.sleep(0.3)
    assert later.status == T.PAUSED
    assert later not in fake_worker.instances
    q.shutdown()


def test_resume_runs_to_completion(fake_worker):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 2}])
    t = q.add_task(T.DownloadTask("u", "r"))
    q.pause_task(t)
    time.sleep(0.1)
    q.resume_task(t)
    assert _wait(lambda: t.status == T.COMPLETED)
    q.shutdown()


def test_cancel_queued(fake_worker):
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    block = q.add_task(T.DownloadTask("u", "block"))
    victim = q.add_task(T.DownloadTask("u", "victim"))
    q.cancel_task(victim)
    assert _wait(lambda: block.status == T.COMPLETED)
    assert victim.status == T.CANCELLED
    q.shutdown()


def test_get_task(fake_worker):
    q = QueueManager()
    t = q.add_task(T.DownloadTask("u", "p"))
    assert q.get_task(t.id) is t
    assert q.get_task("nonexistent") is None
    q.shutdown()


def test_wait_active_drains_paused_workers(fake_worker):
    """closeEvent uses wait_active to block until in-flight workers actually
    return, so the last chunk gets flushed instead of dying with the process."""
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 2}])
    a = q.add_task(T.DownloadTask("u", "a"))
    b = q.add_task(T.DownloadTask("u", "b"))
    assert _wait(lambda: a.status == T.DOWNLOADING and b.status == T.DOWNLOADING)
    q.pause_task(a); q.pause_task(b)
    drained = q.wait_active(timeout=5.0)
    assert drained, "wait_active should return True when workers finish in time"
    assert q.active == 0
    q.shutdown()


def test_wait_active_times_out_cleanly(fake_worker):
    """If a worker won't unwind, wait_active returns False rather than blocking."""
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    t = q.add_task(T.DownloadTask("u", "x"))
    assert _wait(lambda: t.status == T.DOWNLOADING)
    # do NOT pause -> fake worker keeps running ~0.6s; ask for 0.1s
    drained = q.wait_active(timeout=0.1)
    assert drained is False
    q.pause_task(t)
    q.wait_active(timeout=2.0)
    q.shutdown()


def test_scheduler_not_busy_spin(fake_worker):
    q = QueueManager()
    c0 = time.process_time()
    time.sleep(1.5)                  # idle queue
    cpu = time.process_time() - c0
    q.shutdown()
    assert cpu < 0.5, f"idle scheduler burned {cpu:.2f}s CPU (busy spin)"


def test_move_to_queue_wakes_scheduler(fake_worker):
    """Moving a QUEUED task to a queue with free capacity must start it promptly
    (the bare field-write used to leave it parked)."""
    from queue_manager import Queue
    q = QueueManager(queues=[{"name": "A", "max_concurrent": 1},
                             {"name": "B", "max_concurrent": 1}])
    a1 = T.DownloadTask("u", "a1"); a1.queue_name = "A"
    a2 = T.DownloadTask("u", "a2"); a2.queue_name = "A"
    q.add_task(a1); q.add_task(a2)
    assert _wait(lambda: a1.status == T.DOWNLOADING)   # A runs one
    # a2 is stuck behind a1 in queue A (cap 1). Move it to free queue B.
    q.move_to_queue(a2, "B")
    assert _wait(lambda: a2.status == T.DOWNLOADING, timeout=3), \
        "moved task did not start — scheduler not woken"
    for t in (a1, a2):
        t.request_cancel()
    q.shutdown()
    q.wait_active(5)


def test_set_max_concurrent_admits_waiting_tasks(fake_worker):
    """Raising a queue's cap at runtime should admit a waiting task."""
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    t1 = T.DownloadTask("u", "1")
    t2 = T.DownloadTask("u", "2")
    q.add_task(t1); q.add_task(t2)
    assert _wait(lambda: t1.status == T.DOWNLOADING)
    assert t2.status == T.QUEUED                       # capped at 1
    q.set_max_concurrent("Main", 2)
    assert _wait(lambda: t2.status == T.DOWNLOADING, timeout=3), \
        "raising the cap did not admit the waiting task"
    for t in (t1, t2):
        t.request_cancel()
    q.shutdown()
    q.wait_active(5)


def test_move_running_task_does_not_corrupt_slot_accounting(fake_worker):
    """A DOWNLOADING task moved between queues keeps charging its ORIGINAL
    queue's slot (bound at start), so no leak / negative active count."""
    q = QueueManager(queues=[{"name": "A", "max_concurrent": 1},
                             {"name": "B", "max_concurrent": 1}])
    a = T.DownloadTask("u", "a"); a.queue_name = "A"
    q.add_task(a)
    assert _wait(lambda: a.status == T.DOWNLOADING)
    q.move_to_queue(a, "B")                             # move while running
    assert _wait(lambda: a.status == T.COMPLETED, timeout=5)
    # both queues settle at 0 active — no leak in A, no negative in B
    assert q.queues["A"].active == 0
    assert q.queues["B"].active == 0
    q.shutdown()


class CrashDownloader:
    """run() sets DOWNLOADING then raises — mimics an unexpected error between
    the last byte and finalize (e.g. a Windows AV/handle edge case on a .exe)."""
    def __init__(self, task, segments=8):
        self.t = task

    def run(self):
        self.t.status = T.DOWNLOADING
        raise RuntimeError("boom during finalize")


class LeaveRunningDownloader:
    """run() returns WITHOUT ever setting a terminal status — the exact 'stuck in
    Active at 100% / 0 b/s' shape the safety net must clean up."""
    def __init__(self, task, segments=8):
        self.t = task

    def run(self):
        self.t.status = T.DOWNLOADING
        self.t.downloaded = self.t.total_size = 100     # shows 100%
        return                                          # no COMPLETED/ERROR


def test_crashed_task_forced_to_error(monkeypatch):
    """A worker that raises must not leave the task wedged in DOWNLOADING — the
    _execute safety net forces a resumable ERROR so the card leaves Active."""
    monkeypatch.setattr(queue_manager, "Downloader", CrashDownloader)
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    t = q.add_task(T.DownloadTask("u", "crash"))
    assert _wait(lambda: t.status == T.ERROR), \
        f"crashed task stuck at {t.status} (expected ERROR)"
    assert t.error                                      # user gets a message
    assert q.active == 0                                # slot still released
    q.shutdown()


def test_worker_returning_without_terminal_status_is_cleaned_up(monkeypatch):
    """run() that returns still-DOWNLOADING (the reported 100%/0 b/s zombie) is
    forced to a terminal status instead of lingering in the Active group."""
    monkeypatch.setattr(queue_manager, "Downloader", LeaveRunningDownloader)
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    t = q.add_task(T.DownloadTask("u", "zombie"))
    assert _wait(lambda: t.status not in (T.DOWNLOADING, T.QUEUED, T.SCHEDULED)), \
        f"task lingered in a running state ({t.status})"
    assert t.status == T.ERROR
    assert q.active == 0
    q.shutdown()


def test_crash_honors_pending_pause(monkeypatch):
    """If the user paused right as the worker crashed, the net prefers PAUSED
    over ERROR so their intent is respected (still resumable from disk)."""
    class CrashAfterPause:
        def __init__(self, task, segments=8):
            self.t = task
        def run(self):
            self.t.status = T.DOWNLOADING
            self.t.request_pause()          # user paused
            raise RuntimeError("crash after pause")
    monkeypatch.setattr(queue_manager, "Downloader", CrashAfterPause)
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])
    t = q.add_task(T.DownloadTask("u", "p"))
    assert _wait(lambda: t.status == T.PAUSED), \
        f"expected PAUSED, got {t.status}"
    q.shutdown()


def test_concurrency_stress_no_deadlock_no_leak(fake_worker):
    """30 tasks across 3 queues drain fully with no deadlock, and every slot
    is released — global active and every per-queue active settle at 0."""
    q = QueueManager(queues=[{"name": "A", "max_concurrent": 3},
                             {"name": "B", "max_concurrent": 2},
                             {"name": "C", "max_concurrent": 4}])
    tasks = []
    for i in range(30):
        t = T.DownloadTask("u", f"s{i}")
        t.queue_name = ["A", "B", "C"][i % 3]
        q.add_task(t)
        tasks.append(t)
    # everything completes within a bounded time -> no deadlock
    assert _wait(lambda: all(t.status == T.COMPLETED for t in tasks), timeout=30), \
        "stress run did not drain — possible deadlock"
    # every release accounted for
    assert q.active == 0
    for name in ("A", "B", "C"):
        assert q.queues[name].active == 0, f"queue {name} leaked a slot"
    q.shutdown()


def test_shared_daemon_honours_the_users_concurrency_setting(fake_worker, monkeypatch):
    """Setting 5 and getting 3 is a bug. A second, invisible cap of 3 used to
    exist because the old per-torrent engine fought over one listen port; with
    one daemon there is a single process and port, so the user's limit is the
    only one left."""
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 5}])
    torrents = [q.add_task(T.DownloadTask(
        f"magnet:?xt=urn:btih:{i:040x}", f"torrent-{i}")) for i in range(8)]
    peak = [0]
    stop = threading.Event()

    def sampler():
        while not stop.is_set():
            peak[0] = max(peak[0], sum(t.status == T.DOWNLOADING for t in torrents))
            time.sleep(0.005)

    monitor = threading.Thread(target=sampler, daemon=True)
    monitor.start()
    assert _wait(lambda: all(t.status == T.COMPLETED for t in torrents))
    stop.set(); monitor.join(timeout=1)
    q.shutdown()
    assert peak[0] > 3, "still stuck at the old hidden cap of 3"
    assert peak[0] <= 5, "must not exceed what the user asked for"


def test_a_torrent_in_another_queue_starts_while_one_runs_here(fake_worker, monkeypatch):
    """Torrents running in any queue were counted against this queue's limit:
    Main running one kept queue B's waiting with B's slot free (2026-11-01)."""
    import threading
    gate = threading.Event()

    class Slow:
        def __init__(self, t, segments=8):
            self.t = t

        def run(self):
            self.t.status = T.DOWNLOADING
            gate.wait(5)
            self.t.status = T.COMPLETED

    monkeypatch.setattr(queue_manager, "Downloader", Slow)
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1},
                             {"name": "B", "max_concurrent": 1}])
    try:
        a = q.add_task(T.DownloadTask("magnet:?xt=urn:btih:" + "a" * 40, "a.bin"))
        b = T.DownloadTask("magnet:?xt=urn:btih:" + "b" * 40, "b.bin")
        b.queue_name = "B"
        q.add_task(b)
        assert _wait(lambda: a.status == b.status == T.DOWNLOADING)
    finally:
        gate.set()
        q.shutdown()


# --- a seeding torrent must not hold a download slot ------------------------
# Reported after a Force Recheck: five finished torrents all entered seeding at
# once. Seeding keeps its worker thread (pause, remove and the live upload
# figure need it), but downloading is over, so the slot has to go back or
# everything queued behind them waits forever.

class SeedingDownloader:
    """Finishes, starts 'seeding', releases its slot, then keeps polling."""

    instances = []

    def __init__(self, task, segments=8):
        self.t = task
        SeedingDownloader.instances.append(task)

    def run(self):
        self.t.status = T.DOWNLOADING
        time.sleep(0.05)
        self.t.status = T.COMPLETED
        self.t.seeding = True
        rel = getattr(self.t, "_release_slot", None)
        if rel:
            rel()                      # what torrent.py does when seeding starts
        while not (self.t.cancel_requested or self.t.pause_requested):
            time.sleep(0.02)           # still alive, like a real seeding torrent


def test_a_seeding_torrent_does_not_block_the_queue(monkeypatch):
    monkeypatch.setattr(queue_manager, "Downloader", SeedingDownloader)
    SeedingDownloader.instances = []
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1}])

    seeder = q.add_task(T.DownloadTask("magnet:?xt=urn:btih:" + "a" * 40, "p_seed"))
    assert _wait(lambda: getattr(seeder, "seeding", False)), "never reached seeding"

    # with the slot handed back, the next task runs even though the seeder's
    # thread is still alive and max_concurrent is 1
    nxt = q.add_task(T.DownloadTask("magnet:?xt=urn:btih:" + "b" * 40, "p_next"))
    assert _wait(lambda: nxt in SeedingDownloader.instances, timeout=5), (
        "the seeding torrent still owns the only slot, so nothing else can start")

    seeder.request_pause()
    nxt.request_pause()
    q.shutdown()
    assert _wait(lambda: not getattr(seeder, "_worker_alive", False)
                 and not getattr(nxt, "_worker_alive", False), timeout=5)


def test_the_slot_is_not_returned_twice(monkeypatch):
    """A double decrement would let the queue quietly exceed its own limit."""
    monkeypatch.setattr(queue_manager, "Downloader", SeedingDownloader)
    SeedingDownloader.instances = []
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 2}])

    t = q.add_task(T.DownloadTask("magnet:?xt=urn:btih:" + "c" * 40, "p1"))
    assert _wait(lambda: getattr(t, "seeding", False))
    t.request_pause()
    assert _wait(lambda: not getattr(t, "_worker_alive", False), timeout=5)
    assert _wait(lambda: q.active == 0, timeout=5), f"active went to {q.active}"
    assert q.active == 0 and q.queues["Main"].active == 0, (
        f"slot accounting drifted: active={q.active} "
        f"main={q.queues['Main'].active}")
    q.shutdown()


def test_deleting_a_queue_with_running_downloads_counts_them_in_main(monkeypatch):
    gate = threading.Event()

    class Slow:
        def __init__(self, t, segments=8):
            self.t = t

        def run(self):
            self.t.status = T.DOWNLOADING
            if self.t.save_path == "n.bin":
                gate.wait(5)
            self.t.status = T.COMPLETED

    monkeypatch.setattr(queue_manager, "Downloader", Slow)
    q = QueueManager(queues=[{"name": "Main", "max_concurrent": 1},
                             {"name": "Night", "max_concurrent": 1}])
    try:
        n = T.DownloadTask("https://example.test/n.bin", "n.bin")
        n.queue_name = "Night"
        q.add_task(n)
        assert _wait(lambda: n.status == T.DOWNLOADING)

        q.delete_queue("Night")
        assert n.queue_name == "Main"
        assert q.queues["Main"].active == 1

        m = q.add_task(T.DownloadTask("https://example.test/m.bin", "m.bin"))
        time.sleep(0.1)
        assert m.status == T.QUEUED, "Main started a download on top of the running one moved from Night"

        gate.set()
        assert _wait(lambda: n.status == T.COMPLETED and m.status == T.COMPLETED)
        assert _wait(lambda: q.active == 0 and q.queues["Main"].active == 0)
    finally:
        gate.set()
        q.shutdown()

