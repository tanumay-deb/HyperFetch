"""Nothing starts a download while Move to... copies its files (B28).

resume_task and force_start refuse a task that is moving, but Restart and
Force Recheck did not, and the scheduler starts what is in the line: a run
began on files the move thread was copying and would then delete. Delete
removed the task while the move went on and left the moved copy behind."""
import types

import task as T
from gui2.app_actions import ActionsMixin
from gui2.app_shortcuts import ShortcutsMixin


class _Win(ActionsMixin, ShortcutsMixin):
    def __init__(self):
        self.calls, self.toasts = [], []
        self.queue = types.SimpleNamespace(
            add_task=lambda t, *a, **k: self.calls.append("add"),
            run_again=lambda t: self.calls.append("run_again"),
            remove_task=lambda t: self.calls.append("remove"))
        self._toasts = types.SimpleNamespace(show=lambda *a, **k: self.toasts.append(a))

    def _save_state(self):
        pass

    def refresh(self):
        pass


def _moving(url):
    t = T.DownloadTask(url, "C:/D/x.bin", filename="x.bin")
    t.status, t.moving = T.PAUSED, True
    return t


def test_restart_waits_for_the_move():
    w = _Win()
    t = _moving("https://x.test/x.bin")
    w._restart_task(t)
    assert w.calls == [] and w.toasts, "started a run on files being copied"


def test_force_recheck_waits_for_the_move():
    w = _Win()
    t = _moving("magnet:?xt=urn:btih:" + "a" * 40)
    w._recheck_torrent(t)
    assert w.calls == [] and w.toasts
    assert not getattr(t, "force_recheck", False)


def test_delete_waits_for_the_move():
    w = _Win()
    w._delete_tasks([_moving("https://x.test/x.bin")])
    assert w.calls == [] and w.toasts
