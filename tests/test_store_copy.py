"""The Microsoft Store copy does not update itself: the Store does.

specs/2026-12-15-microsoft-store-design.md item 4. A Store user's settings may
come from a GitHub install with "Check for updates automatically" on; it must
not matter.
"""
import os
import time
import types

import pytest

import utils


@pytest.fixture
def store(monkeypatch):
    """store(True) makes this the Store copy, store(False) not."""
    return lambda on: monkeypatch.setattr(utils, "_STORE", on)


def test_store_package_is_false_from_source(store):
    store(None)                         # not asked yet: ask Windows
    assert utils.store_package() is False


def test_store_copy_never_looks_for_an_update(store):
    from gui2.app_update import UpdateMixin
    now = time.time()
    fake = types.SimpleNamespace(_extras={"auto_update_check": True},
                                 _update_started=now - 3600, _update_looked_at=0.0)
    store(False)
    assert UpdateMixin._update_due(fake, now) is True
    store(True)
    assert UpdateMixin._update_due(fake, now) is False


def _settings():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from gui2.dialogs.settings import SettingsDialogV2
    return SettingsDialogV2(None, extras={"settings_show_all": True, "auto_update_check": True},
                            save_dir=".", max_concurrent=3, segments=8, verify_tls=True,
                            pair_token="T", theme="Dark", accent="purple", sched_en=False,
                            sched_start="00:00", sched_stop="06:00")


@pytest.mark.parametrize("on", [True, False])
def test_store_copy_settings_have_no_update_controls(store, on):
    from PySide6.QtWidgets import QLabel, QPushButton
    store(on)
    dlg = _settings()
    try:
        labels = [w.text() for w in dlg.findChildren(QLabel)]
        buttons = [b.text() for b in dlg.findChildren(QPushButton)]
        values = dlg.values()
    finally:
        dlg.deleteLater()
    assert ("Check for updates automatically" in labels) is not on
    assert ("Check for Updates" in buttons) is not on
    assert any("Microsoft Store" in t for t in labels) is on
    assert values["auto_update_check"] is True          # saved as it was, either way
