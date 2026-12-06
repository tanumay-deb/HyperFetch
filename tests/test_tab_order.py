"""Tab goes through the window in the order it is drawn: the cards before the
status bar.

Qt puts a widget made later at the end of the Tab order, and the cards are
made as downloads come - after the status bar - so Tab went list -> theme
button -> cards (2026-12-06, WCAG 2.4.3). The real window, in a process of
its own, with two saved downloads and the local server stubbed out.
"""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = textwrap.dedent('''
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    import gui2.app as appmod
    appmod.run_server = lambda *a, **k: None          # no local server
    win = appmod.DownloadAppV2()
    win.show(); win.activateWindow(); app.processEvents(); win.refresh(); app.processEvents()
    print("FIRST " + type(app.focusWidget()).__name__, flush=True)
    win.setFocus(); seen = []
    for _ in range(80):
        win.focusNextChild(); app.processEvents()
        f = app.focusWidget()
        if f is None or (seen and f is seen[0]):
            break
        seen.append(f)
    names = []
    for f in seen:
        if type(f).__name__ == "DownloadCardWidget":
            names.append("card")
        elif f is win.status_bar.theme_btn:
            names.append("theme")
        else:
            names.append(type(f).__name__)
    print("ORDER " + " ".join(names), flush=True)
    win.queue.shutdown()
    os._exit(0)
''')


def test_the_status_bar_comes_after_the_cards(tmp_path):
    import task as T
    appdata = tmp_path / "appdata"
    (appdata / "HyperFetch").mkdir(parents=True)
    (appdata / "HyperFetch" / "settings.json").write_text(
        json.dumps({"welcomed": True, "last_version": "9.9"}), encoding="utf-8")
    saved = []
    for name in ("a.zip", "b.iso"):
        t = T.DownloadTask("https://example.invalid/" + name, str(tmp_path / name), filename=name)
        t.status = T.PAUSED
        saved.append(t.to_dict())
    (appdata / "HyperFetch" / "downloads.json").write_text(json.dumps(saved), encoding="utf-8")
    script = tmp_path / "order.py"
    script.write_text(SCRIPT, encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", APPDATA=str(appdata),
               HOME=str(appdata), TEMP=str(tmp_path), TMP=str(tmp_path))
    r = subprocess.run([sys.executable, str(script), ROOT], env=env, cwd=ROOT,
                       capture_output=True, text=True, timeout=90)
    line = next((x for x in r.stdout.splitlines() if x.startswith("ORDER ")), "")
    order = line.split()[1:]
    assert order.count("card") == 2 and "theme" in order, r.stdout[-500:] + r.stderr[-2000:]
    last_card = max(i for i, n in enumerate(order) if n == "card")
    assert order.index("theme") > last_card, order
    # the window opens in the list, not on the sidebar's first button (whose
    # focus ring then read as "picked")
    assert "FIRST DownloadList" in r.stdout, r.stdout[-500:]
