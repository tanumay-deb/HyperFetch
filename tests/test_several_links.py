"""Several links in New Download, up to 10 (asked 2026-12-26 "6", kind B
"a list of links", approach A 2027-01-01)."""
import os
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import utils

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


def _qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# ---- one link finder ---------------------------------------------------
def test_links_in_takes_lines_spaces_and_sentences():
    text = "see https://a.test/1.zip, and (https://a.test/2.zip).\n" + MAGNET
    assert utils.links_in(text) == ["https://a.test/1.zip", "https://a.test/2.zip", MAGNET]


def test_links_in_keeps_a_bracket_the_link_opened():
    assert utils.links_in("(https://w.test/wiki/Foo_(bar))") == ["https://w.test/wiki/Foo_(bar)"]


def test_links_in_counts_a_repeat_once():
    """Ten links and a repeat of one are ten: counted twice it would be
    refused as eleven."""
    assert utils.links_in("https://a.test/1.zip https://a.test/1.zip") == ["https://a.test/1.zip"]


def test_links_in_takes_a_torrent_only_as_a_file(tmp_path):
    assert utils.links_in("ubuntu.torrent") == []
    f = tmp_path / "a.torrent"
    f.write_bytes(b"d4:infod4:name1:aee")
    assert utils.links_in(str(f)) == [str(f)]


def test_links_text(tmp_path):
    assert (utils.links_text("get https://a.test/1.zip and https://a.test/2.zip")
            == "https://a.test/1.zip\nhttps://a.test/2.zip")
    assert utils.links_text("nothing here") == ""
    d = tmp_path / "my files"
    d.mkdir()
    f = d / "a b.torrent"                 # a path may hold spaces
    f.write_bytes(b"d4:infod4:name1:aee")
    assert utils.links_text(str(f)) == str(f)


def test_new_download_prefills_every_copied_link():
    from gui2.app import DownloadAppV2
    app = _qapp()
    got = []
    win = types.SimpleNamespace(_looks_like_url=DownloadAppV2._looks_like_url,
                                _add_download=lambda url, *a, **k: got.append(url))
    app.clipboard().setText("get https://a.test/1.zip and https://a.test/2.zip")
    DownloadAppV2._new_download(win)
    app.clipboard().setText("hello")
    DownloadAppV2._new_download(win)
    assert got == ["https://a.test/1.zip\nhttps://a.test/2.zip", ""]


# ---- the dialog ----------------------------------------------------------
def _dlg(url="", **kw):
    from PySide6.QtWidgets import QWidget
    from gui2.dialogs.new_download import NewDownloadDialog
    _qapp()
    host = QWidget()
    d = NewDownloadDialog(host, "E:/HyperFetch", ["Main", "Night"], 8, url=url, **kw)
    d._host_ref = host
    return d


def _links(n):
    return "\n".join("https://a.test/%d.zip" % i for i in range(n))


def test_one_link_is_as_before():
    d = _dlg(url="https://x/a.zip")
    assert d.links() == ["https://x/a.zip"]
    assert d.name_edit.isEnabled()
    assert d.links_note.isHidden()
    assert d.values()["links"] == []


def test_several_links_are_counted_and_share_the_settings():
    d = _dlg()
    d.url_edit.setText(_links(3))
    assert d.links_note.text() == "3 links" and not d.links_note.isHidden()
    assert not d.name_edit.isEnabled() and not d.use_ytdlp.isEnabled()
    assert d.name_edit.placeholderText() == "Named from each link"
    assert d.values()["links"] == _links(3).split("\n")
    assert d.dl.isEnabled()


def test_more_than_ten_is_refused_in_words():
    """Cut to the first 10, the user would have to find which were left."""
    d = _dlg()
    d.url_edit.setText(_links(13))
    assert d.links_note.text() == "Only 10 links at a time - 13 pasted"
    assert not d.dl.isEnabled()
    d.url_edit.setText(_links(10))
    assert d.dl.isEnabled() and d.links_note.text() == "10 links"


def test_the_magnet_tab_is_not_blocked_by_links_left_on_the_url_tab():
    from gui2.dialogs.new_download import MAGNET_TAB
    d = _dlg()
    d.url_edit.setText(_links(13))
    d.tabs.setCurrentIndex(MAGNET_TAB)
    assert d.dl.isEnabled()
    assert d.values()["links"] == []


def test_several_links_ask_no_server_for_a_name():
    d = _dlg()
    d.url_edit.setText(_links(2))
    gen = d._probe_gen
    d._start_name_probe()
    assert d._probe_gen == gen, "asked a server for the name of several links"


def test_several_links_open_on_the_url_tab():
    """A copied magnet followed by a link went to the Magnet tab, both in its
    one-line box."""
    from gui2.dialogs.new_download import URL_TAB
    d = _dlg(url=MAGNET + "\nhttps://x/a.zip")
    assert d.tabs.currentIndex() == URL_TAB
    assert d.links() == [MAGNET, "https://x/a.zip"]


def test_the_link_box_grows_and_tab_moves_on():
    d = _dlg()
    d.url_edit.setText(_links(1))
    one = d.url_edit.height()
    d.url_edit.setText(_links(4))
    four = d.url_edit.height()
    d.url_edit.setText(_links(6))
    six = d.url_edit.height()
    d.url_edit.setText(_links(20))
    assert one < four <= six and d.url_edit.height() <= six
    assert d.url_edit.tabChangesFocus(), "Tab typed a tab character"


