"""The check of a finished file's SHA-256 says so, and how far it is.

A download with a checksum (a metalink's, a .sha256 beside it) reads the
whole file again as it ends: on a hard disk about 80 MB a second, so near a
minute for 4 GB, while the card sat at 100% saying nothing (review finding
4, 2026-12-17). It cannot be done while the parts come in: they arrive out
of order, and SHA-256 reads a file from its start.
"""
import hashlib
import os

import downloader
import task as T
from downloader import Downloader

SIZE = 3 * 1024 * 1024


def test_the_check_shows_how_far_it_has_read(media_server, make_payload, tmp_path,
                                              monkeypatch):
    data = media_server.put("f.bin", make_payload(SIZE))
    t = T.DownloadTask(media_server.url("f.bin"), str(tmp_path / "f.bin"))
    t.sha256_expected = hashlib.sha256(data).hexdigest()  # as a metalink gives it
    seen = []
    real = hashlib.sha256

    class Watched:
        def __init__(self, *a):
            self._h = real(*a)

        def update(self, chunk):
            seen.append((t.status, t.verifying, t.verified_bytes, t.verified_of))
            self._h.update(chunk)

        def hexdigest(self):
            return self._h.hexdigest()
    monkeypatch.setattr(hashlib, "sha256", Watched)
    monkeypatch.setattr(downloader, "HASH_CHUNK", 1024 * 1024, raising=False)
    Downloader(t, segments=2).run()
    assert t.status == T.COMPLETED and t.hash_status == "ok", (t.status, t.error)
    assert seen and all(v and st == T.DOWNLOADING for st, v, _, _ in seen), seen
    assert [b for _, _, b, _ in seen] == [0, 1024 * 1024, 2 * 1024 * 1024]
    assert all(of == SIZE for _, _, _, of in seen)
    assert not t.verifying


def test_the_card_says_the_file_is_being_checked():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from gui2.download_card import DownloadCardWidget
    t = T.DownloadTask("https://x/f.zip", "C:/dl/f.zip", filename="f.zip", total_size=4000)
    t.downloaded, t.status = 4000, T.DOWNLOADING
    t.verifying, t.verified_bytes, t.verified_of, t.verified_pct = True, 1000, 4000, 25
    card = DownloadCardWidget(t, 1)
    card.update_task(t, 0.0)
    assert card.sub._full.startswith("Checking the file") and "25%" in card.sub._full
    t.verifying = False
    card.update_task(t, 0.0)
    assert "Checking" not in card.sub._full
