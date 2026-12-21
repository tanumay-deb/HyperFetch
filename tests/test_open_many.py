"""Several .torrent files at once: opened together from Explorer, dropped on
the window, or picked in Open Torrent (asked 2026-12-01: "if i select 20 and
click open it doesnt")."""
import os


def test_explorer_offers_open_for_more_than_fifteen_torrent_files():
    """Explorer hides a verb with no MultiSelectModel once more than 15
    items are selected, and Enter then does nothing."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    iss = open(os.path.join(here, "installer.iss"), encoding="utf-8").read()
    line = [ln for ln in iss.splitlines()
            if 'HyperFetch.torrent\\shell\\open"' in ln and "MultiSelectModel" in ln]
    assert line, "the Open verb has no MultiSelectModel"
    assert 'ValueData: "Player"' in line[0] and "Tasks: assoc" in line[0]


# ---- opened together: gathered, added as they are, one toast --------------
import types
from collections import deque

from test_torrent_duplicates import _Box, window  # noqa: F401,E402


def test_a_file_opened_from_explorer_is_marked_as_such(tmp_path):
    from api_server import create_app
    pend = deque()
    c = create_app(types.SimpleNamespace(tasks=[]), str(tmp_path), pending=pend,
                   token="S").test_client()
    assert c.post("/open", json={"target": "C:/x/a.torrent"},
                  headers={"X-HyperFetch-Token": "S"}).status_code == 200
    assert pend[0].get("opened") is True


def test_files_opened_together_are_gathered_into_one_add():
    """Each file starts its own process, which hands it over: they come a
    second or two apart, so the window gathers them before adding."""
    from gui2.app import DownloadAppV2
    got, asked = [], []
    win = types.SimpleNamespace(
        pending=deque({"url": "C:/t/%d.torrent" % i, "filename": "", "headers": {},
                       "opened": True} for i in range(3)),
        _add_many=lambda urls, **k: got.append(list(urls)),
        _add_download=lambda *a, **k: asked.append(a))
    DownloadAppV2._drain_pending(win)
    assert got == [] and asked == [], "added before the rest could come"
    win.pending.extend({"url": "C:/t/%d.torrent" % i, "filename": "", "headers": {},
                        "opened": True} for i in range(3, 5))
    DownloadAppV2._drain_pending(win)
    assert got == []
    win._opened_at -= 60                     # quiet for long enough
    DownloadAppV2._drain_pending(win)
    assert got == [["C:/t/%d.torrent" % i for i in range(5)]] and asked == []


def test_several_at_once_are_added_without_a_box_each(window, tmp_path):
    from gui2.app import DownloadAppV2
    window.save_dir = str(tmp_path)
    window._extras["skip_new_download_dialog"] = False   # the dialog is on, as by default
    magnets = ["magnet:?xt=urn:btih:" + c * 40 for c in "abc"]
    DownloadAppV2._add_many(window, magnets)
    assert len(window.added) == 3
    assert _Box.shown == []
    assert [t[1:] for t in window.toasts] == [("Added", "3 downloads")]


def _qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_every_file_dropped_on_the_window_is_added(tmp_path):
    """dropEvent took the first of the files dropped and nothing else."""
    _qapp()
    from PySide6.QtCore import QMimeData, QUrl
    from gui2.app import DownloadAppV2
    paths = [str(tmp_path / ("%d.torrent" % i)) for i in range(3)]
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert [os.path.normcase(os.path.normpath(u)) for u in got] == \
        [os.path.normcase(os.path.normpath(p)) for p in paths]


def test_a_link_dragged_from_a_browser_is_still_added():
    _qapp()
    from PySide6.QtCore import QMimeData, QUrl
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setUrls([QUrl("https://example.test/f.zip")])
    md.setText("https://example.test/f.zip")
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == ["https://example.test/f.zip"]


def test_open_torrent_takes_several_files(monkeypatch):
    """The picker took one file."""
    _qapp()
    from PySide6 import QtWidgets
    from gui2.app import DownloadAppV2
    picked = ["C:/t/a.torrent", "C:/t/b.torrent", "C:/t/c.torrent"]
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileNames",
                        staticmethod(lambda *a, **k: (picked, "")))
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: (picked[0], "")))
    got = []
    win = types.SimpleNamespace(save_dir="C:/t",
                                _add_many=lambda urls, **k: got.extend(urls),
                                _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2._quick_action(win, "torrent")
    assert got == picked


def test_a_dragged_link_keeps_its_encoding():
    """QUrl.toString() decodes %20 to a space: the same link then read as
    another one, and the list's duplicate check let it in twice."""
    _qapp()
    from PySide6.QtCore import QMimeData, QUrl
    from gui2.app import DownloadAppV2
    link = "https://x.test/a%20b/f%C3%A9.zip?sig=a%2Bb%3D&e=1"
    md = QMimeData()
    md.setUrls([QUrl(link)])
    md.setText(link)
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == [link]


