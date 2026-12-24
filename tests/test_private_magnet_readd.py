"""A private magnet known to be private is added from its metadata (B19).

A bare magnet is a public torrent to aria2 until its metadata arrives, and
it looks that up on the public DHT. Every fresh add of a private magnet -
after each restart, a stall yield, an engine retry, a tracker change - went
in as a bare magnet although its metadata was kept, announcing a private
infohash and this PC's port to the DHT (BEP 27 says not to)."""
import os

import task as T
import torrent
import utils
from test_aria2d import _FakeDaemon


def _b(s):
    return b"%d:%s" % (len(s), s)


def _meta(private):
    info = (b"d" + _b(b"length") + b"i5e" + _b(b"name") + _b(b"Show.mkv")
            + _b(b"piece length") + b"i16384e" + _b(b"pieces") + _b(b"\0" * 20)
            + (_b(b"private") + b"i1e" if private else b"") + b"e")
    return b"d" + _b(b"announce") + _b(b"https://tracker.example/announce") + _b(b"info") + info + b"e"


def _added(tmp_path, monkeypatch, private):
    monkeypatch.setattr(utils, "app_data_dir", lambda: str(tmp_path / "app"))
    ih, _ = torrent.keep_torrent(_meta(private))
    t = T.DownloadTask("magnet:?xt=urn:btih:%s&dn=Show.mkv" % ih,
                       str(tmp_path / "dl" / "magnet_.bin"), filename="Show.mkv")
    d = _FakeDaemon([])
    td = torrent.TorrentDownloader(t)
    opts = td._add_opts(str(tmp_path / "dl"), td._known_metadata())
    td._rpc_add_new(d, opts)
    return [(m, p) for m, p in d.calls if m in ("aria2.addUri", "aria2.addTorrent")]


def test_a_private_magnet_with_its_metadata_is_added_as_a_torrent(tmp_path, monkeypatch):
    calls = _added(tmp_path, monkeypatch, private=True)
    assert [m for m, _ in calls] == ["aria2.addTorrent"], calls
    assert "pause-metadata" not in calls[0][1][-1]


def test_a_public_magnet_still_goes_in_as_a_magnet(tmp_path, monkeypatch):
    """Its trackers live in the magnet (add_trackers puts new ones there)."""
    calls = _added(tmp_path, monkeypatch, private=False)
    assert [m for m, _ in calls] == ["aria2.addUri"], calls
