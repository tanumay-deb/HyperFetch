"""The web page says a download is waiting for the internet, as the card does.

The engine's wait (downloader._wait_for_net, task.net_wait) showed on the
desktop card as "Waiting for the internet…"; the web page showed it as an
ordinary download with no speed (review finding 3, 2026-12-17).
"""
import os
import shutil
import subprocess
import time

import pytest

import task as T

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSDOM = os.path.join(ROOT, "chrome_ext", "test", "node_modules", "jsdom")


def test_the_web_list_carries_the_wait(tmp_path):
    import web_auth
    from api_server import create_app
    from queue_manager import QueueManager
    q = QueueManager()
    q.shutdown()                       # nothing is to start
    waiting = T.DownloadTask("https://a.example/f.zip", "C:/dl/f.zip", filename="f.zip")
    waiting.status, waiting.net_wait = T.DOWNLOADING, time.time()
    going = T.DownloadTask("https://a.example/g.zip", "C:/dl/g.zip", filename="g.zip")
    going.status = T.DOWNLOADING
    for t in (waiting, going):
        q.add_task(t, start=False)
    app = create_app(q, str(tmp_path), pending=None, token="tok")
    app.config["TESTING"] = True
    c = app.test_client()
    web_auth.set_password("correct horse battery", user="admin")
    web_auth.set_enabled(True)
    assert c.post("/api/login", json={"username": "admin",
                                      "password": "correct horse battery"}).status_code == 200
    rows = {r["name"]: r for r in c.get("/api/downloads").get_json()["downloads"]}
    assert rows["f.zip"]["netWait"] is True
    assert rows["g.zip"]["netWait"] is False


@pytest.mark.skipif(not (shutil.which("node") and os.path.isdir(JSDOM)),
                    reason="needs node and chrome_ext/test's npm install")
def test_in_a_real_page():
    out = subprocess.run(["node", os.path.join(ROOT, "tests", "web_menus.js"),
                          os.path.join(ROOT, "chrome_ext", "test"), ROOT],
                         capture_output=True, text=True, encoding="utf-8",
                         timeout=60).stdout
    assert "net wait: 4 B / 10 B · Waiting for the internet…" in out
