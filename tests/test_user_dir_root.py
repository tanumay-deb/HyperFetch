"""A site account's folder under a drive root (B39). The last check compared
with root + os.sep, and a drive root's real path ends in a separator
already ("D:\\\\"): every account's download, folder lookup and quota check
raised "username escaped the download folder"."""
import os

import pytest

import utils


def test_an_account_folder_under_a_drive_root(monkeypatch):
    made = []
    monkeypatch.setattr(os, "makedirs", lambda d, exist_ok=False: made.append(d))
    root = os.path.abspath(os.sep)                # C:\\ here, / elsewhere
    assert utils.user_download_dir(root, "alice") == os.path.join(root, "alice")
    assert made == [os.path.join(root, "alice")]


def test_a_name_that_climbs_out_is_still_refused(tmp_path):
    for bad in ("..", "../x", "a/b", "a\\\\b"):
        with pytest.raises(ValueError):
            utils.user_download_dir(str(tmp_path), bad)
