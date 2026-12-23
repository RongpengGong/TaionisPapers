"""Read bounded project files for the local workbench without following links."""
from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from pathlib import Path

from .snapshot import SKIP_DIRS

MAX_TEXT = 512 * 1024
UNSUPPORTED = "仅支持预览 512 KB 以内的 UTF-8 文本。"
_ALLOWED = set(("p h1 h2 h3 h4 h5 h6 blockquote pre code em strong del sub sup kbd b i s mark ul ol li "
                "main header footer article section aside div span abbr figure figcaption dl dt dd "
                "table thead tbody tfoot tr th td caption br hr").split())


def target(root: Path, rel: str, *, directory: bool = False) -> Path:
    path = root
    if not root.is_absolute() or root.resolve(strict=True) != root or Path(rel).is_absolute() or "\0" in rel:
        raise ValueError
    for part in Path(rel).parts:
        path /= part
        if part.startswith(".") or part in SKIP_DIRS or path.is_symlink():
            raise ValueError
    if not (path.is_dir() if directory else path.is_file()) or path.resolve(strict=True) != path:
        raise ValueError
    return path


def listing(root: Path, path: Path) -> list[dict]:
    items = []
    for child in path.iterdir():
        if child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        try:
            info = child.lstat()
        except OSError:
            continue  # transient files may disappear between list and stat
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            continue
        items.append({"name": child.name, "dir": stat.S_ISDIR(info.st_mode),
                      "rel": child.relative_to(root).as_posix(),
                      "size": info.st_size if stat.S_ISREG(info.st_mode) else None})
    return sorted(items, key=lambda x: (not x["dir"], x["name"].casefold()))[:500]


def read(root: Path, path: Path, limit: int) -> bytes:
    """Open each child from its parent handle on macOS, including the final component."""
    with ExitStack() as stack:
        if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
            flags = os.O_RDONLY | os.O_NOFOLLOW
            directory = os.open(root, flags | os.O_DIRECTORY)
            stack.callback(os.close, directory)
            parts = path.relative_to(root).parts
            for part in parts[:-1]:
                directory = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
            stream = stack.enter_context(os.fdopen(fd, "rb"))
        else:
            stream = stack.enter_context(path.open("rb"))
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError
        return stream.read(limit + 1)


def preview(root: Path, path: Path) -> dict:
    data = read(root, path, MAX_TEXT)
    if len(data) > MAX_TEXT or b"\0" in data:
        raise ValueError(UNSUPPORTED)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(UNSUPPORTED) from exc
    ext = path.suffix.lower()
    result = {"ok": True, "text": text, "bytes": len(data)}
    if ext in {".htm", ".html", ".md", ".markdown"} and len(data) <= 128 * 1024:
        import nh3

        markup = text
        if ext in {".md", ".markdown"}:
            import markdown

            try:
                markup = markdown.markdown(text, extensions=["tables", "fenced_code"])
            except (RecursionError, ValueError):
                return result
        # The client also renders this in a scriptless, originless frame with a closed CSP.
        result["html"] = nh3.clean(markup, tags=_ALLOWED, attributes={}, link_rel=None)
    return result
