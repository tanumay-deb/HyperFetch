"""Play now: an unfinished plain download opened in VLC
(specs/2026-12-27-play-while-downloading-design.md).

VLC reads the ``.hfdownload`` file by its content, and lets it be renamed
while it plays, so a download that finishes meanwhile finishes as always
(measured 2026-12-27). Windows' own players go by the name and cannot open
it. Torrents, streams and yt-dlp downloads are not offered: they have their
own files and engines.
"""
import os
import subprocess
import sys

import downloader
import hls
import torrent
import utils
import yt_dl

MiB = 1024 * 1024
VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm", ".ts",
              ".mpg", ".mpeg", ".wmv", ".flv"}
MEDIA_EXTS = VIDEO_EXTS | {".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav"}
READY_MIN = 8 * MiB             # whole from the start, at least
READY_SHARE = 100               # ... or 1% of the file


def _ext(t):
    return os.path.splitext(t.filename or t.save_path or "")[1].lower()


def can_play(t):
    """A plain download of a video or sound file."""
    return (_ext(t) in MEDIA_EXTS
            and not torrent.is_torrent_task(t.url, t.filename)
            and not hls.is_hls(t.url, t.filename)
            and not yt_dl.is_ytdlp_task(t))


def ready(t):
    """Enough of the start is on disk for VLC, and an MP4's index too."""
    if not utils.existing_temp_path(t):
        return False
    total = t.total_size
    need = READY_MIN if total <= 0 else min(max(READY_MIN, total // READY_SHARE), total)
    if t.front() < need:
        return False
    where = getattr(t, "play_index", None)
    if where is None:                   # not read yet: only an MP4 may need it
        return _ext(t) not in downloader.MP4_EXTS
    return where is False or t.has_bytes(*where)


def needs_whole(t):
    """Sent in one piece with its index at the end: it cannot play early."""
    where = getattr(t, "play_index", None)
    return not t.supports_range and bool(where) and not t.has_bytes(*where)


def vlc_path():
    """vlc.exe as Windows knows it, or ""."""
    try:
        import winreg
    except ImportError:
        return ""
    keys = [(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\vlc.exe", "")
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)]
    keys.append((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VideoLAN\VLC", "InstallDir"))
    for root, key, value in keys:
        try:
            with winreg.OpenKey(root, key) as k:
                found = winreg.QueryValueEx(k, value)[0]
        except OSError:
            continue
        if value == "InstallDir":
            found = os.path.join(found, "vlc.exe")
        if found and os.path.isfile(found):
            return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        found = os.path.join(base, "VideoLAN", "VLC", "vlc.exe") if base else ""
        if found and os.path.isfile(found):
            return found
    return ""


def launch(path):
    """Open `path` in VLC. The frozen app's QT_PLUGIN_PATH (PyInstaller's
    PySide6 hook) and its own folder on PATH are not VLC's: its Qt 5 would
    load our Qt 6 plugins."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH")}
    own = getattr(sys, "_MEIPASS", "") if getattr(sys, "frozen", False) else ""
    if own:
        key = next((k for k in env if k.upper() == "PATH"), "PATH")
        env[key] = os.pathsep.join(p for p in env.get(key, "").split(os.pathsep)
                                   if os.path.normcase(p) != os.path.normcase(own))
    subprocess.Popen([vlc_path(), os.path.normpath(path)], env=env, close_fds=True)