def test_paste_brings_every_link():
    app = _qapp()
    d = _dlg()
    app.clipboard().setText("see https://a/1 and https://a/2")
    d._paste()
    assert d.url_edit.text() == "https://a/1\nhttps://a/2"
    app.clipboard().setText("plain words")
    d._paste()
    assert d.url_edit.text() == "plain words"          # as today


def test_the_hint_for_several_links():
    d = _dlg()
    d.url_edit.setText(_links(2))
    d.cat.setCurrentText("Auto")
    d._update_dest_hint()
    assert d.dest_hint.text() == "Each is saved in the folder for its type."
    d.cat.setCurrentText("Video")
    assert d.dest_hint.text() == "Saved to:  " + os.path.join("E:/HyperFetch", "Video")


def test_the_link_box_shows_its_lines_whole_in_the_apps_style():
    """With the app's padding the box showed one and a half of three lines,
    and a scroll bar (seen off screen, 2027-01-01)."""
    from PySide6.QtWidgets import QWidget
    from gui2 import palette
    from gui2.dialogs.new_download import NewDownloadDialog
    app = _qapp()
    host = QWidget()
    host.setStyleSheet(palette.qss())
    for n in (1, 3, 5):
        d = NewDownloadDialog(host, "E:/HyperFetch", ["Main"], 8, url=_links(n))
        d.show()
        app.processEvents()
        box = d.url_edit
        need = n * box.fontMetrics().lineSpacing() + 2 * box.document().documentMargin()
        assert box.viewport().height() >= need, "%d lines do not fit" % n
        d.close()


# ---- the window adds each link ------------------------------------------
from test_torrent_duplicates import window  # noqa: E402,F401


def _finish(window, v, url=""):
    from PySide6.QtWidgets import QDialog
    dlg = types.SimpleNamespace(_add_ctx=(url or v["url"], "", True, "", ""), values=lambda: v,
                                setParent=lambda *a: None, deleteLater=lambda: None)
    window._add_dialogs = [dlg]
    window._on_new_download_finished(QDialog.Accepted)


def _answers(window, tmp_path, links):
    v = window._quick_values(links[0] if links else "https://a.test/1.zip", "", None)
    v.update(url="\n".join(links), links=links, save_dir=str(tmp_path), connections=4,
             yt_format="b[height<=720]", headers={"Referer": "https://ref.test/"},
             skip_dialog=False, start_now=False, suggested="", use_ytdlp=True)
    return v


LINKS = ["https://a.test/1.zip", "https://a.test/2.iso", "https://www.youtube.com/watch?v=abc"]


def test_several_links_are_each_added_with_the_dialogs_answers(window, tmp_path):
    window.save_dir = str(tmp_path / "default")
    _finish(window, _answers(window, tmp_path, LINKS))
    assert [t.url for t in window.added] == LINKS
    assert [t.filename for t in window.added[:2]] == ["1.zip", "2.iso"]
    # the tick the dialog kept for the video link is not every link's
    assert [bool(t.use_ytdlp) for t in window.added] == [False, False, True]
    for t in window.added:
        assert os.path.dirname(t.save_path).startswith(str(tmp_path)), t.save_path
        assert not t.save_path.startswith(window.save_dir)
        assert t.headers.get("Referer") == "https://ref.test/"
        assert t.connections == 4
    assert window.added[0].headers is not window.added[1].headers
    assert window.toasts[-1] == ("info", "Added", "3 downloads")


def test_a_link_already_listed_is_not_added_again(window, tmp_path):
    window.save_dir = str(tmp_path)
    window.add(LINKS[0])
    window.toasts.clear()
    _finish(window, _answers(window, tmp_path, LINKS))
    assert [t.url for t in window.added] == [LINKS[0]] + LINKS[1:]
    said = [t[1:] for t in window.toasts]
    assert any(t[0] == "Already in the list" for t in said)
    assert said[-1] == ("Added", "2 downloads")


def test_one_link_still_goes_the_old_way(window, tmp_path):
    window.save_dir = str(tmp_path)
    v = _answers(window, tmp_path, [])
    v.update(url="https://a.test/only.zip", links=[], use_ytdlp=False)
    _finish(window, v)
    assert [t.url for t in window.added] == ["https://a.test/only.zip"]
    assert not any(t[1] == "Added" for t in window.toasts)


def test_the_dialog_shrinks_back_when_links_are_removed():
    """Five links, then one: the window kept the five's height and the box
    sat in a gap (seen off screen, 2027-01-01)."""
    from PySide6.QtWidgets import QWidget
    from gui2 import palette
    from gui2.dialogs.new_download import NewDownloadDialog
    app = _qapp()
    host = QWidget()
    host.setStyleSheet(palette.qss())
    d = NewDownloadDialog(host, "E:/HyperFetch", ["Main"], 8, url=_links(1))
    d.show()
    app.processEvents()
    width = d.width()
    d.url_edit.setText(_links(5))
    app.processEvents()
    five = d.height()
    d.url_edit.setText(_links(1))
    app.processEvents()
    assert d.height() < five
    assert d.height() == d.sizeHint().height(), "a gap is left around the box"
    assert d.width() == width
    d.close()


def test_typing_keeps_a_height_the_user_gave_the_window():
    from PySide6.QtWidgets import QWidget
    from gui2.dialogs.new_download import NewDownloadDialog
    app = _qapp()
    host = QWidget()
    d = NewDownloadDialog(host, "E:/HyperFetch", ["Main"], 8, url="https://a.test/0.zip")
    d.show()
    app.processEvents()
    d.resize(d.width(), d.height() + 120)
    app.processEvents()
    tall = d.height()
    d.url_edit.setText("https://a.test/0.zi")           # a key, same number of lines
    app.processEvents()
    assert d.height() == tall
    d.close()
