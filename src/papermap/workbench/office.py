"""Read-only, bounded text previews of Word and Excel files.

No extraction to disk, field evaluation, fetching external resources or opening
the user's document in another app. Office files from a project and from the
standalone picker are handled identically. Compare *accepted* text in Word,
and (sheet name, cell) including formulas in Excel.
"""
from __future__ import annotations

import difflib
import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

SUFFIXES = {".docx", ".xlsx"}
MAX_FILE = 24 * 1024**2
MAX_XML = 16 * 1024**2
MAX_TEXT = 800_000
MAX_CHANGES = 1000
INVALID = "无法读取文件。请选择未加密的 .docx 或 .xlsx 文件。"
LIMIT = "文件超过预览上限，请缩小文档或拆分工作表后再试。"
MISMATCH = "请用同一格式的两个文件进行比较。"


class OfficeError(ValueError):
    pass


class _SafeTree(ET.TreeBuilder):
    depth = 0
    count = 0

    def doctype(self, *args):
        raise OfficeError(INVALID)

    def start(self, tag, attrs):
        self.depth += 1
        self.count += 1
        if self.depth > 96 or self.count > 240_000:
            raise OfficeError(LIMIT)
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def _xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    if archive.getinfo(name).file_size > MAX_XML:
        raise OfficeError(LIMIT)
    raw = archive.read(name)
    return ET.fromstring(raw, parser=ET.XMLParser(target=_SafeTree()))


def _tag(n):
    return n.tag.rsplit("}", 1)[-1]


def _word(archive):
    body = _xml(archive, "word/document.xml").find("{*}body")
    if body is None:
        raise OfficeError(INVALID)
    paragraphs = []
    total = edits = 0

    def read(node, kind=""):
        tag = _tag(node)
        if tag in {"p", "instrText", "delInstrText", "drawing", "object", "pict"}:
            return
        if tag in {"del", "delText", "moveFrom"}:
            kind = "del"
        elif tag in {"ins", "moveTo"}:
            kind = "ins"
        if tag in {"t", "delText", "tab", "br", "cr"}:
            value = {"tab": "\t", "br": "\n", "cr": "\n"}.get(tag, node.text or "")
            if value:
                yield kind, value
        for child in node:
            yield from read(child, kind)

    for p in body.iter():
        if _tag(p) != "p":
            continue
        chunks = []
        for child in p:
            for kind, value in read(child):
                total += len(value)
                if total > MAX_TEXT:
                    raise OfficeError(LIMIT)
                if chunks and chunks[-1][0] == kind:
                    chunks[-1][1].append(value)
                else:
                    chunks.append((kind, [value]))
                    edits += bool(kind)
        if chunks:
            paragraphs.append([[kind, "".join(lines)] for kind, lines in chunks])
        if len(paragraphs) > 4000 or edits > 15_000:
            raise OfficeError(LIMIT)
    return {"type": "docx", "paragraphs": paragraphs, "edits": edits}


def _rich_text(node):
    return "".join(part.text or "" for part in node.iter() if _tag(part) == "t")


def _column_no(col):
    answer = 0
    for letter in col:
        answer = answer * 26 + ord(letter) - 64
    return answer


