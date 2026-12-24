"""A .torrent whose file path is a string, or whose name is a number, is
read as no file list - not an error (B41). AttributeError escaped
parse_torrent_files (iterating a byte string gives ints, and an int has no
decode) through place_download (the add, /open, /download), the drawer's
file list and the engine's start, which showed a misleading engine error."""
import os

import torrent
import utils


def _b(s):
    return b"%d:%s" % (len(s), s)


def _write(tmp_path, info):
    p = tmp_path / "bad.torrent"
    p.write_bytes(b"d" + _b(b"info") + info + b"e")
    return str(p)


def test_a_path_written_as_a_string(tmp_path):
    info = (b"d" + _b(b"files") + b"ld" + _b(b"length") + b"i5e" + _b(b"path") + _b(b"a.mkv")
            + b"ee" + _b(b"name") + _b(b"Pack") + b"e")
    p = _write(tmp_path, info)
    assert torrent.parse_torrent_files(p) == []
    utils.place_download(str(tmp_path), p, "bad.torrent")      # no exception


def test_a_name_that_is_a_number(tmp_path):
    p = _write(tmp_path, b"d" + _b(b"length") + b"i5e" + _b(b"name") + b"i42e" + b"e")
    assert torrent.parse_torrent_files(p) == []
    utils.place_download(str(tmp_path), p, "bad.torrent")
