"""Quitting closes the router port mappings this run opened (B49). unmap()
ran only when Settings switched UPnP off: a mapping the router would only
take with no end (lease 0) outlived the app for good, and the laptop on the
same network was refused that port while it pointed at a PC that was off."""
import inspect
import sys
import time
import types

from gui2.app import DownloadAppV2


def test_quitting_closes_what_this_run_opened(monkeypatch):
    closed = []
    fake = types.SimpleNamespace(_held=[("ctl", "svc", 56666, "TCP")],
                                 unmap=lambda: closed.append(1))
    monkeypatch.setitem(sys.modules, "upnp", fake)
    DownloadAppV2._close_router_ports(object())
    assert closed == [1]
    assert "self._close_router_ports()" in inspect.getsource(DownloadAppV2._shutdown)


def test_a_router_that_does_not_answer_does_not_hold_up_quitting(monkeypatch):
    fake = types.SimpleNamespace(_held=[("ctl", "svc", 56666, "TCP")],
                                 unmap=lambda: time.sleep(30))
    monkeypatch.setitem(sys.modules, "upnp", fake)
    began = time.monotonic()
    DownloadAppV2._close_router_ports(object())
    assert time.monotonic() - began < 5


def test_nothing_is_asked_when_upnp_never_ran(monkeypatch):
    monkeypatch.delitem(sys.modules, "upnp", raising=False)
    DownloadAppV2._close_router_ports(object())       # imports nothing, asks nobody
    assert "upnp" not in sys.modules
