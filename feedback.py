"""Send feedback: the Google Form, opened in the browser with the app's
version and the OS filled in. HyperFetch sends nothing itself; the person
reads the form and decides what to send (asked 2026-12-01).

FORM_URL is the form's pre-filled link with the sample answers replaced by
{version} and {os}. Empty: the feature is off, and the status bar link and
the About page's button are hidden. installer.iss has the same form's link
for the uninstall survey (FeedbackUrl); tests/test_feedback.py keeps the two
on one form.
"""
import platform
import sys
import urllib.parse

FORM_URL = ("https://docs.google.com/forms/d/e/1FAIpQLScLqrKhQdzWFf-WDcPGnhX1xlfbJJ6C1N5YW5JVjjpjeBQoKg/viewform"
            "?usp=pp_url&entry.645232226={version}&entry.841044536={os}")


def form_url(app_version):
    """The form's link with this version and this OS in it, URL-encoded: an
    OS string has spaces and symbols."""
    q = lambda s: urllib.parse.quote(str(s), safe="")
    return FORM_URL.format(version=q(app_version), os=q(os_name()))


def os_name():
    """platform.platform(), with Windows 11 named so. Windows 11 is still NT
    10.0 and told apart only by its build, 22000 and up; Python before 3.12
    called it "Windows-10-…" (a source run on 3.11, 2026-12-01)."""
    name = platform.platform()
    if sys.platform == "win32" and name.startswith("Windows-10-"):
        try:
            if sys.getwindowsversion().build >= 22000:
                name = "Windows-11-" + name[len("Windows-10-"):]
        except (AttributeError, OSError):
            pass
    return name


def available():
    return bool(FORM_URL)


def open_form(app_version):
    """Open the form in the default browser - the only thing that happens."""
    import webbrowser
    webbrowser.open(form_url(app_version))
