"""A download is announced as finished once: when it finishes. A torrent
leaves Completed for a while - Force Recheck, or "Move to…" on one that
seeds (paused for the move, then checked again in its new folder) - and on
its way back it was announced again: the popup, a second history entry and,
with "When done: Shut down", the countdown (audit, 2026-12-01). A Restart
clears completed_at, so a download fetched again is still announced."""
import types

import task as T
from gui2.app import DownloadAppV2 as A


def _window(tasks, recorded, toasts, asked):
    return types.SimpleNamespace(
        queue=types.SimpleNamespace(tasks=tasks),
        _completed_seen=None, _errored_seen=None, _unfiled=set(),
        _extras={"categorize": False, "when_complete": "Shut down PC",
                 "skip_complete_popup": True},
        _save_state=lambda: None, _is_update=lambda t: False,
        _update_finished=lambda t: None, _maybe_categorize=lambda t: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: toasts.append(a[1])),
        _flash_taskbar=lambda: None, tray=None,
        _open_file=lambda t: None, _open_folder=lambda t: None,
        _maybe_power_off=lambda wc: asked.append(wc))


def test_a_rechecked_download_is_not_announced_again_a_restarted_one_is(monkeypatch, tmp_path):
    import history
    recorded, toasts, asked = [], [], []
    monkeypatch.setattr(history, "record", lambda t: recorded.append(t.id))
    t = T.DownloadTask("magnet:?xt=urn:btih:" + "a" * 40, str(tmp_path / "x"), filename="x")
    win = _window([t], recorded, toasts, asked)
    t.status = T.DOWNLOADING
    A._check_completions(win)                       # the first tick takes stock
    t.status = T.COMPLETED
    A._check_completions(win)
    assert recorded == [t.id] and asked == ["Shut down PC"]
    for away in (T.PAUSED, T.QUEUED, T.DOWNLOADING):  # a move, then its check
        t.status = away
        A._check_completions(win)
    t.status = T.COMPLETED
    A._check_completions(win)
    assert recorded == [t.id], "announced again after a recheck"
    assert toasts.count("Download Complete") == 1 and asked == ["Shut down PC"]
    t.reset_progress()                              # Restart: fetched again
    t.status = T.DOWNLOADING
    A._check_completions(win)
    t.status = T.COMPLETED
    A._check_completions(win)
    assert recorded == [t.id, t.id], "a restarted download finished unannounced"
