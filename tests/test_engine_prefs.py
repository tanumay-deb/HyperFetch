"""Seeding, preview priority, and a graceful stop for the legacy engine."""
import subprocess
import sys

import pytest

import aria2d
import task as T
import torrent
import utils


def _opts(monkeypatch, **settings):
    for k, v in settings.items():
        monkeypatch.setattr(utils, k, v, raising=False)
    return torrent.preference_opts()


def test_seeding_is_off_by_default(monkeypatch):
    """The app has always stopped dead on completion; that stays the default."""
    assert "--seed-time=0" in _opts(monkeypatch, SEED_ENABLED=False)


def test_a_share_ratio_is_passed_when_seeding_is_on(monkeypatch):
    o = _opts(monkeypatch, SEED_ENABLED=True, SEED_RATIO=2.0, SEED_MINUTES=0)
    assert "--seed-ratio=2" in o
    assert "--seed-time=0" not in o          # would defeat the whole thing


def test_a_time_limit_can_be_combined_with_the_ratio(monkeypatch):
    o = _opts(monkeypatch, SEED_ENABLED=True, SEED_RATIO=1.5, SEED_MINUTES=30)
    assert "--seed-ratio=1.5" in o and "--seed-time=30" in o


def test_seeding_with_no_limits_seeds_as_settings_says(monkeypatch):
    """Settings labels both boxes "0 = no limit", and with both at 0 the
    engine was told 1.0: finished torrents stopped seeding at one copy
    (the user's settings, 2026-12-02). aria2 reads --seed-ratio=0.0 with no
    --seed-time as "seed indefinitely"."""
    o = _opts(monkeypatch, SEED_ENABLED=True, SEED_RATIO=0, SEED_MINUTES=0)
    assert "--seed-ratio=0.0" in o
    assert not [x for x in o if x.startswith("--seed-time")]


def test_preview_priority_is_opt_in(monkeypatch):
    assert not any("prioritize-piece" in x
                   for x in _opts(monkeypatch, TORRENT_PREVIEW=False))
    assert "--bt-prioritize-piece=head,tail" in _opts(
        monkeypatch, TORRENT_PREVIEW=True)


def test_settings_reach_the_daemon(monkeypatch):
    """Every torrent setting has to turn into an aria2 flag. One that
    persists but never reaches the engine looks like it works.

    (Was a parity check across two engines; the per-torrent-process engine
    has been removed, so only the daemon is left to assert.)
    """
    monkeypatch.setattr(utils, "SEED_ENABLED", True, raising=False)
    monkeypatch.setattr(utils, "SEED_RATIO", 2.5, raising=False)
    monkeypatch.setattr(utils, "TORRENT_PREVIEW", True, raising=False)

    d = aria2d.Aria2Daemon()
    d.port, d.secret = 6800, "s"
    opts = d._options()
    for flag in ("--seed-ratio=2.5", "--bt-prioritize-piece=head,tail"):
        assert flag in opts, f"daemon missing {flag}"

def test_settings_reach_the_engine(tmp_path, monkeypatch):
    """End to end: what the dialog saves must turn into aria2 flags. A setting
    that persists but never reaches the engine looks like it works."""
    import types
    import gui2.app_settings as S

    stub = types.SimpleNamespace(
        _extras={"torrent_preview": True, "seed_enabled": True,
                 "seed_ratio": 2.5, "seed_minutes": 45},
        _settings_path=str(tmp_path / "settings.json"))
    S.SettingsMixin._apply_network_settings(stub)

    assert utils.TORRENT_PREVIEW is True
    assert utils.SEED_ENABLED is True
    o = torrent.preference_opts()
    assert "--seed-ratio=2.5" in o
    assert "--seed-time=45" in o
    assert "--bt-prioritize-piece=head,tail" in o


