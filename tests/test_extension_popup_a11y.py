"""The extension's popup works with a keyboard and a screen reader.

Its capture switch was a checkbox styled display:none - out of the Tab order
and out of the accessibility tree - with its words ("Auto Capture Links")
outside the label, so it had no name either (2026-12-06). Checked in a real
browser: Tab reaches it, Space flips it, the ring shows.
"""
import os
import re
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _page():
    return open(os.path.join(ROOT, "chrome_ext", "popup.html"), encoding="utf-8").read()


class _Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.text, self._open = {}, {}, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.tags[a["id"]] = (tag, a)
            self._open.append(a["id"])
            self.text.setdefault(a["id"], "")

    def handle_data(self, data):
        for i in self._open:
            self.text[i] += data

    def handle_endtag(self, tag):
        if self._open and self.tags[self._open[-1]][0] == tag:
            self._open.pop()


def test_the_capture_switch_can_be_reached_and_has_a_name():
    page = _page()
    css = re.search(r"\.switch input\s*\{([^}]*)\}", page).group(1)
    assert "display: none" not in css and "display:none" not in css
    assert ".switch input:focus-visible + .slider" in page              # the ring
    p = _Ids(); p.feed(page)
    tag, attrs = p.tags["enabled"]
    said = attrs.get("aria-labelledby")
    assert said and p.text[said].strip() == "Auto Capture Links"


def test_the_token_box_has_a_name_and_the_page_a_language():
    """A placeholder is no name (it goes as the box fills), and a page with no
    language is read in whatever voice the reader guesses (WCAG 3.1.1)."""
    page = _page()
    assert '<html lang="en">' in page
    p = _Ids(); p.feed(page)
    assert "Pairing" in (p.tags["token"][1].get("aria-label") or "")
