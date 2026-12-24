"""Upload cap, and the shut-down-when-finished countdown.

The countdown is the safety mechanism, not a decoration: it turns off someone's
computer, so every path out of the dialog that is not an explicit "do it" must
leave the machine running.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QWidget

import torrent
import utils
from gui2.app_settings import _parse_rate
from gui2.dialogs.shutdown import ShutdownDialog, power_command


def _app():
    return QApplication.instance() or QApplication([])


# ------------------------------------------------------------- upload cap
def test_rate_parsing():
    assert _parse_rate("Unlimited") == 0
    assert _parse_rate("500 KB/s") == 500 * 1024
    assert _parse_rate("2 MB/s") == 2 * 1024 * 1024
    assert _parse_rate(None) == 0
    assert _parse_rate("nonsense") == 0


def test_upload_cap_reaches_aria2(monkeypatch):
    monkeypatch.setattr(utils, "MAX_UPLOAD_BPS", 250 * 1024, raising=False)
    assert f"--max-overall-upload-limit={250 * 1024}" in torrent.preference_opts()


def test_unlimited_passes_no_flag(monkeypatch):
    monkeypatch.setattr(utils, "MAX_UPLOAD_BPS", 0, raising=False)
    assert not any("upload-limit" in o for o in torrent.preference_opts())


def test_the_cap_applies_even_without_seeding(monkeypatch):
    """A torrent uploads to peers while it is still downloading, and that is the
    traffic most likely to choke an asymmetric line."""
    monkeypatch.setattr(utils, "SEED_ENABLED", False, raising=False)
    monkeypatch.setattr(utils, "MAX_UPLOAD_BPS", 100 * 1024, raising=False)
    o = torrent.preference_opts()
    assert "--seed-time=0" in o
    assert f"--max-overall-upload-limit={100 * 1024}" in o


# ---------------------------------------------------------- power commands
@pytest.mark.skipif(sys.platform != "win32", reason="Windows power commands")
def test_the_power_commands_are_what_they_claim():
    assert power_command("Shut down")[:2] == ["shutdown", "/s"]
    sleep = " ".join(power_command("Sleep"))
    assert "SetSuspendState" in sleep and "PowerState]::Suspend" in sleep
    assert "rundll32" not in sleep, "rundll32 hibernates where hibernation is on"
    assert power_command("Do nothing") is None


# -------------------------------------------------------------- countdown
def test_cancel_does_not_run_anything(monkeypatch):
    app = _app()
    host = QWidget()
    fired = []
    monkeypatch.setattr("gui2.dialogs.shutdown.subprocess.Popen",
                        lambda *a, **k: fired.append(a))
    dlg = ShutdownDialog(host, action="Shut down", seconds=5)
    dlg.reject()
    app.processEvents()
    assert fired == [], "cancelling still powered the machine off"


def test_closing_the_window_is_a_cancel(monkeypatch):
    """Closing must not read as consent."""
    app = _app()
    host = QWidget()
    fired = []
    monkeypatch.setattr("gui2.dialogs.shutdown.subprocess.Popen",
                        lambda *a, **k: fired.append(a))
    dlg = ShutdownDialog(host, action="Shut down", seconds=5)
    dlg.close()
    app.processEvents()
    assert fired == []


def _watch_fire(monkeypatch):
    """Record power-command launches without running one.

    power_command() returns None off Windows, so patching only Popen made these
    pass vacuously on Linux — including the cancel test, whose whole job is to
    prove the machine stays on. Stub the command too: the countdown logic being
    tested here is platform-independent, and only the command itself is not.
    """
    fired = []
    monkeypatch.setattr("gui2.dialogs.shutdown.power_command",
                        lambda action: ["_stub_power_command", action])
    monkeypatch.setattr("gui2.dialogs.shutdown.subprocess.Popen",
                        lambda *a, **k: fired.append(a))
    return fired


def test_a_cancelled_countdown_cannot_fire_later(monkeypatch):
    """A timer tick arriving after the cancel must not resurrect it."""
    app = _app()
    host = QWidget()
    fired = _watch_fire(monkeypatch)
    dlg = ShutdownDialog(host, action="Shut down", seconds=1)
    dlg.reject()
    dlg._tick()
    dlg._tick()
    app.processEvents()
    assert fired == []


def test_it_does_fire_when_the_countdown_runs_out(monkeypatch):
    app = _app()
    host = QWidget()
    fired = _watch_fire(monkeypatch)
    dlg = ShutdownDialog(host, action="Shut down", seconds=0)
    dlg._tick()
    app.processEvents()
    assert len(fired) == 1, "the countdown expired without doing anything"


def test_it_fires_only_once(monkeypatch):
    app = _app()
    host = QWidget()
    fired = _watch_fire(monkeypatch)
    dlg = ShutdownDialog(host, action="Shut down", seconds=0)
    dlg._fire()
    dlg._fire()
    dlg._tick()
    assert len(fired) == 1


# ------------------------------------------------------- when it arms at all
def _stub_window(tasks, wc="Shut down PC"):
    """Just enough window for _maybe_power_off, without building the real one."""
    import types
    from gui2.app import DownloadAppV2
    shown = []
    stub = types.SimpleNamespace(
        _power_dlg=None,
        queue=types.SimpleNamespace(tasks=tasks),
        _extras={"when_complete": wc},
        _show_from_tray=lambda: shown.append(True),
        styleSheet=lambda: "",
        _is_update=lambda t: False,
    )
    return stub, DownloadAppV2, shown


def test_it_waits_for_the_whole_queue_not_the_first_file(monkeypatch):
    """Powering off after the first of forty downloads would be absurd."""
    import task as T
    _app()
    busy = T.DownloadTask("https://x/a.zip", "a.zip", filename="a")
    busy.status = T.DOWNLOADING
    fin = T.DownloadTask("https://x/b.zip", "b.zip", filename="b")
    fin.status = T.COMPLETED
    stub, cls, _ = _stub_window([busy, fin])

    armed = []
    monkeypatch.setattr("gui2.dialogs.shutdown.ShutdownDialog",
                        lambda *a, **k: armed.append(True))
    cls._maybe_power_off(stub, "Shut down PC")
    assert armed == [], "armed while a download was still running"


def test_a_paused_download_does_not_block_it_forever(monkeypatch):
    """One forgotten pause would otherwise disable the feature permanently."""
    import task as T
    app = _app()
    paused = T.DownloadTask("https://x/a.zip", "a.zip", filename="a")
    paused.status = T.PAUSED
    fin = T.DownloadTask("https://x/b.zip", "b.zip", filename="b")
    fin.status = T.COMPLETED
    stub, cls, shown = _stub_window([paused, fin])

    made = []

    class _Dlg:
        def __init__(self, *a, **k):
            made.append(k.get("action"))
            self.finished = types_signal()

        def show(self): pass
        def raise_(self): pass
        def activateWindow(self): pass
        def deleteLater(self): pass

    import types as _t

    def types_signal():
        return _t.SimpleNamespace(connect=lambda *a, **k: None)

    monkeypatch.setattr("gui2.dialogs.shutdown.ShutdownDialog", _Dlg)
    cls._maybe_power_off(stub, "Shut down PC")
    app.processEvents()
    assert made == ["Shut down"]
    assert shown, "countdown was armed without bringing the window forward"


def test_it_does_not_stack_two_countdowns(monkeypatch):
    import task as T
    _app()
    fin = T.DownloadTask("https://x/b.zip", "b.zip", filename="b")
    fin.status = T.COMPLETED
    stub, cls, _ = _stub_window([fin])
    stub._power_dlg = object()          # one already running
    armed = []
    monkeypatch.setattr("gui2.dialogs.shutdown.ShutdownDialog",
                        lambda *a, **k: armed.append(True))
    cls._maybe_power_off(stub, "Shut down PC")
    assert armed == []


def test_a_queue_whose_last_download_fails_still_powers_off():
    """Armed only when a download newly COMPLETED: an overnight queue whose
    last download failed left the PC on (2026-11-02)."""
    import types
    import task as T
    from gui2.app import DownloadAppV2 as A
    a = T.DownloadTask("https://e.test/a.bin", "C:/dl/a.bin", filename="a.bin")
    b = T.DownloadTask("https://e.test/b.bin", "C:/dl/b.bin", filename="b.bin")
    asked = []
    app = types.SimpleNamespace(
        queue=types.SimpleNamespace(tasks=[a, b]),
        _completed_seen=None, _errored_seen=None, _unfiled=set(),
        _extras={"categorize": False, "when_complete": "Shut down PC",
                 "skip_complete_popup": True},
        _save_state=lambda: None, _is_update=lambda t: False,
        _update_finished=lambda t: None, _maybe_categorize=lambda t: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _flash_taskbar=lambda: None, tray=None,
        _open_file=lambda t: None, _open_folder=lambda t: None,
        _maybe_power_off=lambda wc: asked.append(wc))
    a.status = b.status = T.DOWNLOADING
    A._check_completions(app)                  # the first tick takes stock
    a.status = T.COMPLETED
    A._check_completions(app)
    b.status, b.error = T.ERROR, "segment 3/5 failed"
    A._check_completions(app)
    assert asked == ["Shut down PC", "Shut down PC"], "not asked after the last one failed"


def test_the_apps_own_update_neither_arms_nor_holds_back_the_countdown(monkeypatch):
    """Its finish put the countdown over the "Update ready" question
    (2026-11-11); it is not one of the downloads the setting waits for."""
    import types
    import task as T
    from gui2.app import DownloadAppV2 as A
    update = T.DownloadTask("https://github.com/x/setup.exe", "C:/dl/setup.exe",
                            filename="setup.exe")
    mine = T.DownloadTask("https://e.test/a.bin", "C:/dl/a.bin", filename="a.bin")
    asked = []
    app = types.SimpleNamespace(
        queue=types.SimpleNamespace(tasks=[update, mine]),
        _completed_seen=None, _errored_seen=None, _unfiled=set(),
        _extras={"categorize": False, "when_complete": "Shut down PC",
                 "skip_complete_popup": True},
        _save_state=lambda: None, _is_update=lambda t: t is update,
        _update_finished=lambda t: None, _maybe_categorize=lambda t: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _flash_taskbar=lambda: None, tray=None,
        _open_file=lambda t: None, _open_folder=lambda t: None,
        _maybe_power_off=lambda wc: asked.append(wc))
    update.status = mine.status = T.DOWNLOADING
    A._check_completions(app)                  # the first tick takes stock
    mine.status = T.COMPLETED
    update.status = T.DOWNLOADING
    A._check_completions(app)
    assert asked == ["Shut down PC"]
    update.status = T.COMPLETED
    A._check_completions(app)
    assert asked == ["Shut down PC"], "the update's own finish armed it"

    # ...and one still coming down does not keep the PC on
    _app()
    update.status = T.DOWNLOADING
    stub, cls, _ = _stub_window([update, mine])
    stub._is_update = lambda t: t is update
    armed = []

    class _Dlg:                         # never the real one: it powers off
        def __init__(self, *a, **k):
            armed.append(k.get("action"))
            self.finished = types.SimpleNamespace(connect=lambda *a, **k: None)

        def show(self): pass
        def raise_(self): pass
        def activateWindow(self): pass
        def deleteLater(self): pass

    monkeypatch.setattr("gui2.dialogs.shutdown.ShutdownDialog", _Dlg)
    cls._maybe_power_off(stub, "Shut down PC")
    assert armed == ["Shut down"], "the update coming down kept the PC on"


def _completions_app(tasks, asked):
    import types
    return types.SimpleNamespace(
        queue=types.SimpleNamespace(tasks=tasks),
        _completed_seen=None, _errored_seen=None, _unfiled=set(),
        _extras={"categorize": False, "when_complete": "Shut down PC",
                 "skip_complete_popup": True},
        _save_state=lambda: None, _is_update=lambda t: False,
        _update_finished=lambda t: None, _maybe_categorize=lambda t: None,
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _flash_taskbar=lambda: None, tray=None,
        _open_file=lambda t: None, _open_folder=lambda t: None,
        _maybe_power_off=lambda wc: asked.append(wc))


def test_a_download_its_engine_stopped_has_ended_too():
    """Overnight: a.bin completes while a torrent still runs, then the torrent
    engine stops answering and the torrent is set Paused, "Torrent engine
    stopped - Resume to continue". Only Completed, Error and Cancelled were
    weighed, and the PC stayed on all night (B31)."""
    import task as T
    from gui2.app import DownloadAppV2 as A
    a = T.DownloadTask("https://e.test/a.bin", "C:/dl/a.bin", filename="a.bin")
    b = T.DownloadTask("magnet:?xt=urn:btih:" + "b" * 40, "C:/dl/b.bin", filename="b")
    asked = []
    app = _completions_app([a, b], asked)
    a.status = b.status = T.DOWNLOADING
    A._check_completions(app)                  # the first tick takes stock
    a.status = T.COMPLETED
    A._check_completions(app)
    b.status, b.error = T.PAUSED, "Torrent engine stopped — Resume to continue"
    A._check_completions(app)
    assert asked == ["Shut down PC", "Shut down PC"], "not asked after the engine stopped it"


def test_a_pause_the_user_asked_for_does_not_arm_it():
    """The user is at the PC then - and a paused one was parked on purpose."""
    import task as T
    from gui2.app import DownloadAppV2 as A
    a = T.DownloadTask("https://e.test/a.bin", "C:/dl/a.bin", filename="a.bin")
    asked = []
    app = _completions_app([a], asked)
    a.status = T.DOWNLOADING
    A._check_completions(app)
    a.request_pause()
    a.status = T.PAUSED
    A._check_completions(app)
    assert asked == []
