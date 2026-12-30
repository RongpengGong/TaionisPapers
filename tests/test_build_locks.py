"""Release builds install exact versions: the locks must keep up with pyproject.toml and the workflow."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {"macos-arm64": "darwin", "macos-x64": "darwin", "windows-x64": "win32"}


def _name(text):
    return re.sub(r"[-_.]+", "-", re.match(r"[A-Za-z0-9._-]+", text).group()).lower()


def _wanted(platform):
    text = (ROOT / "pyproject.toml").read_text("utf-8")
    found = []
    for key in ("dependencies", "dev", "build"):
        block = re.search(rf"^{key} = \[(.*?)\]\s*(?:#.*)?$", text, re.M | re.S).group(1)
        for item in re.findall(r'"([^"]+)"', block):
            marker = re.search(r"sys_platform == '(\w+)'", item)
            if not marker or marker.group(1) == platform:
                found.append(_name(item))
    assert {"pymupdf", "pytest", "pyinstaller"} <= set(found)
    return found


@pytest.mark.parametrize("lock, platform", LOCKS.items())
def test_lock_pins_every_dependency_with_a_hash(lock, platform):
    text = (ROOT / "packaging" / "locks" / f"{lock}.txt").read_text("utf-8")
    entries = re.findall(r"^[A-Za-z0-9].*(?:\n +--hash=.*)*", text, re.M)
    assert entries and all(re.match(r"[\w.-]+==\S+", e) and "--hash=sha256:" in e for e in entries)
    missing = set(_wanted(platform)) | {"hatchling", "editables"}
    missing -= {_name(e.split("==")[0]) for e in entries}
    assert not missing, f"run packaging/update_locks.py: {lock} lacks {sorted(missing)}"


def test_workflow_installs_each_lock():
    flow = (ROOT / ".github" / "workflows" / "build.yml").read_text("utf-8")
    assert sorted(re.findall(r"^\s+lock: (\S+)$", flow, re.M)) == sorted(LOCKS)
    assert "--require-hashes -r packaging/locks/${{ matrix.lock }}.txt" in flow
