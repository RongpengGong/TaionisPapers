"""Notes as a stream of small cards: a paper's "My notes" and the library-wide jots (随笔).

A paper keeps all its note cards in its ``<stem>.notes.md`` (one file, so phone sync, search,
recaps and Obsidian keep working). Each card starts with a marker line::

    <!-- pm-note id=3f9a1c2e created=2026-11-28T14:03:12 -->

and the card that is still being written also carries ``draft``. Files written before cards
existed have no markers: their content becomes the first card (AI-discussion summaries, figure
explanations and Zotero notes that were appended to them become cards of their own). Nothing the
user wrote is dropped; the first save simply adds the markers.

Jots are not tied to one paper: each is a Markdown file in ``knowledge/notes/`` with a small
front matter, and can link to papers and fields with ``[[...]]`` like any other note.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path

from .kb_writer import atomic_write

_LOCK = threading.RLock()
_MARK = re.compile(r"^<!-- pm-note ([^>]*?) -->[ \t]*$", re.M)
_ATTR = re.compile(r"(\w+)(?:=(\S+))?")
_BOILERPLATE = re.compile(r"^\s*[（(][^）)]*(PaperMap|程序)[^）)]*[）)]\s*$")
# Sections that PaperMap itself appended to old notes files: each becomes a card of its own.
_APPENDED = re.compile(r"^## (?:与 AI 讨论|Discussion with AI|来自 Zotero 的笔记|Notes from Zotero|.+ 讲解（p\.\d+）)", re.M)
_MINE_HEAD = re.compile(r"^\s*##\s+(与我相关的点|Relevance to me)\s*\n", re.S)
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
HINTS = {
    "zh": "（你写的内容 PaperMap 不会改动；它只在每张卡片前加一行隐藏标记。）",
    "en": "(PaperMap never changes what you write; it only adds a hidden marker line before each card.)",
}
HEADERS = {k: ("# 我的笔记 · {title}" if k == "zh" else "# My notes · {title}") + "\n\n" + v + "\n" for k, v in HINTS.items()}
# The hint written before notes became cards: replaced on the next save, since markers are now added.
_OLD_HINTS = {"（这个文件完全属于你，PaperMap 永远不会改动它。）": HINTS["zh"],
              "(This file is yours; PaperMap never changes it.)": HINTS["en"]}
JOTS_DIR = "notes"


def when(created: str) -> str:
    """How a card's time is shown: old cards only know their day."""
    created = created or ""
    return created[:10] if created.endswith("T00:00:00") else created[:16].replace("T", " ")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_id() -> str:
    return secrets.token_hex(4)


def written(text: str | None) -> bool:
    """Whether a piece of notes holds anything the user wrote, beyond headings and hints."""
    for line in (text or "").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and not _BOILERPLATE.match(s) and s not in ("-", "*", "—") \
                and not _MARK.match(s):
            return True
    return False


def header_for(title: str, language: str) -> str:
    return HEADERS["en" if language in ("en", "de") else "zh"].format(title=(title or "")[:120])


# ------------------------------------------------------------------ one paper's notes file
def _legacy(chunk: str, fallback: str) -> tuple[str, list[dict]]:
    """Split text without markers into (header, cards)."""
    lines = chunk.split("\n")
    i = 0
    while i < len(lines) and (not lines[i].strip() or re.match(r"#\s", lines[i]) or _BOILERPLATE.match(lines[i])):
        i += 1
    header = "\n".join(lines[:i]).strip()
    rest = _MINE_HEAD.sub("", "\n".join(lines[i:]), count=1)
    starts = [m.start() for m in _APPENDED.finditer(rest)]
    bounds = [0] + [s for s in starts if s > 0] + [len(rest)]
    cards = []
    for a, b in zip(bounds, bounds[1:]):
        body = rest[a:b].strip()
        if not written(body):
            continue
        m = _DATE.search(body.split("\n", 1)[0]) if _APPENDED.match(body) else None
        cards.append({"id": "l" + hashlib.sha1(body.encode()).hexdigest()[:8],
                      "created": f"{m.group(1)}T00:00:00" if m else "", "draft": False, "body": body})
    # undated old text was written before the first dated section after it (or when the file last changed)
    later = fallback
    for c in reversed(cards):
        if c["created"]:
            later = c["created"]
        else:
            c["created"] = later
    return header, cards