def test_one_file_opened_alone_is_added_after_a_second():
    """Gathering held a single double-clicked .torrent 2 s before its box."""
    from gui2.app import DownloadAppV2
    got = []
    win = types.SimpleNamespace(
        pending=deque([{"url": "C:/t/one.torrent", "filename": "", "headers": {}, "opened": True}]),
        _add_many=lambda urls, **k: got.append(list(urls)),
        _add_download=lambda *a, **k: None)
    DownloadAppV2._drain_pending(win)
    win._opened_at -= 1.05
    DownloadAppV2._drain_pending(win)
    assert got == [["C:/t/one.torrent"]]


def test_the_toast_counts_what_was_added_not_what_came(window, tmp_path):
    """Twenty opened with two already in the list said "20 downloads"."""
    from gui2.app import DownloadAppV2
    window.save_dir = str(tmp_path)
    magnets = ["magnet:?xt=urn:btih:" + c * 40 for c in "abc"]
    window.add(magnets[0])                       # already in the list
    window.toasts.clear()
    DownloadAppV2._add_many(window, magnets)
    assert len(window.added) == 3
    said = [t[1:] for t in window.toasts]
    assert ("Added", "2 downloads") in said and ("Added", "3 downloads") not in said
    assert any(t[0] == "Already in the list" for t in said)


def test_files_that_are_not_torrents_are_not_added_from_a_drop(tmp_path):
    """Five .mp4 files dropped by mistake became five downloads of a path on
    this PC, each failing (audit, 2026-12-01)."""
    _qapp()
    from PySide6.QtCore import QMimeData, QUrl
    from gui2.app import DownloadAppV2
    paths = [str(tmp_path / n) for n in ("a.torrent", "clip.mp4", "notes.txt", "B.TORRENT")]
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    got, said = [], []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: said.append(a[1:])),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert [os.path.basename(u) for u in got] == ["a.torrent", "B.TORRENT"]
    assert said and "torrent" in said[0][1].lower()


def test_the_file_the_app_starts_with_joins_the_rest():
    """With HyperFetch closed, twenty files opened at once: the first starts
    it and went to New Download by itself, the other nineteen in one toast."""
    import inspect
    import gui2.app as app_mod
    from gui2.app import DownloadAppV2
    got, asked = [], []
    win = types.SimpleNamespace(pending=deque(),
                                _add_many=lambda urls, **k: got.append(list(urls)),
                                _add_download=lambda *a, **k: asked.append(a))
    DownloadAppV2._open_at_start(win, "C:/t/00.torrent")
    win.pending.extend({"url": "C:/t/%02d.torrent" % i, "filename": "", "headers": {},
                        "opened": True} for i in range(1, 20))
    DownloadAppV2._drain_pending(win)
    win._opened_at -= 60
    DownloadAppV2._drain_pending(win)
    assert asked == [] and got == [["C:/t/%02d.torrent" % i for i in range(20)]]
    assert "win._open_at_start(t)" in inspect.getsource(app_mod.run_v2)


def test_a_drop_of_only_other_files_adds_nothing():
    """Qt fills a file drop's text with the files' addresses: with every
    file left out, the text fallback added one download of
    "file:///…/clip.mp4\nfile:///…/b.mp4" (review, 2026-12-01)."""
    _qapp()
    from PySide6.QtCore import QMimeData, QUrl
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile("C:/v/clip.mp4"), QUrl.fromLocalFile("C:/v/b.mp4")])
    got, said = [], []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: said.append(a[1:])),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert [u for u in got if u] == [] and said


def test_a_link_dragged_as_text_is_still_added():
    _qapp()
    from PySide6.QtCore import QMimeData
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setText("  https://example.test/f.zip ")
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == ["https://example.test/f.zip"]


