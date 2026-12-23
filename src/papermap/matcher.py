"""Optional local text kernels for preprint matching, indexing and search previews."""
from __future__ import annotations

import ctypes
import functools
import logging
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)
_WORD = "abcdefghijklmnopqrstuvwxyz0123456789"
_NAME = "papermap_matcher" + {"darwin": ".dylib", "win32": ".dll"}.get(sys.platform, ".so")


def _library() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "native" / _NAME
    # Never search the cwd, the user's knowledge folder, or PATH for libraries.
    root = Path(__file__).resolve().parents[2]
    if (root / "native" / "matcher.rs").is_file():
        return root / "build" / "native" / _NAME
    return Path(__file__).with_name(_NAME)


@functools.lru_cache(maxsize=1)
def _load():
    path = _library()
    if not path.is_file():
        return None
    try:
        # CDLL releases the GIL for this call. Retain the function (and DLL) for the session.
        run = ctypes.CDLL(os.fspath(path)).papermap_match_v1
        run.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                        ctypes.c_void_p, ctypes.c_size_t]
        run.restype = ctypes.c_int
        if _run(run, b"hcc1\0[hcc]", b"t\0hcc", 2) != b"\0\1":
            raise ValueError("matcher self-test failed")
        return run
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        log.warning("Native matcher unavailable, using Python: %s", exc)
        return None


def _native():
    return None if os.environ.get("PAPERMAP_DISABLE_NATIVE") == "1" else _load()


def engine() -> str:
    return "Rust" if _native() else "Python"


def _tokenize(run, data: bytes, singles: bool = True) -> str | None:
    # Each Han character contributes at most one unigram, one adjacent
    # bigram and two spaces. UTF-8 needs at least three bytes per Han char.
    capacity = len(data) * 4
    buf = ctypes.create_string_buffer(capacity)
    n = run(data, len(data), buf, capacity, int(singles))
    return buf[:n].decode() if 0 <= n <= capacity else None


@functools.lru_cache(maxsize=1)
def _load_han():
    path = _library()
    if not path.is_file():
        return None
    try:
        run = ctypes.CDLL(os.fspath(path)).papermap_han_v2
        run.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        run.restype = ctypes.c_ssize_t
        fixture = "肝癌肝 𠀀".encode()
        if (_tokenize(run, fixture) != "肝 癌 肝癌 癌肝 𠀀" or
                _tokenize(run, fixture, singles=False) != "肝癌 癌肝"):
            raise ValueError("Han indexing self-test failed")
        return run
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        log.warning("Native Han indexer unavailable, using Python: %s", exc)
        return None


def han_tokens(text: str, *, singles: bool = True) -> str | None:
    """Return None on unsupported input, including a previous native build."""
    if os.environ.get("PAPERMAP_DISABLE_NATIVE") == "1" or not (run := _load_han()):
        return None
    try:
        return _tokenize(run, text.encode(), singles)
    except (UnicodeError, ValueError, OSError, ctypes.ArgumentError, OverflowError):
        return None


PAIR_BYTES = (36 * 36 + 6) // 7


def _mask(run, data: bytes) -> bytes | None:
    buf = ctypes.create_string_buffer(PAIR_BYTES)
    if run(data, len(data), buf, PAIR_BYTES) == 0:
        return buf.raw.rstrip(b"\0")
    return None


@functools.lru_cache(maxsize=1)
def _load_mask():
    path = _library()
    if not path.is_file():
        return None
    try:
        run = ctypes.CDLL(os.fspath(path)).papermap_ascii_pairs_v1
        run.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
        run.restype = ctypes.c_int
        if _mask(run, b"Aa H2,a.a") != b"\x01" + bytes(39) + b"\x01":
            raise ValueError("two-character index self-test failed")
        return run
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        log.warning("Native two-character index unavailable, using Python: %s", exc)
        return None


def ascii_pairs(text: str) -> bytes | None:
    if os.environ.get("PAPERMAP_DISABLE_NATIVE") == "1" or not (run := _load_mask()):
        return None
    try:
        return _mask(run, text.encode())
    except (UnicodeError, ValueError, OSError, ctypes.ArgumentError, OverflowError):
        return None


