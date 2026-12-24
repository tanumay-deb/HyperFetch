"""Uninstalling gives magnet: links back to the app that had them (B51).

The "assoc" task writes HyperFetch over any magnet: handler there (say,
qBittorrent's) and the uninstall deleted the whole magnet key: magnet links
opened nothing until that app was repaired. The installer keeps the handler
it found and puts it back. Inno Setup is not on this PC: this reads the
script; the release build compiles it."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _code():
    iss = open(os.path.join(ROOT, "installer.iss"), encoding="utf-8").read()
    return iss.split("[Code]", 1)[1]


def test_the_handler_found_is_kept_before_ours_is_written():
    code = _code()
    step = re.search(r"procedure CurStepChanged\(CurStep: TSetupStep\);.*?\nend;", code, re.S)
    assert step, "no install step"
    body = step.group(0)
    assert "ssInstall" in body and "WizardIsTaskSelected('assoc')" in body
    assert "RegQueryStringValue(HKA, MagnetCommand" in body
    assert "RegWriteStringValue(HKA, SavedHandler, 'PreviousMagnet'" in body
    assert "Pos(Lowercase('{#AppExe}')" in body, "our own handler is no one's to keep"


def test_it_is_put_back_after_the_uninstall():
    code = _code()
    assert "procedure RestoreMagnet();" in code
    restore = code.split("procedure RestoreMagnet();", 1)[1].split("\nend;", 1)[0]
    for line in ("RegWriteStringValue(HKA, MagnetCommand, '', Old)",
                 "RegDeleteValue(HKA, SavedHandler, 'PreviousMagnet')"):
        assert line in restore, line
    un = code.split("procedure CurUninstallStepChanged", 1)[1]
    assert "usPostUninstall" in un and "RestoreMagnet();" in un
