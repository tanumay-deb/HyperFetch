"""The Microsoft Store (MSIX) package: its manifest, logos and build steps.

specs/2026-12-15-microsoft-store-design.md items 1-3. What installer.iss sets
up is declared in packaging/AppxManifest.xml; makeappx on GitHub's Windows
runner checks it against the schema (ci.yml's package job).
"""
import os
import re
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "packaging", "AppxManifest.xml")
NS = {
    "f": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
    "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
    "uap3": "http://schemas.microsoft.com/appx/manifest/uap/windows10/3",
    "desktop": "http://schemas.microsoft.com/appx/manifest/desktop/windows10",
    "desktop2": "http://schemas.microsoft.com/appx/manifest/desktop/windows10/2",
    "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
}


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


@pytest.fixture(scope="module")
def m():
    return ET.parse(MANIFEST).getroot()


def test_identity_is_partner_centers(m):
    """Case matters: Partner Center refuses a package whose values differ."""
    ident = m.find("f:Identity", NS)
    assert ident.get("Name") == "Tanumaydeb.HyperFetch"
    assert ident.get("Publisher") == "CN=BEE0E579-5392-4092-82C6-66339F2DB8BA"
    assert ident.get("Version") == "$VERSION$"           # msix.ps1 fills it in
    assert ident.get("ProcessorArchitecture") == "x64"
    props = m.find("f:Properties", NS)
    assert props.find("f:PublisherDisplayName", NS).text == "Tanumay_deb"
    assert props.find("f:DisplayName", NS).text == "HyperFetch"


def test_names_avoid_what_the_firewall_refuses(m):
    """Microsoft: a DisplayName or Description with "|" or "all" in it can stop
    Windows creating the package's profile."""
    app = m.find("f:Applications/f:Application", NS)
    ve = app.find("uap:VisualElements", NS)
    for text in (ve.get("DisplayName"), ve.get("Description"),
                 m.find("f:Properties/f:DisplayName", NS).text):
        assert "|" not in text and "all" not in text.lower(), text


def test_one_full_trust_app_runs_hyperfetch_exe(m):
    apps = m.findall("f:Applications/f:Application", NS)
    assert len(apps) == 1
    assert apps[0].get("Executable") == "HyperFetch.exe"
    assert apps[0].get("EntryPoint") == "Windows.FullTrustApplication"
    caps = [c.get("Name") for c in m.find("f:Capabilities", NS)]
    assert caps == ["runFullTrust"]


def _ext(m, category):
    found = [e for e in m.iter() if e.get("Category") == category]
    assert len(found) == 1, category
    return found[0]


def test_torrent_files_open_in_it_many_at_once(m):
    fta = _ext(m, "windows.fileTypeAssociation").find("uap3:FileTypeAssociation", NS)
    assert fta.get("Name") == "torrent"
    assert fta.get("MultiSelectModel") == "Player"   # one start, every file (main._open_targets)
    assert fta.get("Parameters") == '"%1"'           # a path with spaces stays one argument
    types = [t.text for t in fta.findall("uap:SupportedFileTypes/uap:FileType", NS)]
    assert types == [".torrent"]


def test_magnet_links_open_in_it_whole(m):
    proto = _ext(m, "windows.protocol").find("uap3:Protocol", NS)
    assert proto.get("Name") == "magnet"
    assert proto.get("Parameters") == '"%1"'         # "&" and spaces: one argument


def test_start_with_windows_is_offered_but_off(m):
    task = _ext(m, "windows.startupTask").find("desktop:StartupTask", NS)
    assert task.get("Enabled") == "false"
    assert _ext(m, "windows.startupTask").get("Executable") == "HyperFetch.exe"


