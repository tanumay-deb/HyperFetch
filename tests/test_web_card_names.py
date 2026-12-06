"""Each web card's controls name their file.

Every card's checkbox was "Select this download", every progress bar had no
name, and every card's buttons read "Resume", "Remove from list": twenty
cards sounded alike to a screen reader (2026-12-06, WCAG 2.4.6 / 4.1.2).
"""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSDOM = os.path.join(ROOT, "chrome_ext", "test", "node_modules", "jsdom")


def test_the_names_are_set_from_the_file():
    js = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
    assert 'c.pick.setAttribute("aria-label", "Select " + name);' in js
    assert 'c.track.setAttribute("aria-label", name);' in js
    assert 'b.setAttribute("aria-label", b.title + " " + name);' in js
    assert '+ "|" + name;' in js                 # a rename gives the buttons the new name


@pytest.mark.skipif(not (shutil.which("node") and os.path.isdir(JSDOM)),
                    reason="needs node and chrome_ext/test's npm install")
def test_in_a_real_page():
    out = subprocess.run(["node", os.path.join(ROOT, "tests", "web_menus.js"),
                          os.path.join(ROOT, "chrome_ext", "test"), ROOT],
                         capture_output=True, text=True, timeout=60).stdout
    assert "card names: Select a.zip | a.zip | Resume a.zip, Remove from list a.zip, More actions a.zip" in out
