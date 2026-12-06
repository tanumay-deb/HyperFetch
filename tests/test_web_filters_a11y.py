"""The web page says which filter is on, to the eye and to a screen reader.

The picked state chip and category were a class: a colour to the eye
(WCAG 1.4.1) and nothing to a screen reader (4.1.2). Chips carry
aria-pressed, the category aria-current, the sort's key aria-current, and a
picked chip is bold.
"""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSDOM = os.path.join(ROOT, "chrome_ext", "test", "node_modules", "jsdom")


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_the_state_is_written_where_it_is_kept():
    page, js, css = _read("web", "index.html"), _read("web", "app.js"), _read("web", "style.css")
    assert page.count('aria-pressed="') == 5 and 'data-state="all" aria-pressed="true"' in page
    assert 'c.setAttribute("aria-pressed", String(c === b));' in js
    assert 'r.setAttribute("aria-current", "true")' in js
    assert 'if (key === sortKey) b.setAttribute("aria-current", "true");' in js
    assert "font-weight: 700; }" in css.split(".chip.is-on", 1)[1].split("\n", 1)[0]


@pytest.mark.skipif(not (shutil.which("node") and os.path.isdir(JSDOM)),
                    reason="needs node and chrome_ext/test's npm install")
def test_in_a_real_page():
    out = subprocess.run(["node", os.path.join(ROOT, "tests", "web_menus.js"),
                          os.path.join(ROOT, "chrome_ext", "test"), ROOT],
                         capture_output=True, text=True, timeout=60).stdout
    assert "chips pressed: all=false active=false paused=true done=false failed=false" in out
    assert "nav current: " in out and "nav current: \n" not in out