def test_aria2c_may_take_incoming_peers(m):
    rules = _ext(m, "windows.firewallRules").find("desktop2:FirewallRules", NS)
    assert rules.get("Executable") == r"_internal\bin\aria2c.exe"
    got = sorted((r.get("Direction"), r.get("IPProtocol"), r.get("Profile"))
                 for r in rules.findall("desktop2:Rule", NS))
    assert got == [("in", "TCP", "all"), ("in", "UDP", "all")]
    for r in rules.findall("desktop2:Rule", NS):     # the peer port is a setting
        assert not any(k.startswith("LocalPort") for k in r.attrib)


def test_the_rule_names_where_pyinstaller_puts_aria2c():
    """PyInstaller 6 puts data in _internal unless the spec says otherwise; a
    spec that moved it would leave aria2c with no rule and a firewall pop-up."""
    spec = _read("HyperFetch.spec")
    assert "contents_directory" not in spec
    assert "('bin/aria2c.exe', 'bin')" in spec


def test_the_logos_are_the_logo_at_each_size(tmp_path):
    import sys
    sys.path.insert(0, os.path.join(ROOT, "packaging"))
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import msix_assets
    import test_brand_logo as brand
    from PySide6.QtGui import QImage
    written = msix_assets.write(str(tmp_path))
    names = sorted(os.path.basename(p) for p in written)
    assert names == sorted(
        ["StoreLogo.png", "Square44x44Logo.png", "Square150x150Logo.png"]
        + ["Square44x44Logo.targetsize-%d_altform-unplated.png" % s for s in (16, 24, 32, 48, 256)])
    for p in written:
        img = QImage(p)
        size = msix_assets.SIZES[os.path.basename(p)[:-4]]
        assert (img.width(), img.height()) == (size, size), p
        mean, far = brand._apart(brand._drawn(size), img)
        assert mean < 0.5 and far < 0.002, p


def test_the_manifest_names_only_logos_msix_assets_writes(m):
    import sys
    sys.path.insert(0, os.path.join(ROOT, "packaging"))
    import msix_assets
    named = {v for e in m.iter() for k, v in e.attrib.items() if v.startswith("Assets\\")}
    named |= {e.text for e in m.iter() if (e.text or "").startswith("Assets\\")}
    assert named and all(n[len("Assets\\"):-4] in msix_assets.SIZES for n in named), named


def test_msix_ps1_fails_on_ci_without_makeappx():
    """A runner without the Windows SDK must fail the job, not skip the package."""
    script = _read("packaging", "msix.ps1")
    branch = script.split("if (-not $makeappx)", 1)[1].split("}", 1)[0]
    assert "$env:CI" in branch and "throw" in branch
    assert "msix_assets.py" in script and "AppxManifest.xml" in script
    assert "APP_VERSION" in script and '.0"' in script   # four parts, the last 0


def test_ci_packs_it_on_every_push():
    """makeappx checks the manifest against the schema: on every push, not
    first on release day."""
    import yaml
    ci = yaml.safe_load(_read(".github", "workflows", "ci.yml"))
    steps = [s.get("run", "") for s in ci["jobs"]["package"]["steps"]]
    assert any(r.strip() == r".\packaging\msix.ps1" for r in steps)


def test_the_release_keeps_it_for_partner_center_and_does_not_publish_it():
    import yaml
    rel = yaml.safe_load(_read(".github", "workflows", "release.yml"))
    steps = [s for job in rel["jobs"].values() for s in job["steps"]]
    runs = [s.get("run", "") for s in steps]
    assert any(r.strip() == r".\packaging\msix.ps1 -Version ${{ steps.ver.outputs.version }}"
               for r in runs)
    keep = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact")]
    assert len(keep) == 1
    assert keep[0]["with"]["name"] == "store-package-${{ steps.ver.outputs.version }}"
    assert keep[0]["with"]["path"] == "dist/HyperFetch-*.msix"
    assert keep[0]["with"]["if-no-files-found"] == "error"
    attached = [s for s in steps if str(s.get("uses", "")).startswith("softprops/action-gh-release")]
    assert ".msix" not in attached[0]["with"]["files"]   # unsigned: nobody could install it
