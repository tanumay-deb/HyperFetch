"""With Windows' Animation effects off, nothing in the window moves on its own.

Off is asked for by people whom motion makes ill or distracts; until
2026-12-06 the window slid its drawer and sidebar, faded cards and toasts in,
animated its switches and threw confetti all the same.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gui2 import palette as P


def test_every_animation_is_cut_to_nothing_when_windows_says_so(monkeypatch):
    import task as T
    from gui.dialogs import AnimatedToggle
    from gui2.download_card import DownloadCardWidget
    from gui2.dialogs import complete
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(P, "animations_on", lambda: False)
    monkeypatch.setattr(complete, "animations_on", lambda: False)
    import gui2.download_card as dc
    monkeypatch.setattr(dc, "animations_on", lambda: False)
    assert P.motion(260) == 0
    assert AnimatedToggle().anim.duration() == 0
    t = T.DownloadTask("https://example.invalid/a.zip", "a.zip", filename="a.zip")
    card = DownloadCardWidget(t, 1)
    card.fade_in()
    assert card.graphicsEffect() is None                     # no fade
    burst = []
    dlg = complete.CompleteDialog(None, t)
    monkeypatch.setattr(dlg.confetti, "burst", lambda: burst.append(1))
    dlg.show(); QApplication.processEvents()
    assert burst == []                                       # no confetti
    dlg.close(); dlg.deleteLater()


def test_and_left_alone_when_animations_are_on(monkeypatch):
    monkeypatch.setattr(P, "animations_on", lambda: True)
    assert P.motion(260) == 260
