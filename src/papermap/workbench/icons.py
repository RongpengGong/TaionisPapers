"""Read the installed app's own PNG artwork. Never fetch at runtime or accept arbitrary paths."""
from __future__ import annotations

import struct
import sys
from functools import lru_cache
from pathlib import Path

_ART = {
    "codex": ("Codex.app/Contents/Resources/electron.icns", "ChatGPT.app/Contents/Resources/icon-codex-light.png"),
    "claude": ("Claude.app/Contents/Resources/electron.icns",),
    "dsh": ("DeepSeek Harness.app/Contents/Resources/icon.icns",),
    "agy": ("Antigravity.app/Contents/Resources/icon.icns",),
    "cursor": ("Cursor.app/Contents/Resources/Cursor.icns", "Cursor.app/Contents/Resources/icon.icns"),
    "workbuddy": ("WorkBuddy.app/Contents/Resources/icon.icns",),
    "qoder": ("Qoder.app/Contents/Resources/icon.icns",),
    "opencode": ("OpenCode.app/Contents/Resources/icon.icns",),
    "zcode": ("ZCode.app/Contents/Resources/icon.icns",),
}
_PNG = b"\x89PNG\r\n\x1a\n"


def png(data: bytes) -> bytes | None:
    if data.startswith(_PNG):
        return data
    if not data.startswith(b"icns"):
        return None
    start, best = 8, None
    while start + 8 <= len(data):
        kind, length = struct.unpack_from(">4sI", data, start)
        if length < 8 or start + length > len(data):
            return None
        if data.startswith(_PNG, start + 8):
            if kind == b"ic07":
                return data[start+8:start+length]
            if kind in (b"ic08", b"ic12", b"ic13"):
                best = data[start+8:start+length]
        start += length
    return best


@lru_cache(maxsize=32)
def native(key: str) -> bytes | None:
    if sys.platform != "darwin":
        return None
    for name in _ART.get(key, ()):
        for directory in (Path("/Applications"), Path.home() / "Applications"):
            path = directory / name
            try:
                if path.is_file() and path.resolve() == path and path.stat().st_size <= 8_000_000:
                    found = png(path.read_bytes())
                    if found:
                        return found
            except OSError:
                continue
    return None