def test_defaults_keep_the_old_behaviour(tmp_path, monkeypatch):
    """An existing install with no new keys must not suddenly start seeding."""
    import types
    import gui2.app_settings as S

    stub = types.SimpleNamespace(_extras={}, _settings_path=str(tmp_path / "s.json"))
    S.SettingsMixin._apply_network_settings(stub)
    assert utils.SEED_ENABLED is False
    assert "--seed-time=0" in torrent.preference_opts()


def test_peer_recruitment_threshold_is_raised(monkeypatch):
    """aria2 only hunts for MORE peers while total speed is under
    bt-request-peer-speed-limit. Its 50 KiB/s default means it stops looking
    almost immediately on a modern line and plateaus on the peers it has."""
    o = torrent.preference_opts()
    assert f"--bt-request-peer-speed-limit={torrent.PEER_SPEED_TARGET}" in o
    assert torrent.PEER_SPEED_TARGET != "50K"


def test_it_is_a_threshold_not_a_download_cap(monkeypatch):
    """Nothing here may ever cap download speed — that is the one thing this
    option must not be confused with."""
    o = torrent.preference_opts()
    assert not any("max-overall-download-limit" in x for x in o)
    assert not any("--max-download-limit" in x for x in o)


def test_preallocation_uses_falloc_not_prealloc(monkeypatch):
    """prealloc WRITES ZERO BYTES across the whole file, and aria2 is single
    threaded — measured on a live daemon, RPC that normally answers in 1-60ms
    took up to 9.5s and the download speed collapsed for the duration. That is
    the "10 Mb/s then 0 then it climbs back" sawtooth. falloc asks the
    filesystem to reserve the space, which on NTFS is near-instant."""
    monkeypatch.setattr(utils, "PREALLOCATE", True, raising=False)
    assert torrent.allocation_opt() == "--file-allocation=falloc"


def test_preallocation_off_writes_no_zeros(monkeypatch):
    """Off is trunc, not none: with none NTFS writes zeros up to a piece
    written far into a file, and aria2 froze for 3-19 s at a time while it did
    (2026-11-17). trunc marks the file sparse (measured on 1.37.0)."""
    monkeypatch.setattr(utils, "PREALLOCATE", False, raising=False)
    assert torrent.allocation_opt() == "--file-allocation=trunc"


def test_each_add_says_the_allocation(monkeypatch, tmp_path):
    """A daemon an older version started keeps its own command line."""
    monkeypatch.setattr(utils, "PREALLOCATE", False, raising=False)
    t = T.DownloadTask("magnet:?xt=urn:btih:" + "a" * 40, str(tmp_path / "download.bin"))
    assert torrent.TorrentDownloader(t)._add_opts(str(tmp_path), "")["file-allocation"] == "trunc"


def test_the_daemon_uses_the_allocation_setting(monkeypatch):
    monkeypatch.setattr(utils, "PREALLOCATE", True, raising=False)
    d = aria2d.Aria2Daemon()
    d.port, d.secret = 6800, "s"
    assert torrent.allocation_opt() in d._options()



# ---- told to the engine that is running (2026-11-03) ---------------------------
# They went in on aria2's command line only, so a cap or a switch changed in
# Settings did nothing until HyperFetch restarted.
def _live(monkeypatch, **settings):
    settings = {"PREALLOCATE": False, "PROXIES": None, **settings}
    for k, v in settings.items():
        monkeypatch.setattr(utils, k, v, raising=False)
    return torrent.live_preferences()


def test_each_setting_is_said_outright_so_one_switched_off_goes_off(monkeypatch):
    on = _live(monkeypatch, MAX_UPLOAD_BPS=100 * 1024, TORRENT_PREVIEW=True,
               SEED_ENABLED=True, SEED_RATIO=2.0, SEED_MINUTES=30)
    assert on == {"max-overall-upload-limit": str(100 * 1024),
                  "bt-prioritize-piece": "head,tail", "seed-ratio": "2", "seed-time": "30",
                  "file-allocation": "trunc", "all-proxy": ""}
    off = _live(monkeypatch, MAX_UPLOAD_BPS=0, TORRENT_PREVIEW=False, SEED_ENABLED=False)
    assert off == {"max-overall-upload-limit": "0", "bt-prioritize-piece": "",
                   "seed-time": "0", "file-allocation": "trunc", "all-proxy": ""}