def _book(archive):
    book = _xml(archive, "xl/workbook.xml")
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    targets = {}
    for rel in rels:
        if rel.get("TargetMode", "").lower() == "external":
            continue
        target = posixpath.normpath(posixpath.join("/xl", rel.get("Target", ""))).lstrip("/")
        if re.fullmatch(r"xl/worksheets/[^/]+\.xml", target):
            targets[rel.get("Id")] = target
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = [_rich_text(n) for n in _xml(archive, "xl/sharedStrings.xml") if _tag(n) == "si"]
    sheets, seen, names = [], set(), set()
    total = count = skipped = 0
    for sheet in book.findall("./{*}sheets/{*}sheet"):
        rel = next((v for k, v in sheet.items() if k.endswith("}id")), None)
        target = targets.get(rel)
        if not target:
            skipped += 1
            continue
        name = sheet.get("name", "")
        if not name or len(name) > 128 or name in names or target in seen:
            raise OfficeError(INVALID)
        seen.add(target)
        names.add(name)
        if len(seen) > 80:
            raise OfficeError(LIMIT)
        cells, columns, addresses = [], set(), set()
        for cell in _xml(archive, target).iterfind("./{*}sheetData/{*}row/{*}c"):
            raw = cell.findtext("{*}v", "")
            formula = cell.findtext("{*}f", "")
            mode = cell.get("t")
            if mode == "s":
                if not raw.isdigit() or int(raw) >= len(strings):
                    raise OfficeError(INVALID)
                raw = strings[int(raw)]
            elif mode == "inlineStr":
                raw = _rich_text(cell)
            elif mode == "b":
                raw = {"0": "FALSE", "1": "TRUE"}.get(raw, raw)
            if not (raw or formula):
                continue
            address = cell.get("r", "")
            m = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", address)
            if not m or address in addresses or _column_no(m[1]) > 16384 or int(m[2]) > 1048576:
                raise OfficeError(INVALID)
            addresses.add(address)
            columns.add(m[1])
            total += len(raw) + len(formula)
            count += 1
            if count > 40_000 or total > MAX_TEXT:
                raise OfficeError(LIMIT)
            cells.append([m[1], int(m[2]), raw, formula])
        cells.sort(key=lambda c: (c[1], _column_no(c[0])))
        sheets.append({"name": name, "hidden": sheet.get("state", "visible") != "visible",
                       "columns": sorted(columns, key=_column_no), "cells": cells})
    if not sheets:
        raise OfficeError(INVALID)
    return {"type": "xlsx", "sheets": sheets, "skipped": skipped, "count": count}


def preview(data: bytes, suffix: str) -> dict:
    if suffix.lower() not in SUFFIXES:
        raise OfficeError(INVALID)
    if len(data) > MAX_FILE:
        raise OfficeError(LIMIT)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 3000 or sum(item.file_size for item in entries) > MAX_XML * 3:
                raise OfficeError(LIMIT)
            if len(set(archive.namelist())) != len(entries) or any(
                info.flag_bits & 1 or info.filename.startswith("/") or "\\" in info.filename or
                ".." in info.filename.split("/") or info.filename.lower().endswith("vbaproject.bin") or
                info.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED) for info in entries
            ):
                raise OfficeError(INVALID)
            return _word(archive) if suffix.lower() == ".docx" else _book(archive)
    except OfficeError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, OSError, zlib.error, KeyError, LookupError,
            ValueError, OverflowError, RuntimeError, EOFError):
        raise OfficeError(INVALID) from None


def read_file(path: Path) -> dict:
    if not path.is_file() or path.stat().st_size > MAX_FILE:
        raise OfficeError(LIMIT)
    with path.open("rb") as src:
        return preview(src.read(MAX_FILE + 1), path.suffix)


def _accepted(doc):
    return [s for p in doc.get("paragraphs", ()) if (s := "".join(v for k, v in p if k != "del"))]


def _cell_values(doc):
    return {(s["name"], col + str(row)): (value, formula)
            for s in doc.get("sheets", ()) for col, row, value, formula in s["cells"]}


def compare(before: dict | None, after: dict | None) -> dict:
    if before and after and before["type"] != after["type"]:
        raise OfficeError(MISMATCH)
    fmt = (before or after or {})["type"]
    a, b = before or {}, after or {}
    changes = []
    total = 0

    def change(location, old, new):
        nonlocal total
        total += 1
        if total <= MAX_CHANGES:
            changes.append({"at": location, "old": old, "new": new})

    if fmt == "docx":
        left, right = _accepted(a), _accepted(b)
        for tag, i, j, k, end in difflib.SequenceMatcher(None, left, right).get_opcodes():
            if tag != "equal":
                for n in range(max(j-i, end-k)):
                    change("¶ " + str(k+n+1 if k+n < end else i+n+1),
                           left[i+n] if i+n < j else "", right[k+n] if k+n < end else "")
    else:
        def display(val):
            if not val:
                return ""
            return ("=" + val[1] + "\n" if val[1] else "") + val[0]

        left, right = _cell_values(a), _cell_values(b)
        for key in dict.fromkeys((*left, *right)):
            if left.get(key) != right.get(key):
                change(" · ".join(key), display(left.get(key)), display(right.get(key)))
    return {"type": fmt, "total": total, "changes": changes}
