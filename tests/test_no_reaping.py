"""No test may kill a real aria2c. Aria2Daemon._reap_others kills every
aria2c started from the app's own aria2c.exe that it does not track, and
the suite runs from the same checkout as a source build of the app: on
2026-12-02 test_attach_reuses_a_reachable_daemon's attach reaped the
running app's engine, and every torrent in it read "daemon replaced".
conftest switches reaping off for every test but those marked real_reap,
which fake the process list and the kill."""
import pytest

import aria2d


def test_a_test_reaps_nothing(monkeypatch):
    killed = []
    monkeypatch.setattr(aria2d, "_our_aria2_pids", lambda: [111, 222])
    monkeypatch.setattr(aria2d, "_kill", killed.append)
    d = aria2d.Aria2Daemon()
    d.pid = 999
    d._reap_others()
    assert killed == [], "a test reaped engines it did not start"


@pytest.mark.real_reap
def test_a_test_marked_real_reap_gets_the_real_one(monkeypatch):
    killed = []
    monkeypatch.setattr(aria2d, "_our_aria2_pids", lambda: [111, 222])
    monkeypatch.setattr(aria2d, "_kill", killed.append)
    d = aria2d.Aria2Daemon()
    d.pid = 999
    d._reap_others()
    assert killed == [111, 222]


def test_the_suite_runs_aria2c_from_a_copy_a_running_app_does_not_reap():
    """The other way round: a source-run app reaps every aria2c started from
    bin/aria2c.exe that it does not track, and took the suite's engines
    (2026-12-02). The suite's own are started from a copy (conftest)."""
    import os
    import sys
    import torrent
    checkout = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "bin", "aria2c.exe")
    if sys.platform != "win32" or not os.path.isfile(checkout):
        pytest.skip("only Windows runs the checkout's aria2c.exe")
    ours = torrent.aria2c_path()
    assert os.path.isfile(ours)
    assert os.path.normcase(os.path.abspath(ours)) != os.path.normcase(checkout)
    # and from the same copy every run: Windows Firewall asked about each new
    # folder, a pop-up per run (2026-12-09)
    assert os.path.basename(os.path.dirname(ours)) == "hf-suite-aria2"