def test_pre_allocation_and_the_proxy_are_said_too(monkeypatch):
    """They went in on aria2's command line only, as Listen Port and Disk
    cache still do (2026-11-04, list #7)."""
    proxy = {"http": "http://127.0.0.1:3128", "https": "http://127.0.0.1:3128"}
    o = _live(monkeypatch, PREALLOCATE=True, PROXIES=proxy, PROXY_TORRENTS=True)
    assert (o["file-allocation"], o["all-proxy"]) == ("falloc", "http://127.0.0.1:3128")
    o = _live(monkeypatch, PREALLOCATE=True, PROXIES=proxy, PROXY_TORRENTS=False)
    assert o["all-proxy"] == "", "kept off the proxy: it is cleared, not left as it was"


def test_no_time_limit_is_said_as_one_too_long_to_reach(monkeypatch):
    """A running daemon cannot forget a seed-time it has (0, if seeding was off
    as it started); as at a start, the ratio then ends the seeding."""
    o = _live(monkeypatch, SEED_ENABLED=True, SEED_RATIO=1.5, SEED_MINUTES=0)
    assert o["seed-time"] == torrent.SEED_TIME_NONE and o["seed-ratio"] == "1.5"
    o = _live(monkeypatch, SEED_ENABLED=True, SEED_RATIO=0.0, SEED_MINUTES=0)
    assert (o["seed-ratio"], o["seed-time"]) == ("0.0", torrent.SEED_TIME_NONE),         "as preference_opts: both boxes at 0 is no limit, as Settings says"


def test_a_running_daemon_is_sent_them(monkeypatch):
    sent = []
    d = aria2d.Aria2Daemon()
    d.port, d.secret = 6800, "s"
    monkeypatch.setattr(d, "_post", lambda port, secret, method, params, timeout=0:
                        sent.append((method, params)))
    monkeypatch.setattr(utils, "MAX_UPLOAD_BPS", 250 * 1024)
    d.apply_preferences()
    live = torrent.live_preferences()
    proxy = {"all-proxy": live.pop("all-proxy")}
    # the proxy on its own: one aria2 refuses fails the call it is in
    assert sent == [("aria2.changeGlobalOption", [live]),
                    ("aria2.changeGlobalOption", [proxy])]
    assert sent[0][1][0]["max-overall-upload-limit"] == str(250 * 1024)
    sent.clear()
    aria2d.Aria2Daemon().apply_preferences()          # none running: nothing to tell
    assert sent == []


def test_saving_settings_tells_the_running_engine(monkeypatch):
    import threading
    import types
    from gui2 import palette
    from gui2 import app_settings
    told = threading.Event()
    monkeypatch.setattr(aria2d, "DAEMON", types.SimpleNamespace(apply_preferences=told.set))
    monkeypatch.setattr(app_settings, "apply_theme", lambda name: None)
    monkeypatch.setattr(palette, "set_theme", lambda name: name)
    monkeypatch.setattr(palette, "set_accent", lambda key: key)
    accent = next(k for k, v in palette.ACCENTS.items() if v == palette.COLORS["accent"])

    class Win(app_settings.SettingsMixin):
        theme, save_dir, _extras = "dark", "", {}
        queue = types.SimpleNamespace(set_max_concurrent=lambda q, n: None, segments=8, tasks=[])

        def _nothing(self, *a, **k):          # the rest of the window: not this test's
            pass

        _sync_concurrency = _apply_web_settings = _apply_network_settings = _nothing
        _apply_throttle = _apply_appearance = _save_settings = refresh = _nothing

    Win()._apply_settings({"save_dir": "", "max_concurrent": 3, "segments": 8,
                           "verify_tls": True, "speed_limit": "Unlimited", "theme": "dark",
                           "accent": accent, "sched_en": False, "sched_start": "02:00",
                           "sched_stop": "08:00"})
    assert told.wait(5), "the running engine was not told"


