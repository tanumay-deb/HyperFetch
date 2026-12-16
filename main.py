"""HyperFetch — multi-segment download accelerator.

Entry point: launches the desktop GUI and the localhost server the browser
extension talks to. Flags: ``--version``, ``--selftest`` (headless smoke check).
Headless queueing without a GUI lives in ``api_server.py``.
"""
import sys

import crash_reporter
from gui.theme import APP_VERSION


def _open_targets(argv):
    """The .torrent paths and magnet: links passed by Windows (file
    association). Every one: the Store package opens several files with one
    start, all of them as arguments (MultiSelectModel Player)."""
    return [a for a in argv[1:] if not a.startswith("-")
            and (a.lower().startswith("magnet:") or a.lower().endswith(".torrent"))]


def _post_running(path, payload):
    """POST to an already-running instance's localhost server. Returns the
    decoded JSON reply, or None if nothing answered / the reply wasn't ours."""
    try:
        import json, urllib.request, utils
        from api_server import PORT          # not hardcoded: the two must agree
        tok = utils.get_or_create_token()
        payload = {**payload, "token": tok}
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "X-HyperFetch-Token": tok})
        with urllib.request.urlopen(req, timeout=2) as r:
            if r.status != 200:
                return None
            return json.loads(r.read().decode() or "{}")
    except Exception:
        return None


def _handoff(target):
    """Hand a .torrent/magnet target to a running instance so we don't open a
    second window. Returns True if a running app accepted it."""
    return _post_running("/open", {"target": target}) is not None


def _hand_over_soon(target, wait=15.0, step=0.5):
    """_handoff, tried again while the instance that holds the lock starts:
    it takes the lock at once and answers a few seconds later, and a file
    opened meanwhile was dropped - several .torrent files opened at once
    from Explorer added only the first (2026-11-03). True when taken."""
    import time
    end = time.monotonic() + wait
    while True:
        if _handoff(target):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(step)


_MUTEX_NAME = "Local\\HyperFetch.SingleInstance"
_mutex_handle = None


def _claim_single_instance(name=None):
    """Take a process-wide lock, or report that another instance holds it.

    A Windows named mutex, deliberately NOT an HTTP check. The previous guard
    asked the running instance over its localhost server — but that server is
    exactly what fails when the port is already taken, and the app swallowed
    that failure. A crippled instance therefore looked like "nothing running",
    so a second window opened, and the two then fought over downloads.json.

    The kernel releases a mutex automatically when the owning process dies, so
    unlike a lock file this cannot go stale after a crash.

    Returns True if we own the app (caller proceeds), False if another live
    instance already does.
    """
    global _mutex_handle
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        handle = k32.CreateMutexW(None, True, name or _MUTEX_NAME)
        err = ctypes.get_last_error()
        ERROR_ALREADY_EXISTS = 183
        if not handle:
            return True                     # cannot lock -> fail open, never block startup
        if err == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            return False
        _mutex_handle = handle              # held for the life of the process
        _claim_installer_mutex(k32)
        return True
    except Exception:
        return True                         # non-Windows / unavailable -> fail open


_installer_mutex = None


def _claim_installer_mutex(k32):
    """Hold Global\\HyperFetch.Running purely so the INSTALLER can see us.

    Installing over a running app silently did nothing: Windows locks
    HyperFetch.exe, so Setup skipped it but still wrote the uninstall entry —
    the app reported the new version while the old binary kept running, and
    shipped fixes never arrived. installer.iss names this mutex in AppMutex, so
    Setup now detects the running app and closes it first.

    Global (not Local) because Setup runs elevated, potentially in another
    session. This is separate from the single-instance lock, which stays Local
    so instances are counted per user.
    """
    global _installer_mutex
    if _installer_mutex is not None:
        return
    try:
        h = k32.CreateMutexW(None, False, "Global\\HyperFetch.Running")
        if h:
            _installer_mutex = h
    except Exception:
        pass                                # never let this block startup


def _focus_running():
    """Single-instance guard: if a HyperFetch GUI is already running, ask it to
    come to the front and return True (this launch then exits instead of adding
    a duplicate window + tray icon). False when nothing is running, the port is
    held by something else, or a headless server answers (no window to raise —
    'no-gui' — so the GUI launch proceeds)."""
    reply = _post_running("/focus", {})
    return bool(reply) and reply.get("status") == "focused"


def main():
    """Console entry point (``hyperfetch``) and ``python main.py``."""
    if "--version" in sys.argv:
        print(f"HyperFetch {APP_VERSION}")
        return 0

    if "--selftest" in sys.argv:
        from gui2.app import _self_test_v2
        return _self_test_v2()

    # Windows opened us with a .torrent / magnet: — hand it to a running instance
    # if there is one; otherwise launch and add it after startup.
    given = _open_targets(sys.argv)
    targets = [t for t in given if not _handoff(t)]     # what a running app did not take
    if given and not targets:
        return 0

    # A second instance must NEVER be created while one is already running: the
    # two share downloads.json, so whichever saves last silently wipes the
    # other's downloads, and only the first owns port 5000 (so the browser
    # extension talks to a window the user may not even be looking at).
    #
    # This runs even when a target was given: the handoff above may have failed
    # (busy instance, transient error), and falling through to a full second
    # window was exactly how duplicates appeared — opening a .torrent by
    # double-click is the common path.
    # The authoritative check: a kernel mutex, which is true even when the
    # running instance's localhost server never came up. Ask it to surface (and
    # to take the file we were opened with) on a best-effort basis, but exit
    # either way — a duplicate window is what corrupts the shared state.
    if not _claim_single_instance():
        _focus_running()
        ok = True
        for t in targets:                   # waiting once is enough
            ok = _hand_over_soon(t) if ok else _handoff(t)
        return 0
    # An instance that is still answering wins too: a duplicate window is
    # worse than anything, because the two overwrite each other's
    # downloads.json.
    if _focus_running():
        # the earlier handoff failed but the instance is demonstrably alive
        # (it just answered /focus), so retry rather than silently dropping
        # the files the user double-clicked
        for t in targets:
            _handoff(t)
        return 0

    # install BEFORE the GUI so a Qt construction crash is captured too
    crash_reporter.install(APP_VERSION)

    from gui2.app import run_v2
    return run_v2(open_targets=targets)


if __name__ == "__main__":
    sys.exit(main())