def _bounds(run, data: bytes, query: bytes, width: int) -> tuple[int, int] | None:
    out = (ctypes.c_size_t * 2)()
    if run(data, len(data), query, len(query), width, out) == 0 and out[0] <= out[1] <= len(data):
        return out[0], out[1]
    return None


@functools.lru_cache(maxsize=1)
def _load_snippet():
    path = _library()
    if not path.is_file():
        return None
    try:
        run = ctypes.CDLL(os.fspath(path)).papermap_snippet_v1
        run.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        run.restype = ctypes.c_int
        if _bounds(run, "前言𠀀HcC正文".encode(), b"hcc", 2) != (3, 16):
            raise ValueError("snippet self-test failed")
        return run
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        log.warning("Native search previews unavailable, using Python: %s", exc)
        return None


def snippet_finder(terms: list[str], width: int = 90) -> Callable[[bytes], tuple[int, int] | None] | None:
    """Prepare a bounded literal query once per page of results."""
    if (os.environ.get("PAPERMAP_DISABLE_NATIVE") == "1" or not 1 <= width <= 65536
            or not 1 <= len(terms) <= 8 or any(not t or "\0" in t or len(t) > 64 for t in terms)):
        return None
    if not (run := _load_snippet()):
        return None
    try:
        query = "\0".join(terms).encode()
    except UnicodeEncodeError:
        return None

    def find(data: bytes) -> tuple[int, int] | None:
        try:
            return _bounds(run, data, query, width)
        except (ValueError, OSError, ctypes.ArgumentError, OverflowError):
            return None
    return find


def _run(run, data: bytes, query: bytes, count: int) -> bytes | None:
    result = (ctypes.c_ubyte * count)()
    if run(data, len(data), query, len(query), result, count) == 0:
        return bytes(result)
    return None


def _encode(tree) -> str:
    op, value = tree
    if op == "t":
        if not value or "\0" in value:
            raise ValueError("non-native term")
        return "t\0" + value
    return f"{op}\0{len(value)}\0" + "\0".join(_encode(x) for x in value)


def compile_query(tree):
    """Compile the existing AND/OR tree once, preserving ASCII word boundaries."""
    if tree is None:
        return lambda _: False
    op, value = tree
    if op == "t":
        if not value:  # an explicitly quoted empty expression
            return lambda s: re.search(r"(?<![a-z0-9])(?![a-z0-9])", s) is not None
        size = len(value)

        def contains(text):
            start = text.find(value)
            while start >= 0:
                end = start + size
                if ((not start or text[start - 1] not in _WORD)
                        and (end == len(text) or text[end] not in _WORD)):
                    return True
                start = text.find(value, start + 1)
            return False
        return contains
    children = [compile_query(x) for x in value]
    if op == "or":
        def any_child(text):
            for child in children:
                if child(text):
                    return True
            return False
        return any_child

    def all_children(text):
        for child in children:
            if not child(text):
                return False
        return True
    return all_children


class TextBatch:
    """Keep either one UTF-8 buffer or a Python list, never a copy per watch."""

    def __init__(self, rows: list[dict]):
        self.count = len(rows)
        texts = [f"{r['title']} {r['abstract']}".lower() for r in rows]
        self._data = None
        if self.count >= 128 and _native() and not any("\0" in t for t in texts):
            try:
                self._data = b"\0".join(t.encode() for t in texts)
            except UnicodeEncodeError:  # malformed upstream text still has Python semantics
                pass
        self._texts = texts if self._data is None else None

    def match(self, tree) -> bytes:
        if tree is None:
            return bytes(self.count)
        if self._data is not None and (run := _native()):
            try:
                mask = _run(run, self._data, _encode(tree).encode(), self.count)
                if mask is not None:
                    return mask
            except (ValueError, OSError, ctypes.ArgumentError):
                pass
        if self._texts is None:
            self._texts = self._data.decode().split("\0")
            self._data = None
        include = compile_query(tree)
        return bytes(include(t) for t in self._texts)
