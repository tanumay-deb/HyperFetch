"""A download waits for the internet instead of failing.

A part gave up after MAX_RETRIES (5) with waits 2/4/8/16/30 s, and the
download went ERROR "Connection lost": a Wi-Fi drop or a router restart over
about a minute failed every running download, each to be resumed by hand. An
error that says the network is not there - a name that will not resolve, a
connect timeout, network or host unreachable - is now no retry: the part waits
(2 s, doubling to NET_RETRY_MAX) and tries again for up to NET_WAIT, and the card
says "Waiting for the internet…" meanwhile
(specs/2026-12-17-http-engine-improvements-design.md, part B).
"""
import errno
import os
import socket
import threading
import time

import pytest
import requests
import urllib3

import downloader
import lines
import task as T
from downloader import Downloader

SIZE = 2 * 1024 * 1024


def _wrapped(cause):
    """An exception as requests raises it for a failed connect."""
    nce = urllib3.exceptions.NewConnectionError(None, "could not connect")
    nce.__cause__ = cause
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, "http://x.test/f", reason=nce))


@pytest.mark.parametrize("exc,down", [
    (requests.exceptions.ConnectTimeout("connect timed out"), True),
    (_wrapped(OSError(errno.ENETUNREACH, "network is unreachable")), True),
    (_wrapped(OSError(errno.EHOSTUNREACH, "no route to host")), True),
    (_wrapped(ConnectionRefusedError(errno.ECONNREFUSED, "refused")), False),
    (requests.exceptions.ReadTimeout("read timed out"), False),
    (requests.exceptions.ConnectionError("Connection aborted.",
                                         ConnectionResetError(10054, "reset")), False),
])
def test_what_counts_as_no_internet(exc, down):
    assert Downloader._net_down(exc) is down


def test_a_name_that_will_not_resolve_is_no_internet(monkeypatch):
    def nope(*a, **k):
        raise socket.gaierror(11001, "getaddrinfo failed")
    monkeypatch.setattr(socket, "getaddrinfo", nope)
    with pytest.raises(requests.RequestException) as got:
        requests.get("http://hyperfetch-test.example/f", timeout=2)
    assert Downloader._net_down(got.value) is True


@pytest.fixture
def outage(monkeypatch):
    """outage(seconds): name lookups fail from the moment the probe is done,
    for that long (None: for good). The probe's own answer keeps part 0
    going; every other part needs a new connection."""
    state = {"until": None, "for": 0}
    real = socket.getaddrinfo

    def lookup(host, port, family=0, type=0, proto=0, flags=0):
        if host != "localhost":
            return real(host, port, family, type, proto, flags)
        if state["until"] and time.monotonic() < state["until"]:
            raise socket.gaierror(11001, "getaddrinfo failed")
        # IPv4 only: the server listens on 127.0.0.1, and Windows takes ~2 s
        # to have a connection to ::1 refused
        return real(host, port, socket.AF_INET, type, proto, flags)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    real_probe = Downloader._probe

    def probe(self):
        real_probe(self)
        state["until"] = time.monotonic() + (state["for"] if state["for"] is not None else 1e9)
    monkeypatch.setattr(Downloader, "_probe", probe)
    monkeypatch.setattr(downloader, "NET_RETRY_MAX", 0.5, raising=False)
    # and Windows says the PC is offline, as it does in an outage
    monkeypatch.setattr(lines, "online", lambda: False, raising=False)

    def start(seconds):
        state["for"] = seconds
    return start


def _task(media_server, make_payload, tmp_path):
    data = media_server.put("f.bin", make_payload(SIZE))
    media_server.rate = 512 * 1024
    url = media_server.url("f.bin").replace("127.0.0.1", "localhost")
    return T.DownloadTask(url, str(tmp_path / "f.bin")), data


def test_a_download_rides_out_a_short_outage(media_server, make_payload, tmp_path,
                                             monkeypatch, outage):
    """ERROR "Connection lost" on the old code (MAX_RETRIES patched to 1):
    once part 0 - the probe's own answer - has ended (~1 s), the others'
    failed connects count as retries, 2 s apart, well inside the outage.
    While part 0 streams they are taken for the server's limit (_pushed_back)
    and not counted, then as now."""
    monkeypatch.setattr(downloader, "MAX_RETRIES", 1)
    outage(6)
    t, data = _task(media_server, make_payload, tmp_path)
    seen = []
    run = threading.Thread(target=Downloader(t, segments=4).run)
    run.start()
    while run.is_alive():
        seen.append(getattr(t, "net_wait", 0))
        time.sleep(0.05)
    assert t.status == T.COMPLETED, t.error
    assert open(t.save_path, "rb").read() == data
    assert any(seen), "the card never said it was waiting for the internet"
    assert not t.net_wait


def test_it_gives_up_after_net_wait(media_server, make_payload, tmp_path,
                                    monkeypatch, outage):
    monkeypatch.setattr(downloader, "NET_WAIT", 1.0)
    outage(None)
    t, _ = _task(media_server, make_payload, tmp_path)
    Downloader(t, segments=4).run()
    assert t.status == T.ERROR and "No internet for" in t.error, t.error


def test_a_name_gone_for_good_fails_while_the_pc_is_online(
        media_server, make_payload, tmp_path, monkeypatch, outage):
    """Windows says the PC reaches the internet: a name that will not
    resolve, a server that will not answer, is the site's and not the
    internet's. It fails as any lost connection does - it waited NET_WAIT
    (30 minutes) saying "Waiting for the internet…" and held its slot."""
    monkeypatch.setattr(downloader, "MAX_RETRIES", 1)
    monkeypatch.setattr(downloader, "NET_WAIT", 20.0)
    outage(None)
    monkeypatch.setattr(lines, "online", lambda: True, raising=False)
    t, _ = _task(media_server, make_payload, tmp_path)
    seen = []
    run = threading.Thread(target=Downloader(t, segments=4).run)
    began = time.monotonic()
    run.start()
    while run.is_alive():
        seen.append(getattr(t, "net_wait", 0))
        time.sleep(0.05)
    assert t.status == T.ERROR and "No internet" not in t.error, t.error
    assert time.monotonic() - began < 15
    assert not any(seen)


def test_windows_says_whether_the_pc_is_online():
    assert lines.online() in (True, False)


def test_pause_ends_the_wait_at_once(media_server, make_payload, tmp_path, outage):
    outage(None)
    t, _ = _task(media_server, make_payload, tmp_path)
    run = threading.Thread(target=Downloader(t, segments=4).run)
    run.start()
    deadline = time.monotonic() + 10
    while not getattr(t, "net_wait", 0) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert t.net_wait
    asked = time.monotonic()
    t.request_pause()
    run.join(10)
    assert not run.is_alive() and time.monotonic() - asked < 1.5
    assert t.status == T.PAUSED


def test_the_card_says_it_is_waiting_for_the_internet():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from gui2.download_card import DownloadCardWidget
    t = T.DownloadTask("https://x/f.zip", "C:/dl/f.zip", filename="f.zip", total_size=1000)
    t.downloaded, t.status = 200, T.DOWNLOADING
    t.net_wait = time.time()
    card = DownloadCardWidget(t, 1)
    card.update_task(t, 0.0)
    assert "Waiting for the internet" in card.sub.text()
    t.net_wait = 0
    card.update_task(t, 100.0)
    assert "Waiting for the internet" not in card.sub.text()
