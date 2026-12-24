"""The window follows Windows' own display settings for people who need them.

Until 2026-12-06 it followed neither: every size is pinned in px, so Windows'
Text size (Accessibility -> Text size, up to 225 %) changed nothing, and a
contrast theme was painted over with the app's own palette and accent.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gui2 import palette as P

BLACK_THEME = {"window": "#000000", "text": "#ffffff", "highlight": "#1aebff",
               "highlight_text": "#000000", "gray": "#3ff23f", "link": "#ffff00"}


def test_windows_text_size_grows_every_word_and_the_sidebar(monkeypatch):
    from gui2 import sidebar
    monkeypatch.setattr(P, "FONT_SCALE", P.FONT_SCALE)        # put back after
    monkeypatch.setattr(P, "windows_text_scale", lambda: 1.5)
    assert P.set_font_scale("Medium") == 1.5
    assert P.fpx(10) == "15px"
    assert sidebar.wide_width() == 390                        # 260 x 1.5: the words fit
    assert P.set_font_scale("Large") == 1.2 * 1.5             # times the app's own setting


def test_the_status_bar_grows_with_the_words(monkeypatch):
    from gui2.status_bar import StatusBar
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(P, "FONT_SCALE", 2.0)
    assert StatusBar().height() == 48


def test_a_windows_contrast_theme_is_used_and_let_go(monkeypatch):
    monkeypatch.setattr(P, "high_contrast", lambda: BLACK_THEME)
    try:
        assert P.set_theme("light") == "dark"                 # by the contrast theme's window
        c = P.COLORS
        assert (c["bg"], c["text"], c["muted"]) == ("#000000", "#ffffff", "#ffffff")
        assert (c["accent_fill"], c["on_accent"]) == ("#1aebff", "#000000")
        P.set_accent("orange")                                # the app's accent waits
        assert c["accent"] == "#1aebff"
        monkeypatch.setattr(P, "high_contrast", lambda: None)
        P.set_theme("dark")
        assert P.COLORS["accent"] != "#1aebff"                # its highlight did not stay
    finally:
        monkeypatch.setattr(P, "high_contrast", lambda: None)
        P.set_theme("dark"); P.set_accent("purple")


def test_a_cards_bar_takes_its_colour_as_it_paints(monkeypatch):
    import task as T
    from gui2.download_card import DownloadCardWidget
    QApplication.instance() or QApplication([])
    t = T.DownloadTask("https://example.invalid/a.zip", "a.zip", filename="a.zip")
    t.status = T.PAUSED
    card = DownloadCardWidget(t, 1)
    monkeypatch.setitem(P.COLORS, "warning", "#123456")       # a theme set after import
    card.update_task(t, 0.0)
    assert "#123456" in card.bar.styleSheet()


def test_the_chosen_accent_outlives_a_contrast_theme(monkeypatch):
    """Under a contrast theme the painted accent is the theme's highlight, and
    every save looked the chosen one up by that colour, found none and wrote
    "purple" over it: green was lost after one session with a contrast theme
    (B35)."""
    import inspect
    from gui2.app import DownloadAppV2
    from gui2.app_settings import SettingsMixin
    try:
        P.set_accent("green")
        monkeypatch.setattr(P, "high_contrast", lambda: BLACK_THEME)
        P.set_theme("dark")
        P.set_accent(P.COLORS["accent"])          # what a settings apply does with it
        assert P.chosen_accent() == "green"
        P.set_accent("orange")                    # picked while the contrast theme is on
        assert P.chosen_accent() == "orange" and P.COLORS["accent"] == "#1aebff"
    finally:
        monkeypatch.setattr(P, "high_contrast", lambda: None)
        P.set_theme("dark"); P.set_accent("purple")
    assert '"accent": palette.chosen_accent()' in inspect.getsource(SettingsMixin._save_settings)
    assert "palette.chosen_accent()" in inspect.getsource(DownloadAppV2._open_settings)
