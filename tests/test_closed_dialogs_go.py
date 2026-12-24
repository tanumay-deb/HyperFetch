"""A closed "Download complete" window, and a closed pairing question, are
deleted (B44). They were children of the main window with no delete on
close: each finished download that showed the popup left a hidden dialog
of some 16 widgets for the rest of the session."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import types

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget

import pairing
import task as T
from gui2.app import DownloadAppV2


class _Host(QWidget):
    pass


def _gone(w):
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    return not shiboken6.isValid(w)


def test_a_closed_complete_window_is_deleted(tmp_path):
    QApplication.instance() or QApplication([])
    t = T.DownloadTask("https://e.test/a.bin", str(tmp_path / "a.bin"), filename="a.bin")
    host = _Host()
    for k, v in dict(queue=types.SimpleNamespace(tasks=[t]), _completed_seen=None,
                     _errored_seen=None, _unfiled=set(),
                     _extras={"categorize": False, "when_complete": "Show notification"},
                     _save_state=lambda: None, _is_update=lambda x: False,
                     _update_finished=lambda x: None, _maybe_categorize=lambda x: None,
                     _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
                     _flash_taskbar=lambda: None, tray=None, _open_file=lambda x: None,
                     _open_folder=lambda x: None, _maybe_power_off=lambda wc: None,
                     _set_filter=lambda k: None,
                     _remember_skip_complete=lambda d: None).items():
        setattr(host, k, v)
    t.status = T.DOWNLOADING
    DownloadAppV2._check_completions(host)
    t.status = T.COMPLETED
    DownloadAppV2._check_completions(host)
    dlg = host._complete_dlg
    assert dlg is not None, "no popup"
    dlg.reject()
    assert _gone(dlg), "kept alive after it closed"
    assert host._complete_dlg is None


def test_a_closed_pairing_question_is_deleted(tmp_path):
    QApplication.instance() or QApplication([])
    r = pairing.PairRequests(str(tmp_path / "paired.json"))
    r.request("moz-extension://2f1d6c3e-8a4b-4c1f-9d2e-7b6a5c4d3e21", "4821")
    from gui2.dialogs.pair import show_next
    dlg = show_next(None, r)
    dlg.reject()
    assert _gone(dlg)