def parse(text: str, fallback_created: str = "") -> tuple[str, list[dict]]:
    """(header, cards) of a notes file; cards in file order (oldest first)."""
    text = (text or "").replace("\r\n", "\n")
    fallback = fallback_created or now()
    marks = list(_MARK.finditer(text))
    header, cards = _legacy(text[:marks[0].start()] if marks else text, fallback)
    seen = {c["id"] for c in cards}
    for k, m in enumerate(marks):
        end = marks[k + 1].start() if k + 1 < len(marks) else len(text)
        attrs = {a: (v or True) for a, v in _ATTR.findall(m.group(1))}
        cid = str(attrs.get("id") or "")
        if not re.fullmatch(r"[0-9a-z]{1,16}", cid) or cid in seen:
            cid = new_id()
        seen.add(cid)
        created = str(attrs.get("created") or fallback)
        cards.append({"id": cid, "created": created, "draft": attrs.get("draft") is True,
                      "body": text[m.end():end].strip("\n").rstrip()})
    return header, cards


def serialize(header: str, cards: list[dict]) -> str:
    for was, now_ in _OLD_HINTS.items():
        header = header.replace(was, now_)
    out = [header.strip()] if header.strip() else []
    for c in cards:
        mark = f"<!-- pm-note id={c['id']} created={c['created']}{' draft' if c.get('draft') else ''} -->"
        out.append(mark + "\n" + c["body"].strip())
    return "\n\n".join(out) + "\n"


def ensure_file(path: Path, title: str, language: str, body: str = "") -> None:
    """Create the initial header under the same lock as the first manual edit."""
    with _LOCK:
        if path.exists():
            return
        cards = [{"id": new_id(), "created": now(), "draft": False, "body": body.strip()}] if written(body) else []
        atomic_write(path, serialize(header_for(title, language), cards))


def load(path: Path) -> tuple[str, list[dict]]:
    if not path.exists():
        return "", []
    stamp = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    return parse(path.read_text("utf-8"), stamp)


def plain(text: str) -> str:
    """Readable Markdown without the card markers (for the phone, the model and search)."""
    header, cards = parse(text)
    if not cards:
        return header + ("\n" if header else "")
    parts = [header] if header else []
    for c in cards:
        parts.append(f"*{c['created'][:16].replace('T', ' ')}*\n\n{c['body']}")
    return "\n\n---\n\n".join(parts) + "\n"


def save_card(path: Path, card_id: str | None, body: str, *, finish: bool = False,
              title: str = "", language: str = "zh") -> dict | None:
    """Create or update one card. Without an id a new card is started (a draft unless `finish`).
    An empty draft is removed. Returns the card, or None when nothing is left."""
    body = (body or "").replace("\r\n", "\n").strip()
    with _LOCK:
        header, cards = load(path)
        if not header:
            header = header_for(title, language)
        card = next((c for c in cards if c["id"] == card_id), None) if card_id else None
        if card is None and card_id and not body:
            return None
        if card is None:
            if not body:
                return None
            card = {"id": card_id if card_id and re.fullmatch(r"[0-9a-z]{1,16}", card_id) else new_id(),
                    "created": now(), "draft": not finish, "body": body}
            if finish:
                # A selection can become a completed note while the composer still has a draft.
                insert_at = next((i for i, existing in enumerate(cards) if existing.get("draft")), len(cards))
                cards.insert(insert_at, card)
            else:
                for existing in cards:
                    existing["draft"] = False
                cards.append(card)
        else:
            card["body"] = body
            if finish:
                card["draft"] = False
        if not body:
            cards.remove(card)
            card = None
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, serialize(header, cards))
        return card


def delete_card(path: Path, card_id: str, trash: Path | None = None) -> bool:
    with _LOCK:
        header, cards = load(path)
        card = next((c for c in cards if c["id"] == card_id), None)
        if card is None:
            return False
        if trash is not None and written(card["body"]):
            trash.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            atomic_write(trash / f"{stamp}-{path.stem}-{card_id}.md", card["body"] + "\n")
        cards.remove(card)
        atomic_write(path, serialize(header, cards))
        return True


