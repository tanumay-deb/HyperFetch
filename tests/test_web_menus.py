"""The web page's sort and card menus work from the keyboard.

Both were marked role="menu" - which promises arrow keys and menu items -
while holding plain buttons, and opening one left focus on the button that
opened it. The card menu sits after the whole list, so a keyboard user had
to Tab past every card to reach it (WCAG 2.4.3). Now they are plain lists of
buttons: focus goes in as one opens and back to its button as it closes.
"""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSDOM = os.path.join(ROOT, "chrome_ext", "test", "node_modules", "jsdom")


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_ci_runs_the_page_check_where_jsdom_is():
    """These page checks need jsdom, which only CI's extension job installs:
    the test jobs skipped them (audit finding 1, 2026-12-09)."""
    ci = _read(".github", "workflows", "ci.yml")
    assert "node tests/web_menus.js chrome_ext/test ." in ci


def test_the_menus_promise_nothing_they_do_not_do():
    page = _read("web", "index.html")
    assert 'role="menu"' not in page and 'aria-haspopup="true"' not in page
    js = _read("web", "app.js")
    assert js.count('m.querySelector("button")?.focus()') == 2     # in, for both menus
    assert 'else if (inside) $("sortBtn").focus();' in js          # back, sort
    assert "cardMenuFrom.focus()" in js                            # back, card


@pytest.mark.skipif(not (shutil.which("node") and os.path.isdir(JSDOM)),
                    reason="needs node and chrome_ext/test's npm install")
def test_focus_goes_in_and_comes_back_in_a_real_page():
    r = subprocess.run(["node", os.path.join(ROOT, "tests", "web_menus.js"),
                        os.path.join(ROOT, "chrome_ext", "test"), ROOT],
                       capture_output=True, text=True, timeout=60)
    out = r.stdout
    assert r.returncode == 0, r.stderr                      # it checks itself (CI runs it so)
    assert "sort open: menu shown true focus -> Added" in out
    assert "sort Esc: hidden true focus -> sortBtn" in out
    assert "card menu open: shown true focus -> Resume" in out
    assert "card menu Esc: hidden true focus -> more" in out