def test_links_dropped_as_text_are_added_each():
    """A selection of two links (from a chat or a page) comes as plain text,
    one a line; it was added as one address with a line break in it, which
    failed (audit finding 2, 2026-12-09)."""
    _qapp()
    from PySide6.QtCore import QMimeData
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setText("https://x.test/a.zip\r\nhttps://y.test/b.iso \n")
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == ["https://x.test/a.zip", "https://y.test/b.iso"]


def test_only_the_links_of_a_dropped_sentence_are_added():
    """A sentence dropped on the window became one download a word: "see
    this file <link> thanks" made five, four of them failing (sweep,
    2026-12-18)."""
    _qapp()
    from PySide6.QtCore import QMimeData
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setText("see this file https://example.test/f.zip thanks\n"
               "and magnet:?xt=urn:btih:" + "a" * 40 + " too")
    got, said = [], []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: said.append(a[1:])),
        _add_many=lambda urls, **k: got.extend(u for u in urls if u),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == ["https://example.test/f.zip", "magnet:?xt=urn:btih:" + "a" * 40]
    md.setText("just some words")
    got.clear()
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == [] and said and "link" in said[-1][1].lower()


def test_a_link_in_a_sentence_loses_the_sentences_punctuation():
    """"get it here: <link>." was added with the full stop, and a link in
    brackets was not added at all (review, 2026-12-21)."""
    _qapp()
    from PySide6.QtCore import QMimeData
    from gui2.app import DownloadAppV2
    md = QMimeData()
    md.setText("get it here: https://x.test/f.zip. Or the mirror "
               "(https://y.test/g.zip), <https://z.test/a.iso>! "
               "\"https://w.test/b.7z\", https://en.test/wiki/Foo_(bar)")
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == ["https://x.test/f.zip", "https://y.test/g.zip", "https://z.test/a.iso",
                   "https://w.test/b.7z", "https://en.test/wiki/Foo_(bar)"]


def test_a_word_ending_in_torrent_is_a_link_only_as_a_file_here(tmp_path):
    """"grab ubuntu.torrent from the site" added "ubuntu.torrent", a file
    nobody has, which failed; the clipboard watcher took a .torrent name
    copied in Explorer for a link the same way (review, 2026-12-21)."""
    _qapp()
    from PySide6.QtCore import QMimeData
    from gui2.app import DownloadAppV2
    real = tmp_path / "a.torrent"
    real.write_bytes(b"d4:infod4:name1:aee")
    assert not DownloadAppV2._looks_like_url("ubuntu.torrent")
    assert DownloadAppV2._looks_like_url(str(real))
    assert DownloadAppV2._looks_like_url("https://x.test/ubuntu.torrent")
    md = QMimeData()
    md.setText("grab ubuntu.torrent from the site, or %s" % real)
    got = []
    win = types.SimpleNamespace(
        _drag_overlay=types.SimpleNamespace(hide=lambda: None),
        _toasts=types.SimpleNamespace(show=lambda *a, **k: None),
        _add_many=lambda urls, **k: got.extend(urls),
        _add_download=lambda url, *a, **k: got.append(url))
    DownloadAppV2.dropEvent(win, types.SimpleNamespace(mimeData=lambda: md))
    assert got == [str(real)]


def test_every_file_on_the_command_line_is_a_target():
    """The Store package opens several .torrent files with ONE start, all of
    them as arguments (MultiSelectModel Player); only the first was taken."""
    import main
    argv = ["HyperFetch.exe", "-v", "C:/t/a.torrent", "magnet:?xt=urn:btih:1&dn=x y",
            "C:/t/b.TORRENT", "C:/t/c.txt"]
    assert main._open_targets(argv) == ["C:/t/a.torrent", "magnet:?xt=urn:btih:1&dn=x y",
                                        "C:/t/b.TORRENT"]
    assert main._open_targets(["HyperFetch.exe"]) == []


def test_a_running_app_is_handed_every_file(monkeypatch):
    import sys
    import main
    handed = []
    monkeypatch.setattr(main, "_handoff", lambda t: handed.append(t) or True)
    monkeypatch.setattr(sys, "argv", ["HyperFetch.exe", "C:/t/a.torrent", "C:/t/b.torrent",
                                      "magnet:?xt=urn:btih:2"])
    assert main.main() == 0
    assert handed == ["C:/t/a.torrent", "C:/t/b.torrent", "magnet:?xt=urn:btih:2"]