def append_card(path: Path, body: str, title: str = "", language: str = "zh") -> dict | None:
    """A finished card at the end (AI discussion summaries, figure explanations, Zotero notes)."""
    with _LOCK:
        header, cards = load(path)
        body = (body or "").strip()
        if not body:
            return None
        card = {"id": new_id(), "created": now(), "draft": False, "body": body}
        # keep the user's unfinished card last, so it is still the one being written
        drafts = [c for c in cards if c.get("draft")]
        cards = [c for c in cards if not c.get("draft")] + [card] + drafts
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, serialize(header or (header_for(title, language) if title else ""), cards))
        return card


# ------------------------------------------------------------------ jots (随笔)
def jots_dir(knowledge_dir: Path) -> Path:
    return knowledge_dir / JOTS_DIR


def _jot_file(knowledge_dir: Path, jot_id: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-z]{1,16}", jot_id or ""):
        return None
    folder = jots_dir(knowledge_dir)
    return next(iter(sorted(folder.glob(f"*-{jot_id}.md"))), None) if folder.is_dir() else None


def _read_jot(f: Path) -> dict | None:
    try:
        text = f.read_text("utf-8").replace("\r\n", "\n")
    except OSError:
        return None
    meta, body = {}, text
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
        body = text[m.end():]
    jid = meta.get("id") or f.stem.rsplit("-", 1)[-1]
    stamp = datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")
    return {"id": jid, "created": meta.get("created") or stamp, "updated": meta.get("updated") or stamp,
            "draft": meta.get("draft") == "true", "body": body.strip(), "file": f.name}


def list_jots(knowledge_dir: Path) -> list[dict]:
    """All jots, newest first (the one still being written comes first)."""
    folder = jots_dir(knowledge_dir)
    out = [j for j in (_read_jot(f) for f in folder.glob("*.md")) if j] if folder.is_dir() else []
    out.sort(key=lambda j: (j["draft"], j["created"]), reverse=True)
    return out


def get_jot(knowledge_dir: Path, jot_id: str) -> dict | None:
    f = _jot_file(knowledge_dir, jot_id)
    return _read_jot(f) if f else None


def _write_jot(f: Path, jot: dict) -> None:
    head = [f"id: {jot['id']}", f"created: {jot['created']}", f"updated: {jot['updated']}"]
    if jot.get("draft"):
        head.append("draft: true")
    atomic_write(f, "---\n" + "\n".join(head) + "\n---\n\n" + jot["body"].strip() + "\n")


def save_jot(knowledge_dir: Path, jot_id: str | None, body: str, *, finish: bool = False) -> dict | None:
    body = (body or "").replace("\r\n", "\n").strip()
    with _LOCK:
        f = _jot_file(knowledge_dir, jot_id) if jot_id else None
        jot = _read_jot(f) if f else None
        if jot is None:
            if not body:
                return None
            for other in list_jots(knowledge_dir):  # one unfinished jot at a time
                if other["draft"]:
                    other["draft"] = False
                    _write_jot(jots_dir(knowledge_dir) / other["file"], other)
            created = now()
            jid = jot_id if jot_id and re.fullmatch(r"[0-9a-z]{1,16}", jot_id) else new_id()
            jot = {"id": jid, "created": created, "updated": created, "draft": not finish, "body": body}
            f = jots_dir(knowledge_dir) / f"{created[:10]}-{created[11:13]}{created[14:16]}-{jid}.md"
            f.parent.mkdir(parents=True, exist_ok=True)
        elif not body:
            f.unlink(missing_ok=True)
            return None
        else:
            jot.update(body=body, updated=now())
            if finish:
                jot["draft"] = False
        _write_jot(f, jot)
        jot["file"] = f.name
        return jot


def add_jot(knowledge_dir: Path, body: str, created: str | None = None) -> dict | None:
    """A finished jot written by PaperMap (an AI summary, today's takeaways, an imported discussion).

    Unlike a new jot the user starts, this leaves the jot they are still writing untouched."""
    body = (body or "").replace("\r\n", "\n").strip()
    if not body:
        return None
    with _LOCK:
        created = created or now()
        jid = new_id()
        jot = {"id": jid, "created": created, "updated": now(), "draft": False, "body": body}
        f = jots_dir(knowledge_dir) / f"{created[:10]}-{created[11:13]}{created[14:16]}-{jid}.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        _write_jot(f, jot)
        jot["file"] = f.name
        return jot


