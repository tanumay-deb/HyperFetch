"""The source of the GPL programs the builds carry can be found from the README.

Each release since 2.8.8 attaches HyperFetch-<v>-gpl-source.zip; 2.0.1 to 2.8.7
have theirs in one "gpl-sources" release (2026-11-25) that nothing linked to."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_readme_says_where_the_gpl_sources_are():
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    assert "https://github.com/tanumay-deb/HyperFetch/releases/tag/gpl-sources" in readme
    assert "gpl-source.zip" in readme