def test_upnp_is_given_the_port_the_running_engine_listens_on(monkeypatch):
    """aria2 keeps the port it started with; Settings' new one waits for its
    next start. UPnP opened the new one at once and closed the old (list #7)."""
    d = aria2d.Aria2Daemon()
    d.port, d.secret = 6800, "s"
    monkeypatch.setattr(d, "_post", lambda port, secret, method, params, timeout=0:
                        {"listen-port": "51990"} if method == "aria2.getGlobalOption"
                        else pytest.fail(method))
    monkeypatch.setattr(aria2d, "DAEMON", d)
    monkeypatch.setattr(utils, "LISTEN_PORT", 6000)
    assert torrent.listen_port() == 51990
    assert torrent.wanted_listen_port() == 6000
    d.port = 0                                       # none running: the setting's
    assert torrent.listen_port() == 6000


def test_a_proxy_aria2_cannot_use_is_not_handed_to_it(monkeypatch):
    """aria2 takes http proxies only: started with a socks5:// one it exits
    at once (28), and every torrent failed (2026-11-06)."""
    monkeypatch.setattr(utils, "PROXY_TORRENTS", True)
    for given, handed in (("socks5://127.0.0.1:1080", ""), ("http://127.0.0.1:3128",
                          "http://127.0.0.1:3128"), ("127.0.0.1:3128", "127.0.0.1:3128")):
        monkeypatch.setattr(utils, "PROXIES", {"http": given, "https": given})
        assert torrent.proxy_url() == handed, given


def test_no_ratio_limit_with_a_time_seeds_for_the_time(monkeypatch):
    """Settings: "0 = no ratio limit". Left unsaid, aria2's ratio is 1.0, so
    with 30 minutes set seeding stopped at 1.0 before the time was up (list #8):
    0.0 is said, at the start and to a running daemon."""
    o = _opts(monkeypatch, SEED_ENABLED=True, SEED_RATIO=0, SEED_MINUTES=30)
    assert "--seed-ratio=0.0" in o and "--seed-time=30" in o
    live = _live(monkeypatch, SEED_ENABLED=True, SEED_RATIO=0.0, SEED_MINUTES=30)
    assert (live["seed-ratio"], live["seed-time"]) == ("0.0", "30")


# ---- a proxy the engine cannot use holds torrents (2026-11-10) -------------------
# b11881e let aria2 start without a socks proxy saved earlier: torrents then
# connected straight from this address while Settings showed a proxy.
SOCKS = {"http": "socks5://user:hunter2@127.0.0.1:1080",
         "https": "socks5://user:hunter2@127.0.0.1:1080"}
HTTP_PROXY = {"http": "http://127.0.0.1:3128", "https": "http://127.0.0.1:3128"}


def _proxy(monkeypatch, proxies, for_torrents=True):
    monkeypatch.setattr(utils, "PROXIES", proxies)
    monkeypatch.setattr(utils, "PROXY_TORRENTS", for_torrents)
    return torrent.proxy_refused()


def test_only_a_proxy_the_engine_cannot_use_holds_torrents(monkeypatch):
    why = _proxy(monkeypatch, SOCKS)
    assert "socks5" in why and "Settings" in why
    assert "hunter2" not in why and "user" not in why, "the proxy's sign-in is in the message"
    assert _proxy(monkeypatch, HTTP_PROXY) == ""
    assert _proxy(monkeypatch, None) == "" and _proxy(monkeypatch, {}) == ""
    assert _proxy(monkeypatch, SOCKS, for_torrents=False) == "", "kept off the proxy on purpose"


