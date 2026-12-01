"""Several .torrent files at once: opened together from Explorer, dropped on
the window, or picked in Open Torrent (asked 2026-12-01: "if i select 20 and
click open it doesnt")."""
import os


def test_explorer_offers_open_for_more_than_fifteen_torrent_files():
    """Explorer hides a verb with no MultiSelectModel once more than 15
    items are selected, and Enter then does nothing."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    iss = open(os.path.join(here, "installer.iss"), encoding="utf-8").read()
    line = [ln for ln in iss.splitlines()
            if 'HyperFetch.torrent\\shell\\open"' in ln and "MultiSelectModel" in ln]
    assert line, "the Open verb has no MultiSelectModel"
    assert 'ValueData: "Player"' in line[0] and "Tasks: assoc" in line[0]
