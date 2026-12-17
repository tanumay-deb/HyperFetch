"""Mirrors and a checksum from a server's metalink.

Of ten big download servers none named mirrors or a checksum in a header;
openSUSE (MirrorCache) and LibreOffice (MirrorBrain) answer a metalink - their
mirror list with sizes and hashes - to aria2's Accept, HEAD included
(measured 2026-12-17). The probe's HEAD now carries that Accept; a metalink
answer gives the download its mirrors (task.mirrors) and its SHA-256, checked
when it finishes. A server that does not offer one is asked nothing more
(specs/2026-12-17-http-engine-improvements-design.md, part E).
"""
import hashlib

import pytest

import task as T
from downloader import Downloader

MiB = 1024 * 1024
NS = "urn:ietf:params:xml:ns:metalink"


def _meta4(size, sha, urls):
    links = "".join(f'<url location="xx" priority="{i + 1}">{u}</url>'
                    for i, u in enumerate(urls))
    return (f'<?xml version="1.0" encoding="UTF-8"?><metalink xmlns="{NS}">'
            f'<file name="f.bin"><size>{size}</size>'
            f'<hash type="md5">00</hash><hash type="sha-256">{sha}</hash>'
            f'{links}</file></metalink>').encode()


@pytest.fixture
def site(media_server, make_payload):
    data = media_server.put("f.bin", make_payload(4 * MiB))
    media_server.put("mirror/f.bin", data)
    media_server.rate = 2 * MiB
    return media_server, data


def _ranged(server, path):
    return [e for e in server.log if e["path"] == path and e["method"] == "GET" and e["range"]]


def test_a_metalinks_mirrors_serve_parts_and_its_sha256_is_checked(site, tmp_path):
    server, data = site
    mirror = server.url("mirror/f.bin")
    server.metalink["f.bin"] = _meta4(len(data), hashlib.sha256(data).hexdigest(),
                                      [server.url("f.bin"), mirror])
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert t.mirrors == [mirror]                 # the download's own link is not one
    assert t.sha256 == t.sha256_expected == hashlib.sha256(data).hexdigest()
    assert t.hash_status == "ok"
    assert _ranged(server, "mirror/f.bin"), "the mirror served nothing"
    back = T.DownloadTask.from_dict(t.to_dict())
    assert (back.sha256, back.sha256_expected) == (t.sha256, t.sha256_expected)


def test_a_metalink_that_is_the_file_itself_is_read_from_meta4(site, tmp_path):
    """LibreOffice's MirrorBrain says metalink and sends the file itself; its
    list is at <link>.meta4."""
    server, data = site
    mirror = server.url("mirror/f.bin")
    server.metalink["f.bin"] = data + data                # "a metalink": the file
    server.put("f.bin.meta4", _meta4(len(data), hashlib.sha256(data).hexdigest(), [mirror]))
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED, t.error
    assert t.mirrors == [mirror] and t.hash_status == "ok"


def test_a_file_that_does_not_match_the_metalinks_sha256_fails(site, tmp_path):
    server, data = site
    server.metalink["f.bin"] = _meta4(len(data), "ab" * 32, [])
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.ERROR and "SHA-256 mismatch" in t.error


@pytest.mark.parametrize("body", [
    lambda data, url: _meta4(len(data) + 1, hashlib.sha256(data).hexdigest(), [url]),
    lambda data, url: b"<metalink><file",                        # not XML
    lambda data, url: _meta4(len(data), "", [url]) + b" " * (2 * MiB),   # too big
])
def test_a_metalink_that_does_not_fit_is_left_alone(site, tmp_path, body):
    server, data = site
    server.metalink["f.bin"] = body(data, server.url("mirror/f.bin"))
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert t.mirrors == [] and not t.sha256_expected
    assert not _ranged(server, "mirror/f.bin")


def test_a_server_with_no_metalink_is_asked_nothing_more(site, tmp_path):
    server, data = site
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED, t.error
    heads = [e for e in server.log if e["method"] == "HEAD"]
    assert len(heads) == 1 and "metalink4" in heads[0]["headers"].get("Accept", "")
    gets = [e for e in server.log if e["method"] == "GET"]
    assert all(e["range"] for e in gets)              # no extra GET for a list
    assert all("metalink" not in e["headers"].get("Accept", "") for e in gets)


def test_a_mismatch_keeps_the_servers_checksum(site, tmp_path):
    """The server's checksum and the file's own were one field (task.sha256):
    after a mismatch the file's own replaced the server's, and a check made
    without the list - a Resume when the list does not come, the saved task
    after a restart - compared the file with itself, and a bad file passed."""
    server, data = site
    server.metalink["f.bin"] = _meta4(len(data), "ab" * 32, [])
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.ERROR and "SHA-256 mismatch" in t.error
    assert t.sha256 == hashlib.sha256(data).hexdigest()      # what the file is
    server.metalink.clear()
    back = T.DownloadTask.from_dict(t.to_dict())
    assert Downloader(back)._verify_hash() is False
    assert Downloader(t)._verify_hash() is False


def test_force_recheck_checks_against_the_servers_checksum(site, tmp_path):
    """Force Recheck clears the file's digest before it reads the file again
    (app_actions._force_recheck); that cleared the server's checksum too, and
    the recheck had nothing to compare with."""
    server, data = site
    server.metalink["f.bin"] = _meta4(len(data), hashlib.sha256(data).hexdigest(), [])
    t = T.DownloadTask(server.url("f.bin"), str(tmp_path / "f.bin"))
    Downloader(t, segments=4).run()
    assert t.status == T.COMPLETED and t.hash_status == "ok", t.error
    t.hash_status, t.sha256 = "", ""                      # as _force_recheck does
    Downloader(t)._verify_hash(always_digest=True)
    assert t.hash_status == "ok"