_DISCUSSION_HEAD = re.compile(r"^## (?:与 AI 讨论|Discussion with AI) · (\d{4}-\d{2}-\d{2})[^\n]*$", re.M)
_IMPORTED = ".imported-as-jots.json"


def import_discussions(knowledge_dir: Path) -> int:
    """Discussion summaries that older versions saved in knowledge/discussions/<page>.md become jots,
    one per summary, dated as written. The files stay; each is imported once (again only if it changes)."""
    import json

    folder = knowledge_dir / "discussions"
    if not folder.is_dir():
        return 0
    log_path = folder / _IMPORTED
    try:
        done = json.loads(log_path.read_text("utf-8"))
    except (OSError, ValueError):
        done = {}
    added = 0
    for f in sorted(folder.glob("*.md")):
        try:
            text = f.read_text("utf-8").replace("\r\n", "\n")
        except OSError:
            continue
        sig = hashlib.sha256(text.encode("utf-8")).hexdigest()
        prev = done.get(f.name)
        if prev and prev.get("sig") == sig:
            continue
        seen = set(prev.get("sections", [])) if prev else set()
        title_m = re.match(r"#\s+(.+)", text)
        title = title_m.group(1).strip() if title_m else f.stem
        heads = list(_DISCUSSION_HEAD.finditer(text))
        sections = []
        for i, m in enumerate(heads):
            chunk = text[m.start(): heads[i + 1].start() if i + 1 < len(heads) else len(text)].strip()
            key = hashlib.sha256(chunk.encode("utf-8")).hexdigest()[:16]
            sections.append(key)
            if key in seen or not chunk.split("\n", 1)[1:] or not chunk.split("\n", 1)[1].strip():
                continue
            head, rest = chunk.split("\n", 1)
            add_jot(knowledge_dir, f"{head} · {title}\n\n{rest.strip()}\n\n（knowledge/discussions/{f.name}）",
                    created=f"{m.group(1)}T00:00:00")
            added += 1
        done[f.name] = {"sig": sig, "sections": sorted(set(sections) | seen)}
    atomic_write(log_path, json.dumps(done, ensure_ascii=False, indent=1))
    return added


def delete_jot(knowledge_dir: Path, jot_id: str, trash: Path | None = None) -> bool:
    with _LOCK:
        f = _jot_file(knowledge_dir, jot_id)
        if f is None:
            return False
        if trash is not None:
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(trash / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{f.name}"))
        else:
            f.unlink()
        return True


def _snippet(text: str, terms: list[str], width: int = 90) -> str:
    low = text.lower()
    pos = min((i for i in (low.find(t.lower()) for t in terms) if i >= 0), default=0)
    start = max(0, pos - width)
    s = ("…" if start else "") + text[start:pos + width * 2] + ("…" if pos + width * 2 < len(text) else "")
    return " ".join(s.split())


def search_jots(knowledge_dir: Path, terms: list[str], *, any_term: bool = False, limit: int = 50,
                include_drafts: bool = True, linked_to: set[str] | None = None) -> list[dict]:
    """Jots whose text has all ``terms`` (any of them with ``any_term``), most matches first.

    Jots are small files and few, so they are read directly rather than kept in the paper index.
    Each hit: the jot plus ``snippet`` and ``score`` (number of term occurrences).
    """
    from . import notelinks

    terms = [t for t in (x.strip() for x in terms) if t]
    if not terms:
        return []
    out = []
    for j in list_jots(knowledge_dir):
        if j["draft"] and not include_drafts:
            continue
        if linked_to is not None and not notelinks.links_to(j["body"], linked_to):
            continue
        low = j["body"].lower()
        counts = [low.count(t.lower()) for t in terms]
        if not (any(counts) if any_term else all(counts)):
            continue
        out.append({**j, "snippet": _snippet(j["body"], terms), "score": sum(counts)})
    out.sort(key=lambda j: (-j["score"], j["created"]), reverse=False)
    return out[:limit]


def jot_title(body: str, width: int = 60) -> str:
    """A one-line name for a jot: its first line of text, without Markdown."""
    for line in body.splitlines():
        line = re.sub(r"\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", line)
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|^[#>\-*+\s]+|[*_`]", "", line).strip()
        if line:
            return line if len(line) <= width else line[:width] + "…"
    return ""