class _Untouched:
    """The daemon, which nothing may ask anything of."""
    def __getattr__(self, name):
        raise AssertionError("the torrent engine was asked for %s" % name)


def test_a_torrent_started_then_fails_in_words_and_asks_the_engine_nothing(tmp_path, monkeypatch):
    import task as T
    _proxy(monkeypatch, SOCKS)
    monkeypatch.setattr(torrent, "aria2c_path", lambda: "aria2c")
    monkeypatch.setattr(aria2d, "DAEMON", _Untouched())
    t = T.DownloadTask("magnet:?xt=urn:btih:" + "a" * 40, str(tmp_path / "magnet_.bin"))
    torrent.TorrentDownloader(t).run()
    assert t.status == T.ERROR
    assert "proxy" in t.error and "Settings" in t.error, t.error
    assert not t.error.startswith("Torrent engine unavailable"), "read as the engine's fault"


def test_the_engine_is_not_started_for_anything_else_either(tmp_path, monkeypatch):
    """The metadata fetch for a waiting magnet, a drawer's question: no
    daemon, so nothing of a torrent leaves from this address."""
    monkeypatch.setattr(utils, "app_data_dir", lambda: str(tmp_path))
    _proxy(monkeypatch, SOCKS)
    d = aria2d.Aria2Daemon()
    monkeypatch.setattr(d, "_attach", lambda: pytest.fail("looked for a daemon to attach to"))
    monkeypatch.setattr(d, "_spawn", lambda: pytest.fail("started a daemon"))
    assert d.ensure() is False
    _proxy(monkeypatch, HTTP_PROXY)
    monkeypatch.setattr(d, "_attach", lambda: False)
    monkeypatch.setattr(d, "_spawn", lambda: True)
    monkeypatch.setattr(d, "_purge", lambda: None)
    monkeypatch.setattr(d, "_reap_others", lambda: None)
    assert d.ensure() is True


def test_the_window_says_so_once_and_only_of_what_the_list_holds(monkeypatch):
    import inspect
    import types
    import task as T
    from gui2.app import DownloadAppV2
    _proxy(monkeypatch, SOCKS)
    monkeypatch.setattr(utils, "_requests_speak_socks", lambda: False, raising=False)
    said = []
    plain = T.DownloadTask("https://example.test/a.zip", "C:/dl/a.zip", filename="a.zip")
    plain.status = T.COMPLETED
    video = T.DownloadTask("https://www.youtube.com/watch?v=abcdefghijk", "C:/dl/v.mp4")
    magnet = T.DownloadTask("magnet:?xt=urn:btih:" + "b" * 40, "C:/dl/magnet_.bin")
    win = types.SimpleNamespace(queue=types.SimpleNamespace(tasks=[plain, video]),
                                _toasts=types.SimpleNamespace(show=lambda *a, **k: said.append(a)))
    DownloadAppV2._say_proxy_hold(win)
    assert said == [], "a finished download and a video were said to be held"
    win.queue.tasks.append(magnet)
    DownloadAppV2._say_proxy_hold(win)
    assert len(said) == 1 and said[0][1] == "Torrents are on hold" and "socks5" in said[0][2]
    plain.status = T.PAUSED
    DownloadAppV2._say_proxy_hold(win)
    assert said[-1][1] == "Torrents and downloads are on hold"
    win.queue.tasks.remove(magnet)
    DownloadAppV2._say_proxy_hold(win)
    assert said[-1][1] == "Downloads are on hold"
    _proxy(monkeypatch, HTTP_PROXY)
    DownloadAppV2._say_proxy_hold(win)
    assert len(said) == 3
    src = inspect.getsource(DownloadAppV2.refresh)
    assert "_proxy_hold_due" in src and "self._say_proxy_hold()" in src
    assert "self._proxy_hold_due = True" in inspect.getsource(DownloadAppV2.__init__)


