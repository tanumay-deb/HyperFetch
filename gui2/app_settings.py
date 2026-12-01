"""Settings persistence + application for the main window.

`SettingsMixin` is mixed into `DownloadAppV2`; its methods run on the live window
instance (all state is via `self`). Split out of `app.py` to keep that file
focused on the view/lifecycle.
"""
import os
import threading

import shiboken6
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import QTimer

import task as T
import utils
from gui.theme import apply_theme
from gui2 import palette

MAX_CONCURRENT = 3
SEGMENTS = 8


def _parse_rate(text):
    """"500 KB/s" -> bytes per second. 0 for "Unlimited" or anything odd."""
    if not text or "Unlimited" in text:
        return 0
    try:
        n = float(str(text).split()[0])
    except (ValueError, IndexError):
        return 0
    unit = str(text).upper()
    if "MB" in unit:
        return int(n * 1024 * 1024)
    if "KB" in unit:
        return int(n * 1024)
    if "MB/S" in unit or "M" in unit.split("/")[0]:
        return int(n * 1024 * 1024)
    return int(n)


class SettingsMixin:
    # ------------------------------------------------------------- load / save
    def _load_settings(self):
        s = utils.load_json(self._settings_path, {})
        self._extras = dict(s)               # preserves UI-only prefs across saves
        self.save_dir = s.get("save_dir") or utils.default_download_dir()
        if not os.path.isdir(self.save_dir):
            self.save_dir = utils.default_download_dir()
        self.max_concurrent = int(s.get("max_concurrent", MAX_CONCURRENT))
        self.segments = int(s.get("segments", SEGMENTS))
        self.global_speed_limit = int(s.get("global_speed_limit", 0))
        utils.global_limiter.set_limit(self.global_speed_limit)
        self.verify_tls = bool(s.get("verify_tls", True))
        utils.VERIFY_TLS = self.verify_tls
        self.theme = s.get("theme", "dark")
        apply_theme(palette.set_theme(self.theme))    # resolve dark / light / system once for both
        palette.set_accent(s.get("accent", "purple"))  # v2 widgets
        self.pair_token = utils.get_or_create_token()
        self.queues_config = s.get("queues", [{"name": "Main", "max_concurrent": self.max_concurrent}])
        self.scheduler_enabled = bool(s.get("scheduler_enabled", False))
        self.scheduler_start = s.get("scheduler_start", "02:00")
        self.scheduler_stop = s.get("scheduler_stop", "08:00")
        self._apply_network_settings()

    def _save_settings(self):
        data = dict(getattr(self, "_extras", {}))
        data.update({
            "save_dir": self.save_dir,
            "max_concurrent": self.max_concurrent,
            "segments": self.segments,
            "global_speed_limit": getattr(self, "global_speed_limit", 0),
            "verify_tls": getattr(self, "verify_tls", True),
            "theme": getattr(self, "theme", "dark"),
            "accent": next((k for k, v in palette.ACCENTS.items() if v == palette.COLORS["accent"]), "purple"),
            "queues": [{"name": q.name, "max_concurrent": q.max_concurrent} for q in self.queue.queues.values()],
            "scheduler_enabled": getattr(self, "scheduler_enabled", False),
            "scheduler_start": getattr(self, "scheduler_start", "02:00"),
            "scheduler_stop": getattr(self, "scheduler_stop", "08:00"),
        })
        utils.save_json(self._settings_path, data)

    # ------------------------------------------------------------- apply
    def _sync_concurrency(self):
        """Keep the aria2 daemon's own limit wider than the app's - else
        raising a limit appears to do nothing while aria2 holds the extras -
        counting EVERY queue. It was set only when Settings were saved, from
        the Main queue alone: after a restart aria2 ran 8 whatever was chosen,
        and the torrents past that waited inside it, read as Downloading
        (2026-11-03)."""
        utils.MAX_CONCURRENT_DOWNLOADS = sum(
            int(q.max_concurrent) for q in self.queue.queues.values())
        # on a thread: it asks aria2 what seeds, then sets the limit - two
        # calls of up to 3 s each on a busy daemon (audit, 2026-12-01)
        import threading
        try:
            import aria2d
            threading.Thread(target=aria2d.DAEMON.apply_concurrency, daemon=True,
                             name="aria2-limit").start()
        except Exception:
            pass

    def _apply_settings(self, v):
        if os.path.isdir(v["save_dir"]):
            self.save_dir = v["save_dir"]
        self.max_concurrent = v["max_concurrent"]
        self.segments = v["segments"]
        self.queue.set_max_concurrent("Main", v["max_concurrent"])
        self._sync_concurrency()
        self.queue.segments = v["segments"]
        self.verify_tls = v["verify_tls"]
        utils.VERIFY_TLS = v["verify_tls"]
        # the download speed limit: "Unlimited", one from the list, or typed
        bps = utils.parse_speed(v.get("speed_limit"))
        # kept the way the list writes it, so it reads the same next time
        v["speed_limit"] = utils.speed_text(v.get("speed_limit"))
        if "throttle_limit" in v:
            v["throttle_limit"] = utils.speed_text(v["throttle_limit"])
        self.global_speed_limit = bps
        # what the window looks like: it is built again to show a change
        looks = (v["theme"] != self.theme
                 or palette.ACCENTS.get(v["accent"]) != palette.COLORS["accent"]
                 or v.get("font_size", "Medium") != self._extras.get("font_size", "Medium"))
        self.theme = v["theme"]
        apply_theme(palette.set_theme(self.theme))
        palette.set_accent(v["accent"])
        self.scheduler_enabled = v["sched_en"]
        self.scheduler_start = v["sched_start"]
        self.scheduler_stop = v["sched_stop"]
        self._apply_web_settings(v)      # must run BEFORE the line below
        self._extras.update(v)
        self._apply_network_settings()
        self._release_proxy_holds()
        # the torrent engine that is running, too: it read these only as it
        # started (off this thread - a busy daemon answers late)
        import aria2d
        threading.Thread(target=aria2d.DAEMON.apply_preferences, daemon=True,
                         name="aria2-prefs").start()
        self._apply_throttle()           # throttle window may override the global limit
        self._apply_appearance()
        self._save_settings()
        if looks:
            QTimer.singleShot(0, self._reskin)
        self.refresh()

    def _toggle_theme(self):
        """The status bar's button: dark <-> light."""
        self.theme = "light" if palette.active_theme() == "dark" else "dark"
        apply_theme(palette.set_theme(self.theme))
        palette.set_accent(palette.COLORS["accent"])   # apply_theme put the theme's own back
        self._save_settings()
        # after the click that asked: the button is one of what goes
        QTimer.singleShot(0, self._reskin)

    def _reskin(self):
        """Build the window again in the palette now set - theme, accent, font
        size - since widgets fix their colours and sizes as they are built.
        Only the widgets go: the queue and its downloads, the engines and the
        local server run on, and what the window showed comes back. A theme
        change restarted the app until 2026-10-30, and every download with it."""
        d, sb = self.drawer, self.sidebar
        shown = self.queue.get_task(d._tid) if d.isVisible() and d._tid else None
        tab, pinned, folds = d.tabs.currentIndex(), d._pinned, d._folds
        update = (sb._update_text, sb.btn_update.isEnabled())
        graph = (sb.graph._hist, sb.graph._max)
        pill, sort, sort_at = self.pill_group.checkedId(), self.sort.text(), self._last_sort_idx
        search, picked = self.search.text(), self.list.selected_ids()
        scroll = self.list.verticalScrollBar().value()
        for toast in self._toasts.items:
            toast.deleteLater()
        self._toasts.items.clear()
        shiboken6.delete(self.layout())               # _build_ui makes the next one
        for part in self._ui_parts:
            if isinstance(part, QWidget):
                part.hide()
            part.deleteLater()
        self._build_ui()
        self._list_shortcuts()

        self.sidebar.set_update(*update)
        self.sidebar.graph._hist, self.sidebar.graph._max = graph
        if self._sidebar_collapsed:
            self._sidebar_target = 72
            self.sidebar.set_collapsed(True)
            self.sidebar.setFixedWidth(72)
        if pill >= 0:
            self.pill_group.button(pill).setChecked(True)
        self.sort.setText(sort)
        self._last_sort_idx = sort_at
        self.search.setText(search)
        self.drawer._folds = folds
        self._set_filter(self._filter)                # refreshes: the cards are back
        self.list.set_selection(picked)
        if shown:
            self.drawer.open_for(shown, slide=False)
            self.drawer.tabs.setCurrentIndex(tab)
            if pinned:
                self.drawer._toggle_pin()
        QTimer.singleShot(0, lambda: self.list.verticalScrollBar().setValue(scroll))

    def _apply_web_settings(self, v):
        """Web Client page -> web_auth.json.

        Runs before `self._extras.update(v)` and REMOVES the password from `v`,
        because everything left in that dict is written to settings.json in
        plain text. The password belongs only in web_auth.json, hashed.

        The credentials live in web_auth.json rather than settings.json for the
        same reason: settings.json is read and rewritten constantly and has no
        business holding a secret.
        """
        import web_auth
        pw = v.pop("web_password", "") or ""
        if "web_enabled" not in v:
            return                       # dialog without the page (older caller)
        user = (v.get("web_username") or "").strip() or web_auth.DEFAULT_USERNAME
        v["web_username"] = user
        want_on = bool(v.get("web_enabled"))

        try:
            if pw:
                web_auth.set_password(pw, user=user)
            elif user != web_auth.username():
                web_auth.set_username(user)
        except ValueError as e:
            # Too short. Say so and leave the old password alone rather than
            # switching the client on with credentials that were never stored.
            self._web_toast("error", "Password not changed", str(e))
            want_on = want_on and web_auth.has_password()

        if want_on and not web_auth.has_password():
            self._web_toast("error", "Web client not enabled",
                            "Set a password for it first.")
            want_on = False

        web_auth.set_enabled(want_on)
        v["web_enabled"] = want_on

        # LAN access is a second, stricter gate. Refusing silently would leave
        # the toggle looking on while the server stayed on loopback.
        want_lan = bool(v.get("web_lan")) and want_on
        if want_lan:
            why = web_auth.lan_refusal()
            if why:
                self._web_toast("error", "Network access not enabled", why)
                want_lan = False
        was_lan = web_auth.lan_allowed()
        web_auth.set_lan(want_lan)
        v["web_lan"] = want_lan
        if want_lan != was_lan:
            # on needs the server to listen on the network, which it decides
            # as it starts; off is checked on every request (api_server)
            self._web_toast(
                "info",
                *(("Restart to apply", "Network access turns on when HyperFetch restarts.")
                  if want_lan else
                  ("Network access off", "Only this PC can open the web client now.")))

    def _web_toast(self, kind, title, msg):
        try:
            self._toasts.show(kind, title, msg)
        except Exception:
            import logging
            logging.getLogger("hyperfetch.gui").warning("%s: %s", title, msg)

    def _apply_appearance(self):
        """Apply the Appearance font-size setting.

        Two halves: QApplication.setFont covers widgets with no explicit size,
        and palette.set_font_scale drives every size the stylesheet declares
        (a stylesheet font-size always beats the application font, so setting
        the app font alone had almost no visible effect). Inline widget styles
        read the scale when they are constructed, so a change builds the
        window again (_reskin).
        """
        from gui2 import palette
        name = self._extras.get("font_size", "Medium")
        palette.set_font_scale(name)
        pt = {"Small": 9, "Medium": 10, "Large": 12}.get(name, 10)
        app = QApplication.instance()
        if app:
            f = app.font(); f.setPointSize(pt); app.setFont(f)
        # re-generate the stylesheet so the app chrome resizes immediately
        self.setStyleSheet(palette.qss())

    def _release_proxy_holds(self):
        """A download held for a proxy its engine cannot use (utils.PROXY_HOLD)
        goes back in line once Settings no longer has one: each needed Resume
        by hand (2026-11-11). Also as the app starts - held in an earlier run."""
        import torrent as _tor
        for t in list(self.queue.tasks):
            if t.status != T.ERROR or not (t.error or "").startswith(utils.PROXY_HOLD):
                continue
            tor = _tor.is_torrent_task(t.url, t.filename)
            if not (_tor.proxy_refused() if tor else utils.proxy_unusable()):
                self.queue.resume_task(t)

    def _apply_network_settings(self):
        """Push persisted Network/Advanced prefs into the backend globals the
        downloader + torrent engine read each request/launch."""
        ex = self._extras
        mc = ex.get("max_connections")
        utils.MAX_CONNECTIONS = int(mc) if mc else 0
        utils.LINES_OFF = list(ex.get("lines_off") or []) if ex.get("multi_line") else None
        utils.LISTEN_PORT = int(ex.get("listen_port", 0) or 0)
        utils.DISK_CACHE = bool(ex.get("disk_cache", True))
        utils.PREALLOCATE = bool(ex.get("preallocate", False))
        utils.TORRENT_PREVIEW = bool(ex.get("torrent_preview", False))
        utils.SEED_ENABLED = bool(ex.get("seed_enabled", False))
        utils.SEED_RATIO = float(ex.get("seed_ratio", 1.0) or 0)
        utils.SEED_MINUTES = int(ex.get("seed_minutes", 0) or 0)
        utils.MAX_UPLOAD_BPS = _parse_rate(ex.get("upload_limit"))
        utils.HASH_CHECK = bool(ex.get("hash_check", False))
        utils.HLS_TO_MP4 = bool(ex.get("hls_to_mp4", False))
        utils.INCOMPLETE_DIR = ex.get("incomplete_dir", "") or ""
        # Auto-capture allowlist (Settings -> Browser). The Flask /download endpoint
        # reads utils.CAPTURE_EXTS to filter the extension's auto-captures.
        ce = ex.get("capture_exts")
        utils.CAPTURE_EXTS = list(ce) if isinstance(ce, list) else list(utils.DEFAULT_CAPTURE_EXTS)
        utils.SPEED_IN_BYTES = (ex.get("speed_units") == "bytes")
        utils.BADGE_CORNER = ex.get("badge_corner", "top-right")
        hr = ex.get("host_rules")
        utils.HOST_RULES = dict(hr) if isinstance(hr, dict) else {}
        utils.setup_logging(bool(ex.get("debug_log", False)))
        # DNS-over-HTTPS: override the resolver for all in-process HTTP downloads
        import doh
        doh.enable(bool(ex.get("dns_https", False)))
        # On unless turned off: only a site the provider's DNS answers with a
        # block page is looked up again over secure DNS.
        doh.set_auto(bool(ex.get("dns_auto", True)))
        # UPnP: open the torrent listen port on the router (best-effort, threaded).
        # Uses the effective port — the user's setting OR the engine default —
        # because gating on a non-zero LISTEN_PORT meant the mapping never ran
        # for anyone who had not manually picked a port, so no inbound peers.
        import upnp
        if bool(ex.get("upnp", True)):
            import torrent as _tor
            # the port aria2 listens on, asked of it on the thread: a changed
            # setting waits for its next start
            threading.Thread(target=lambda: upnp.map_port(_tor.listen_port()),
                             daemon=True).start()
        else:
            # what this run opened is closed again (it used to stay open)
            threading.Thread(target=upnp.unmap, daemon=True).start()
        ctype = ex.get("connection_type", "Default (Auto)")
        purl = (ex.get("proxy") or "").strip()
        if ctype == "Direct":
            utils.PROXIES = {}                       # force direct, ignore env proxies
        elif purl:
            utils.PROXIES = {"http": purl, "https": purl}
        else:
            utils.PROXIES = None                     # auto / system / env
