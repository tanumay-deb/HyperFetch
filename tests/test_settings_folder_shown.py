"""Settings shows the download folder just picked (B46). Change… updated a
label that was never on screen; the row kept the old folder as its fixed
description, so the change looked as if it had not taken."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets
from PySide6.QtWidgets import QApplication, QLabel


def test_the_new_folder_is_on_screen(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    from gui2.dialogs.settings import SettingsDialogV2
    old, new = str(tmp_path / "Old"), str(tmp_path / "NewFolder")
    dlg = SettingsDialogV2(None, save_dir=old, max_concurrent=3, segments=8,
                           verify_tls=True, pair_token="T", theme="Dark", accent="purple",
                           sched_en=False, sched_start="00:00", sched_stop="06:00", extras={})
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: new))
    dlg._browse()
    shown = [l.text() for l in dlg.findChildren(QLabel) if l.parent() is not None]
    assert new in shown and old not in shown, shown[:5]
    assert dlg.values()["save_dir"] == new
    dlg.deleteLater()