def test_held_downloads_go_back_in_line_once_the_proxy_is_put_right(monkeypatch):
    """Each held download and torrent needed Resume by hand (2026-11-11)."""
    import inspect
    import types
    import task as T
    from gui2.app import DownloadAppV2
    from gui2.app_settings import SettingsMixin
    _proxy(monkeypatch, SOCKS)
    monkeypatch.setattr(utils, "_requests_speak_socks", lambda: False, raising=False)
    plain = T.DownloadTask("https://example.test/a.zip", "C:/dl/a.zip", filename="a.zip")
    magnet = T.DownloadTask("magnet:?xt=urn:btih:" + "c" * 40, "C:/dl/magnet_.bin")
    failed = T.DownloadTask("https://example.test/b.zip", "C:/dl/b.zip", filename="b.zip")
    plain.status, plain.error = T.ERROR, utils.proxy_unusable()
    magnet.status, magnet.error = T.ERROR, torrent.proxy_refused()
    failed.status, failed.error = T.ERROR, "HTTP 404 Not Found"
    resumed = []
    win = types.SimpleNamespace(queue=types.SimpleNamespace(
        tasks=[plain, magnet, failed], resume_task=resumed.append))
    SettingsMixin._release_proxy_holds(win)
    assert resumed == [], "let go while the proxy was still one it cannot use"
    _proxy(monkeypatch, HTTP_PROXY)
    SettingsMixin._release_proxy_holds(win)
    assert resumed == [plain, magnet], "a held one stayed held, or a real failure went again"
    # put right in Settings, and found as the app starts
    assert "self._release_proxy_holds()" in inspect.getsource(SettingsMixin._apply_settings)
    init = inspect.getsource(DownloadAppV2.__init__)
    assert init.index("self._release_proxy_holds()") > init.index("self._load_state()")


def test_the_status_bar_theme_button_keeps_the_chosen_accent(monkeypatch):
    """apply_theme sets gui.theme's accent to the theme's own; the Settings
    paths set the chosen one after it, the status bar's button did not, and
    toggles and accent icons went back to purple until the next save."""
    import gui.theme as gtheme
    from gui2 import app_settings, palette

    class Window:
        theme = "dark"

        def _save_settings(self):
            pass

        def _reskin(self):
            pass

    monkeypatch.setattr(app_settings.QTimer, "singleShot", lambda *a: None)
    try:
        gtheme.apply_theme(palette.set_theme("dark"))
        palette.set_accent("green")
        app_settings.SettingsMixin._toggle_theme(Window())
        assert gtheme.THEME == "light"
        assert gtheme.ACCENT == palette.ACCENTS["green"] == palette.COLORS["accent"]
    finally:
        gtheme.apply_theme("dark")
        palette.set_theme("dark")
        palette.set_accent("purple")


def test_system_theme_on_light_windows_and_accent_reach_gui_theme(monkeypatch):
    """'system' on a light-mode Windows gives gui.theme.TEXT the light theme's
    text colour, and a new accent reaches gui.theme.ACCENT."""
    import gui.theme as gtheme
    from gui2 import palette
    monkeypatch.setattr(palette, "_system_is_light", lambda: True)
    try:
        resolved = palette.set_theme("system")
        gtheme.apply_theme(resolved)
        assert resolved == "light"
        assert gtheme.THEME == "light"
        assert gtheme.TEXT == gtheme.LIGHT["text"]
        # Calling apply_theme("system") directly also resolves it via palette
        gtheme.apply_theme("system")
        assert gtheme.THEME == "light"
        assert gtheme.TEXT == gtheme.LIGHT["text"]
        # Accent reaches gui.theme.ACCENT
        hexv = palette.set_accent("green")
        assert gtheme.ACCENT == hexv == palette.ACCENTS["green"]
    finally:
        gtheme.apply_theme("dark")
        palette.set_theme("dark")
        palette.set_accent("purple")

