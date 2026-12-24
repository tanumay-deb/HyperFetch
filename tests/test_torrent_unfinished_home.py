"""A torrent aria2 has made files for stays in its own folder (B18).

The unfinished-downloads folder is chosen at a torrent's first start "while
nothing of it is on disk" - which was read as 0 bytes downloaded. A run that
finished no piece reads 0 and has still left aria2's files and control file
in the torrent's folder: it started over in the unfinished folder, and when
done could not go home, its old files in the way."""
import os

import task as T
import torrent
import utils


def _left_at_home(final, top):
    os.makedirs(os.path.join(final, top), exist_ok=True)
    with open(os.path.join(final, top, "e01.mkv"), "wb") as f:
        f.truncate(1 << 20)
    open(os.path.join(final, top + ".aria2"), "wb").write(b"\x00\x01" + b"\0" * 40)


def _task(final, top):
    t = T.DownloadTask("magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=" + top,
                       os.path.join(final, "magnet_.bin"), filename=top)
    t.status, t.downloaded = T.DOWNLOADING, 0     # no piece finished yet
    return t


def test_a_torrent_with_files_at_home_goes_on_there(tmp_path, monkeypatch):
    final = str(tmp_path / "Video")
    monkeypatch.setattr(utils, "INCOMPLETE_DIR", str(tmp_path / "Unfinished"))
    _left_at_home(final, "Show.S01")
    td = torrent.TorrentDownloader(_task(final, "Show.S01"))
    td._final_dir = final
    assert td._work_dir() == final and td.t.unfinished_in == ""


def test_one_with_nothing_at_home_starts_in_the_unfinished_folder(tmp_path, monkeypatch):
    final = str(tmp_path / "Video")
    os.makedirs(final)
    monkeypatch.setattr(utils, "INCOMPLETE_DIR", str(tmp_path / "Unfinished"))
    td = torrent.TorrentDownloader(_task(final, "Show.S01"))
    td._final_dir = final
    assert td._work_dir() == str(tmp_path / "Unfinished")
