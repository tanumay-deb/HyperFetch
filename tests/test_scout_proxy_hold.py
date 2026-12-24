"""The swarm scout waits too while torrents are held for the proxy (B40).

A SOCKS proxy saved in Settings holds every torrent - aria2 cannot use one,
and torrents would connect without it. The scout went on scraping trackers
every 15 minutes, straight from this address, with each held torrent's
infohash."""
import types

import torrent
import utils
from gui2.app import DownloadAppV2


def test_no_scrape_while_torrents_are_held_for_the_proxy(monkeypatch):
    w = types.SimpleNamespace(_extras={"scrape_trackers": True})
    assert DownloadAppV2._scrape_enabled(w)
    monkeypatch.setattr(utils, "PROXIES", {"http": "socks5://127.0.0.1:1080",
                                           "https": "socks5://127.0.0.1:1080"})
    monkeypatch.setattr(utils, "PROXY_TORRENTS", True)
    assert torrent.proxy_refused()
    assert not DownloadAppV2._scrape_enabled(w)
