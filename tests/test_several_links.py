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
