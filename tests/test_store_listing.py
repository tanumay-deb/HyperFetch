"""The Microsoft Store listing (store/listing.md) and what it points at.

Checked against Microsoft Store Policies v7.20 and the user's word
(specs/2026-12-15-microsoft-store-design.md, item 6): no video site is named
anywhere in it (the user, 2026-12-16: "dont mention YT in listing"; 10.1.1,
11.2), no other product's name in the search terms (10.1.3), the Deno
dependency at the beginning of the description (10.2.4), "Get past provider
blocks" not described, and Partner Center's limits kept.
"""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LISTING = os.path.join(ROOT, "store", "listing.md")
SITE_NAMES = ["youtube", "youtu.be", "vimeo", "twitch", "dailymotion", "tiktok",
              "instagram", "facebook", "twitter", "reddit", "rumble", "soundcloud",
              "bilibili", "ok.ru", "netflix"]


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _sections():
    """{heading without its [limits]: body}"""
    out = {}
    for part in _read(LISTING).split("\n## ")[1:]:
        head, _, body = part.partition("\n")
        out[re.sub(r"\s*\[.*\]$", "", head).strip()] = body.strip()
    return out


def _lines(section):
    return [x.strip() for x in _sections()[section].splitlines() if x.strip()]


def test_no_video_site_is_named_anywhere_in_the_listing():
    text = _read(LISTING).lower()
    assert [s for s in SITE_NAMES if s in text] == []


def test_the_screenshots_demo_list_names_no_site_either():
    """The pictures are made from store/make_screenshots.py's made-up list."""
    import yt_dl
    text = _read(os.path.join(ROOT, "store", "make_screenshots.py")).lower()
    assert [s for s in SITE_NAMES + list(yt_dl._SITES) if s in text] == []


def test_the_description_starts_with_the_deno_dependency():
    first = _sections()["Description"].split("\n")[0]
    assert "Deno" in first and "install" in first


def test_search_terms_name_no_product_and_no_price():
    terms = _lines("Search terms")
    assert 1 <= len(terms) <= 7
    for t in terms:
        assert len(t) <= 40, t
        assert not re.search(r"free|price|cheap|discount|chrome|edge|firefox|"
                             r"bittorrent|windows|microsoft", t, re.I), t


def test_partner_centers_limits_are_kept():
    features = _lines("Product features")
    assert 1 <= len(features) <= 20
    assert all(len(f) <= 200 for f in features), [f for f in features if len(f) > 200]
    assert len(_sections()["Short description"]) <= 270
    assert len(_sections()["What's new in this version"]) <= 1500
    assert len(_sections()["Copyright and trademark info"]) <= 200
    assert "Search terms" in _sections() and "Notes for certification" in _sections()


def test_provider_blocks_are_not_described():
    """In what is pasted into Partner Center (the file's own header says the rule)."""
    assert "provider" not in "\n".join(_sections().values()).lower()


def test_the_store_copy_is_not_said_to_update_itself():
    """The Store updates the Store copy (design item 4)."""
    text = _read(LISTING).lower()
    assert "updates itself" not in text and "update itself" not in text


def test_the_privacy_url_is_the_store_page_and_it_exists():
    url = _sections()["Privacy policy URL"]
    assert url == "https://tanumay-deb.github.io/HyperFetch/privacy-store.html"
    assert os.path.isfile(os.path.join(ROOT, "docs", "privacy-store.html"))


@pytest.mark.parametrize("name", re.findall(r"`(screenshots/[^`]+\.png)`",
                                            open(LISTING, encoding="utf-8").read()))
def test_each_screenshot_is_there_and_big_enough(name):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from PySide6.QtGui import QImage
    img = QImage(os.path.join(ROOT, "store", *name.split("/")))
    assert not img.isNull(), name
    assert img.width() >= 1366 and img.height() >= 768, (name, img.width(), img.height())


def test_three_screenshots_are_listed():
    assert len(re.findall(r"`screenshots/[^`]+\.png`", _read(LISTING))) == 3
