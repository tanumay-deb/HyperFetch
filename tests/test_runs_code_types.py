"""What HyperFetch never starts for you includes scripts an interpreter runs
(B38). RUNS_CODE + PATHEXT missed types Windows runs through a file
association: with Python from python.org, .py/.pyw/.pyz open in py.exe/
pyw.exe and are not in PATHEXT - "Open file when it finishes" ran tool.pyw,
silently."""
import utils


def test_scripts_and_installers_windows_runs_are_code():
    for name in ("tool.py", "tool.pyw", "app.pyz", "app.pyzw", "fix.msu", "app.appinstaller",
                 "x.wsc", "x.sct", "x.ws", "x.mst", "x.diagcab", "x.settingcontent-ms"):
        assert utils.runs_code(name), name


def test_a_type_an_interpreter_opens_is_code(monkeypatch):
    progs = {".mjs": r"C:\Program Files\nodejs\node.exe",
             ".rb": r"C:\Ruby\bin\rubyw.exe",
             ".jpg": r"C:\Program Files\WindowsApps\Photos.exe"}
    monkeypatch.setattr(utils, "_associated_program", lambda ext: progs.get(ext, ""))
    assert utils.runs_code("a.mjs") and utils.runs_code("b.rb")
    assert not utils.runs_code("c.jpg") and not utils.runs_code("d.pdf")
