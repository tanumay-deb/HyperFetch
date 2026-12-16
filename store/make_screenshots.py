"""Microsoft Store screenshots and logo: the real window, off screen, with a
made-up list (plain names, no site names, nothing on disk), and the logo drawn
from assets/brand/logo.svg.

    python store/make_screenshots.py

Each screenshot is drawn in a process of its own with its own app-data and
temp folders and no local server, so the real HyperFetch, its list and its
temp files are never touched. Output: store/screenshots/*.png (1920 x 1080;
the Store asks for 1366 x 768 or larger) and store/logo-300x300.png.
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "store", "screenshots")
SCALE, WIDTH, HEIGHT = 1.25, 1536, 864          # 1920 x 1080 pixels

# name, theme, open the drawer on this demo download (or None)
SHOTS = [("1-downloads", "dark", None),
         ("2-details", "dark", "Nature documentary 4K.mp4"),
         ("3-light", "light", None)]

GB, MB = 1024 ** 3, 1024 ** 2


def _demo():
    """(filename, url, size, done share, status, bytes/s, extra fields)"""
    return [
        ("Nature documentary 4K.mp4", "https://media.example.org/films/nature-documentary-4k.mp4",
         6.2 * GB, 0.62, "Downloading", 21.4 * MB, {"http_conns": 8}),
        ("Open film collection", "magnet:?xt=urn:btih:" + "3f" * 20 + "&dn=Open+film+collection",
         14.8 * GB, 0.37, "Downloading", 9.6 * MB,
         {"tor_seeds": 14, "tor_conns": 31, "swarm_seeds": 212, "swarm_peers": 480}),
        ("Project backup 2026-12.7z", "https://files.example.net/backup/project-2026-12.7z",
         3.4 * GB, 0.81, "Downloading", 12.2 * MB, {"http_conns": 6}),
        ("Lecture series - week 9.mkv", "https://cdn.example.edu/lectures/week-9.mkv",
         1.1 * GB, 0.24, "Downloading", 6.8 * MB, {"http_conns": 4}),
        ("Workstation install image.iso", "https://mirror.example.com/images/workstation.iso",
         4.7 * GB, 0.0, "Queued", 0, {}),
        ("City traffic dataset 2026.csv.gz", "https://data.example.org/traffic-2026.csv.gz",
         2.3 * GB, 0.45, "Paused", 0, {}),
        ("Quarterly report.pdf", "https://docs.example.com/reports/q4.pdf",
         4.2 * MB, 1.0, "Completed", 0, {"ago": 20 * 60}),
        ("Royalty-free music pack", "magnet:?xt=urn:btih:" + "a7" * 20 + "&dn=Royalty-free+music+pack",
         2.9 * GB, 1.0, "Completed", 0,
         {"ago": 2 * 3600, "seeding": True, "tor_upload": 1.3 * MB, "tor_seeds": 3, "tor_conns": 9}),
        ("Podcast episode 42.mp3", "https://audio.example.fm/episodes/42.mp3",
         58 * MB, 1.0, "Completed", 0, {"ago": 3 * 3600}),
        ("Holiday photos.zip", "https://share.example.net/holiday-photos.zip",
         1.8 * GB, 1.0, "Completed", 0, {"ago": 26 * 3600}),
    ]


def _shot(name, theme, drawer_on):
    """Runs in its own process (see main): draws one screenshot."""
    import random
    import time
    from collections import deque
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    import task as T
    import utils
    import gui2.app as appmod
    appmod.run_server = lambda *a, **k: None          # no local server
    win = appmod.DownloadAppV2()
    win.timer.stop()                 # refreshed by hand: its ticks would decay the speeds
    win._sched_timer.stop()
    win.resize(WIDTH, HEIGHT)
    random.seed(7)
    now = time.time()
    status = {"Downloading": T.DOWNLOADING, "Queued": T.QUEUED,
              "Paused": T.PAUSED, "Completed": T.COMPLETED}
    shown = None
    for i, (fname, url, size, share, st, rate, extra) in enumerate(_demo()):
        t = T.DownloadTask(url, os.path.join(r"C:\Users\You\Downloads", fname),
                           filename=fname, total_size=int(size),
                           downloaded=int(size * share), status=status[st],
                           added=now - 3600 * (10 - i))
        ago = extra.pop("ago", 0)
        if ago:
            t.completed_at = now - ago
        if "swarm_seeds" in extra:
            t.swarm_at = now
        for k, v in extra.items():
            setattr(t, k, v)
        win.queue.tasks.append(t)
        if fname == drawer_on:
            shown = t
    # seen as finished before this start: no "Download complete" for them
    win._completed_seen = win._errored_seen = win._announced = None
    import torrent
    torrent.sent_this_session = lambda: int(2.1 * GB)  # the status bar's upload total
    win._session.down = int(18.6 * GB)                  # ... and download total
    total = sum(r[5] for r in _demo())
    for _ in range(64):                                 # the sidebar's speed graph
        win.sidebar.graph.push(total * random.uniform(0.8, 1.1))
    win.show()

    def tick():
        # the window works speed out from bytes over time: one second ago this
        # many fewer bytes, and a minute of samples for each card's sparkline
        now = time.time()
        for t, rate in rates:
            win._speed[t.id] = (t.downloaded - rate, now - 1.0, rate)
            win._spark[t.id] = deque(hist[t.id], maxlen=40)
        win.refresh()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    rates = [(t, r[5]) for t, r in zip(win.queue.tasks, _demo()) if t.status == T.DOWNLOADING]
    hist = {t.id: [rate * random.uniform(0.75, 1.2) for _ in range(39)] for t, rate in rates}
    tick()
    if shown is not None:
        win.drawer.open_for(shown, slide=False)
        rate = dict((t.id, r) for t, r in rates).get(shown.id, 0)
        for _ in range(80):                             # the drawer's graph holds 80
            win.drawer.graph.push(rate * random.uniform(0.75, 1.2))
    tick()
    _wait(app, 900)                                     # the cards fade in
    win.grab().save(os.path.join(OUT, name + ".png"))
    win.queue.shutdown()
    print(name, utils.APP_VERSION, flush=True)
    os._exit(0)


def _wait(app, ms):
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _logo():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    img = QImage(300, 300, QImage.Format_RGBA8888_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    QSvgRenderer(os.path.join(ROOT, "assets", "brand", "logo.svg")).render(painter)
    painter.end()
    img.save(os.path.join(ROOT, "store", "logo-300x300.png"))


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, theme, drawer_on in SHOTS:
        home = tempfile.mkdtemp(prefix="hf-store-shot-")
        appdata, temp = os.path.join(home, "appdata"), os.path.join(home, "temp")
        os.makedirs(os.path.join(appdata, "HyperFetch"))
        os.makedirs(temp)
        settings = {"welcomed": True, "theme": theme, "auto_update_check": False,
                    "fetch_trackers": False, "scrape_trackers": False,
                    "name_waiting_videos": False, "upnp": False}
        sys.path.insert(0, ROOT)
        import utils
        settings["last_version"] = utils.APP_VERSION        # no What's new window
        with open(os.path.join(appdata, "HyperFetch", "settings.json"), "w",
                  encoding="utf-8") as f:
            json.dump(settings, f)
        env = dict(os.environ, APPDATA=appdata, LOCALAPPDATA=appdata, HOME=appdata,
                   TEMP=temp, TMP=temp, QT_QPA_PLATFORM="offscreen",
                   QT_QPA_FONTDIR="C:/Windows/Fonts", QT_SCALE_FACTOR=str(SCALE))
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--shot",
                            name, theme, drawer_on or ""],
                           env=env, cwd=ROOT, capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or name not in r.stdout:
            sys.exit("%s failed:\n%s" % (name, r.stderr[-3000:]))
        print("store/screenshots/%s.png" % name)
    _logo()
    print("store/logo-300x300.png")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--shot"]:
        sys.path.insert(0, ROOT)
        tempfile.tempdir = os.environ["TEMP"]
        _shot(sys.argv[2], sys.argv[3], sys.argv[4] or None)
    else:
        main()
