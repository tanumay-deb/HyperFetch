"""The Microsoft Store copy's privacy page (docs/privacy-store.html).

The Store copy does not ask GitHub for updates (the Store updates it) and has
no survey after uninstalling (a package runs nothing at uninstall), and
Windows keeps its files in a folder of its own. Everything else it does is the
desktop application's, so its page is docs/privacy.html with exactly the
changes below (specs/2026-12-15-microsoft-store-design.md, item 7). A change
to privacy.html fails this test until the Store page has it too: rebuild it with

    python -c "import sys; sys.path.insert(0, 'tests'); import test_store_privacy as t; t.write()"
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, "docs", "privacy.html")
STORE_PAGE = os.path.join(ROOT, "docs", "privacy-store.html")
STORE_UPDATED = "24 December 2026"

UPDATE_CHECK = '''      <li><strong>GitHub</strong>, to ask what the newest version is: when
      the application starts and once a day while it runs (Settings → General
      → "Check for updates automatically", on by default), and when you press
      Check for Updates. The request says nothing about you or your downloads;
      GitHub sees your IP address, as any site you open does. The update
      itself is downloaded from GitHub when you ask for it.</li>
'''
# (what privacy.html says, what the Store page says instead)
CHANGES = [
    ('''  <p>The application does its work on your computer. It keeps its data in
  <code>%APPDATA%\\HyperFetch\\</code>:</p>''',
     '''  <p>The application does its work on your computer. It keeps its data in
  <code>%APPDATA%\\HyperFetch\\</code> (for the Microsoft Store copy, Windows
  keeps it in a folder of its own and removes it when you uninstall the
  application):</p>'''),
    (UPDATE_CHECK, ""),
    ('''  <p>It listens on <code>127.0.0.1</code>''',
     '''  <p>It does not ask GitHub for new versions: the Microsoft Store updates
  it.</p>

  <p>It listens on <code>127.0.0.1</code>'''),
    ('''  bar, and in Settings → About) and, after a normal uninstall, the
  uninstaller open a short Google Form''',
     '''  bar, and in Settings → About) opens a short Google Form'''),
]


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def store_version(html):
    """privacy.html as the Store copy's page."""
    html, n = re.subn(r'<p class="sub">.*?</p>',
                      '<p class="sub">Browser extension for Chrome, Edge and Firefox, and '
                      'the desktop application from the Microsoft Store · Last updated %s</p>'
                      % STORE_UPDATED, html, count=1, flags=re.S)
    assert n == 1, "privacy.html has no subtitle line"
    for old, new in CHANGES:
        assert html.count(old) == 1, "privacy.html no longer says: " + old[:70]
        html = html.replace(old, new)
    return html


def write():
    with open(STORE_PAGE, "w", encoding="utf-8", newline="") as f:
        f.write(store_version(_read(PAGE)))


def test_the_store_page_is_privacy_html_with_the_store_changes():
    assert _read(STORE_PAGE) == store_version(_read(PAGE))


def test_the_store_page_promises_no_update_check_and_no_uninstall_survey():
    text = _read(STORE_PAGE)
    assert "Check for updates automatically" not in text
    assert "uninstaller" not in text
    assert "the Microsoft Store updates" in text
    assert "Send feedback" in text                   # the in-app link is still there


def test_the_store_page_still_says_what_the_app_does_with_provider_blocks():
    """"Get past provider blocks" stays in the Store copy (the user, 2026-12-16),
    so its Cloudflare lookups stay on the page."""
    assert '"Get past provider blocks"' in " ".join(_read(STORE_PAGE).split())
