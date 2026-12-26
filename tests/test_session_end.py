"""A Windows logoff, shut down or restart saves the list and the settings and
lets the torrent engine stop as it should. Qt answers the end of the session
with aboutToQuit and Windows ends the process straight after: no window is
closed, so _shutdown's final save never ran - the list was as the 30 s
autosave last wrote it, the window's place and filter not at all, and aria2
was ended with no chance to write its control files."""
import inspect
import types

from gui2.app import DownloadAppV2, run_v2


def _win(calls):
    w = types.SimpleNamespace(
        _extras={}, _filter="Completed",
        _save_state=lambda: calls.append("state"),
        _save_settings=lambda: calls.append("settings"),
        saveGeometry=lambda: types.SimpleNamespace(
            toBase64=lambda: types.SimpleNamespace(data=lambda: b"Z2VvbQ==")))
    return w


def test_the_end_of_the_session_saves_and_stops_the_engine(monkeypatch):
    import aria2d
    calls, stopped = [], []
    monkeypatch.setattr(aria2d.DAEMON, "shutdown", lambda **k: stopped.append(k))
    w = _win(calls)
    DownloadAppV2._session_ending(w)
    assert calls == ["state", "settings"]
    assert w._extras["last_filter"] == "Completed" and w._extras["geometry"]
    assert stopped == [{"wait": 0, "force": False}]
    DownloadAppV2._session_ending(w)
    assert calls == ["state", "settings"], "saved twice"


def test_it_is_hooked_to_the_session_end_and_skipped_after_a_normal_quit():
    assert "app.aboutToQuit.connect(win._session_ending)" in inspect.getsource(run_v2)
    assert "self._shut_down = True" in inspect.getsource(DownloadAppV2._shutdown)
