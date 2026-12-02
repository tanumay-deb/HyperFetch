"""The oldest Python the project says it runs on is one its pinned packages
install on. yt-dlp 2026.11.23 needs 3.11 (yt-dlp dropped 3.10 in October
2026); pyproject and CI still said 3.10, and both CI jobs on 3.10 failed to
install it (release 2.8.12, 2026-12-02)."""
import os
import re
from importlib import metadata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _floor(spec):
    m = re.search(r">=\s*(\d+)\.(\d+)", spec or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def test_the_python_we_claim_is_one_yt_dlp_installs_on():
    need = _floor(metadata.metadata("yt-dlp").get("Requires-Python"))
    toml = open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8").read()
    claimed = _floor(re.search(r'requires-python\s*=\s*"([^"]+)"', toml).group(1))
    assert claimed >= need, "pyproject says Python %d.%d, yt-dlp needs %d.%d" % (claimed + need)
    ci = open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8").read()
    tested = [tuple(int(x) for x in v.split(".")) for v in
              re.findall(r'"(\d+\.\d+)"', re.search(r"python:\s*\[([^\]]+)\]", ci).group(1))]
    assert min(tested) >= need, "CI tests Python %s; yt-dlp needs %d.%d" % (tested, *need)
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    said = re.search(r"needs Python (\d+)\.(\d+)\+", readme)
    assert said and (int(said.group(1)), int(said.group(2))) >= need
