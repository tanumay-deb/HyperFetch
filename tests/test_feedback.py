"""Send feedback (asked 2026-12-01): the Google Form opened in the browser,
the app's version and the OS filled in. Nothing is sent by the app."""
import os
import re
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import feedback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = ("https://docs.google.com/forms/d/e/1FAIpQLSd_FORM/viewform"
          "?usp=pp_url&entry.1111={version}&entry.2222={os}")


def test_form_url_fills_in_the_version_and_the_os_url_encoded(monkeypatch):
    monkeypatch.setattr(feedback, "FORM_URL", SAMPLE)
    os_name = "Windows-11-10.0.26300-SP0 (x86 & 64/bit #1)"
    monkeypatch.setattr(feedback.platform, "platform", lambda: os_name)
    url = feedback.form_url("2.8.12 beta")
    head, query = url.split("?", 1)
    assert head == SAMPLE.split("?")[0]
    assert " " not in url and "#" not in url, "not URL-encoded"
    got = urllib.parse.parse_qs(query)
    assert got["entry.1111"] == ["2.8.12 beta"]
    assert got["entry.2222"] == [os_name]
    assert got["usp"] == ["pp_url"]


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _about_page():
    from PySide6.QtWidgets import QLabel, QPushButton, QWidget
    from gui2.dialogs import settings_pages

    class About(settings_pages.PageBuilderMixin, QWidget):
        def __init__(self):
            QWidget.__init__(self)
            self.upd_lbl, self.upd_btn = QLabel(), QPushButton()
            self._update_url = ""
    page = About()
    page.held = page._p_about()          # parentless: kept, or its buttons go
    return page


def test_no_form_no_link_and_with_one_both_open_it(qapp, monkeypatch):
    """Empty FORM_URL is the feature off: neither entry point shows."""
    from gui2.status_bar import StatusBar
    monkeypatch.setattr(feedback, "FORM_URL", "")
    assert StatusBar().feedback is None
    assert _about_page().feedback_btn is None

    opened = []
    monkeypatch.setattr(feedback, "FORM_URL", SAMPLE)
    monkeypatch.setattr("webbrowser.open", opened.append)
    bar = StatusBar()
    assert "Send feedback" in bar.feedback.text()
    bar.feedback.click()
    page = _about_page()
    page.feedback_btn.click()
    from gui.theme import APP_VERSION
    assert opened == [feedback.form_url(APP_VERSION)] * 2


def test_the_uninstall_survey_is_the_same_form():
    """installer.iss has the form's link for the uninstall survey: both off,
    or both on one form, its version entry last (the installer adds the
    version) and "What's this about?" set to Uninstalling."""
    iss = open(os.path.join(ROOT, "installer.iss"), encoding="utf-8").read()
    survey = re.search(r'^#define FeedbackUrl "([^"]*)"', iss, re.M).group(1)
    assert "CurUninstallStepChanged" in iss and "not UninstallSilent" in iss
    if not feedback.FORM_URL:
        assert survey == "", "the uninstall survey is on with the app's form off"
        return
    form = re.search(r"/forms/d/e/([^/]+)/", feedback.FORM_URL).group(1)
    assert "/forms/d/e/%s/" % form in survey
    assert "=Uninstalling" in survey and re.search(r"entry\.\d+=$", survey)
    version_entry = re.search(r"(entry\.\d+)=\{version\}", feedback.FORM_URL).group(1)
    assert survey.endswith(version_entry + "=")


def test_windows_11_is_named_11_whatever_the_python(monkeypatch):
    """Windows 11 is NT 10.0, told apart by its build (22000 and up):
    Python before 3.12 named it "Windows-10-10.0.26300-SP0" (the user's PC,
    a source run on 3.11, 2026-12-01)."""
    import types
    monkeypatch.setattr(feedback.sys, "platform", "win32")
    monkeypatch.setattr(feedback.platform, "platform", lambda: "Windows-10-10.0.26300-SP0")
    monkeypatch.setattr(feedback.sys, "getwindowsversion",
                        lambda: types.SimpleNamespace(build=26300), raising=False)
    assert feedback.os_name() == "Windows-11-10.0.26300-SP0"
    monkeypatch.setattr(feedback.platform, "platform", lambda: "Windows-10-10.0.19045-SP0")
    monkeypatch.setattr(feedback.sys, "getwindowsversion",
                        lambda: types.SimpleNamespace(build=19045), raising=False)
    assert feedback.os_name() == "Windows-10-10.0.19045-SP0"     # a real Windows 10


def test_the_status_bar_link_is_reached_by_tab_and_works_from_the_keyboard(qapp, monkeypatch):
    """It was a link in a QLabel: no keyboard focus, so Tab never reached it
    (2026-12-06; Settings -> About's button was the keyboard's only way)."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from gui2.status_bar import StatusBar
    monkeypatch.setattr(feedback, "FORM_URL", SAMPLE)
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    bar = StatusBar()
    assert bar.feedback.focusPolicy() & Qt.TabFocus
    QTest.keyClick(bar.feedback, Qt.Key_Space)
    assert len(opened) == 1
