"""A .torrent file of the old one's name is not the old torrent (B17).

A torrent added from Downloads\\download.torrent keeps a copy of it and its
infohash. Sites give many torrents one name; the user deletes the file, and
another site's download.torrent lands there. The paused task picked that up
on its next run - another torrent's files in its folder, its own left
behind, and later runs failing "InfoHash ... already registered"."""
import os

import task as T
import torrent
import utils


def _b(s):
    return b"%d:%s" % (len(s), s)


def _torrent(name):
    info = (b"d" + _b(b"length") + b"i5e" + _b(b"name") + _b(name)
            + _b(b"piece length") + b"i16384e" + _b(b"pieces") + _b(b"\0" * 20) + b"e")
    return b"d" + _b(b"announce") + _b(b"http://127.0.0.1:1/announce") + _b(b"info") + info + b"e"


def test_a_new_file_of_the_old_name_is_not_the_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "app_data_dir", lambda: str(tmp_path / "app"))
    os.makedirs(tmp_path / "app", exist_ok=True)
    path = tmp_path / "download.torrent"
    path.write_bytes(_torrent(b"X.iso"))
    t = T.DownloadTask(str(path), str(tmp_path / "Other" / "download.bin"), filename="X.iso")
    t.infohash, kept = torrent.keep_torrent(path.read_bytes())
    path.unlink()
    path.write_bytes(_torrent(b"Y.iso"))            # another site's, same name
    assert torrent.torrent_infohash(str(path)) != t.infohash

    assert torrent.torrent_file_for(t) == kept
    assert torrent.metadata_torrent_path(t) == kept
    assert torrent.TorrentDownloader(t)._torrent_file() == kept
    assert t.infohash == torrent.torrent_infohash(kept)


def test_the_file_it_was_added_from_is_still_used_while_it_is_the_same(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "app_data_dir", lambda: str(tmp_path / "app"))
    os.makedirs(tmp_path / "app", exist_ok=True)
    path = tmp_path / "download.torrent"
    path.write_bytes(_torrent(b"X.iso"))
    t = T.DownloadTask(str(path), str(tmp_path / "download.bin"), filename="X.iso")
    assert torrent.TorrentDownloader(t)._torrent_file() == str(path)   # no infohash yet
    assert t.infohash == torrent.torrent_infohash(str(path))
    assert torrent.torrent_file_for(t) == str(path)
    assert torrent.metadata_torrent_path(t) == str(path)
