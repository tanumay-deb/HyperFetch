"""The README's "Code signing policy" section.

SignPath Foundation's terms (https://signpath.org/terms) want a section of that
name that says who commits and who approves and links the privacy policy, plus
their attribution line once they sign. They turned the 2026-10-06 application
down (not enough downloads yet, December 2026), so the section says nothing is
signed and does not carry their line: it would claim signing that is not done.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ATTRIBUTION = "Free code signing provided by SignPath.io, certificate by SignPath Foundation"


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _section():
    readme = _read("README.md")
    m = re.search(r"^## Code signing policy\s*$(.*?)(?=^## |\Z)", readme, re.M | re.S)
    assert m, "README.md has no section headed 'Code signing policy'"
    return m.group(1)


def test_it_does_not_credit_signpath_while_they_sign_nothing():
    """Put the line back (word for word) when SignPath accepts the project."""
    assert ATTRIBUTION not in _section()


def test_it_says_who_commits_and_who_approves():
    text = _section()
    assert re.search(r"Committers and reviewers", text)
    assert re.search(r"Approvers", text)
    assert text.count("https://github.com/tanumay-deb") >= 2, "the roles name nobody"


def test_it_links_the_privacy_policy():
    assert "https://tanumay-deb.github.io/HyperFetch/privacy.html" in _section()


def test_it_does_not_claim_a_signature_that_is_not_there_yet():
    """Until a release is built with a signing step, the files are not
    signed, and the page has to say so."""
    assert re.search(r"not (yet )?signed", _section())


def test_the_landing_page_links_to_it_by_that_name():
    html = _read("docs", "index.html")
    assert re.search(r"<a\b[^>]*href=\"[^\"]*#code-signing-policy\"[^>]*>\s*Code signing policy\s*</a>",
                     html)
