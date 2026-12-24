"""What a playlist fetch may cost the app (B12).

The extension asks /probe about every playlist a page loads, with no click:
any web page could make the app read a playlist of any size into memory
(a few MB sent gzipped grew it by 600 MB in one call), as many at once as it
liked, and follow a redirect to an address on this PC or the local network.
"""
import gzip
import http.server
import threading
import time

import pytest

import hls
from api_server import create_app

TOKEN = "t0ken"


def media(count):
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4", "#EXT-X-MEDIA-SEQUENCE:0"]
    for i in range(count):
        lines += ["#EXTINF:4.000,", "seg%07d.ts" % i]
    return "\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n"


@pytest.fixture
def server():
    small, big = media(5).encode(), media(60000).encode()        # 20 s; ~1.4 MB
    routes = {
        "small.m3u8": (small, None),
        "big.m3u8": (big, None),
        "bomb.m3u8": (gzip.compress(big), "gzip"),
        "key.bin": (b"k" * 200000, None),
    }
    sent = {}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            p = self.path.split("?")[0].lstrip("/")
            if p == "away":
                self.send_response(302)
                self.send_header("Location", "http://192.168.1.1/router.m3u8")
                self.end_headers()
                return
            body, enc = routes.get(p, (None, None))
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            if enc:
                self.send_header("Content-Encoding", enc)
            self.end_headers()
            n = 0
            try:
                for i in range(0, len(body), 16384):
                    self.wfile.write(body[i:i + 16384])
                    n += 16384
            except OSError:
                pass
            sent[p] = min(n, len(body))

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    httpd.url = lambda p: "http://127.0.0.1:%d/%s" % (httpd.server_address[1], p)
    httpd.sent = sent
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def test_a_playlist_over_the_cap_is_not_read_whole(server, monkeypatch):
    monkeypatch.setattr(hls, "PLAYLIST_MAX", 256 * 1024)
    assert hls.probe(server.url("small.m3u8"))["duration"] == 20.0
    for name in ("big.m3u8", "bomb.m3u8"):
        got = hls.probe(server.url(name))
        assert got == {"variants": [], "duration": 0.0, "live": False}, name
    with pytest.raises(hls.Refused):
        hls._get(hls.Session(), server.url("big.m3u8"), dict(hls.HEADERS),
                 limit=hls.PLAYLIST_MAX)


def test_the_engine_reads_a_playlist_and_a_key_within_their_caps(server, monkeypatch):
    import task as T
    monkeypatch.setattr(hls, "PLAYLIST_MAX", 256 * 1024)
    eng = hls.HlsDownloader(T.DownloadTask(server.url("big.m3u8"), "x.ts"))
    with pytest.raises(hls.Refused):
        eng._fetch(server.url("big.m3u8"))
    assert "seg0000004.ts" in eng._fetch(server.url("small.m3u8"))[0]
    with pytest.raises((hls.Refused, RuntimeError, ValueError)):
        eng._load_key({"uri": server.url("key.bin"), "method": "AES-128"})


def test_a_redirect_from_a_public_server_to_the_local_network_is_refused(server, monkeypatch):
    asked = []
    monkeypatch.setattr(hls, "_local_net", lambda url: asked.append(url) or "192.168." in url)
    got = hls.probe(server.url("away"))
    assert got == {"variants": [], "duration": 0.0, "live": False}
    assert any("192.168.1.1" in u for u in asked), "the hop was not looked at"


def test_only_a_few_probes_run_at_once(monkeypatch):
    running, most = [0], [0]
    lock = threading.Lock()

    def slow(url, headers=None):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.3)
        with lock:
            running[0] -= 1
        return {"variants": [], "duration": 1.0, "live": False}

    monkeypatch.setattr(hls, "probe", slow)
    app = create_app(type("Q", (), {"tasks": []})(), ".", token=TOKEN)
    codes = []

    def ask():
        c = app.test_client()
        codes.append(c.post("/probe", json={"url": "https://x.test/a.m3u8"},
                            headers={"X-HyperFetch-Token": TOKEN}).status_code)

    ths = [threading.Thread(target=ask) for _ in range(10)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    assert most[0] <= 2
    assert codes.count(200) >= 2 and set(codes) <= {200, 503}
