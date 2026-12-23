"""Local drafting checks. These are review prompts, never a support verdict."""
from __future__ import annotations

import json
import re
from collections import Counter

from . import citecheck, writing

MARKER = re.compile(r"\[(P\d+)\]")
NUMBER = re.compile(r"(?<![A-Za-z0-9.])\d+(?:[.,]\d+)?\s*[%％]?(?![A-Za-z0-9])")
CERTAINTY = re.compile(r"证明了?|必然|完全消除|毫无疑问|\b(?:proves?|always|definitively|unquestionably|beweist|zweifelsfrei)\b", re.I)
CAUSE = re.compile(r"导致|引起|因果关系|\b(?:caus(?:e|es|ed)|results? in|drives?|prevents?|verursacht|führt zu)\b", re.I)
CONTRAST = re.compile(r"相比|相反|不一致|相较|相互矛盾|\b(?:in contrast|unlike|whereas|compared with|im gegensatz)\b", re.I)
OBSERVATIONAL = re.compile(r"观察性|横断面|回顾性|相关性|observational|cross.sectional|retrospective|association|beobachtungsstudie", re.I)


def _numbers(s):
    return {re.sub(r"\s+", "", n).replace("％", "%").replace(",", ".") for n in NUMBER.findall(s)}


def audit(registry, draft):
    """Report source integrity, stray references and high-risk language per sentence."""
    cards, sources, issues = {}, [], []
    ids = {s["id"]: s["paper_id"] for s in draft["sources"]}
    usage = Counter(MARKER.findall(draft["raw"]))
    for s in draft["sources"]:
        sid = s["id"]
        paper = registry.get_paper(s["paper_id"])
        if not paper or s.get("missing"):
            sources.append(dict(marker=sid, missing=True))
            if usage[sid]:
                issues.append({"reason": "来源已移除", "detail": sid, "at": ""})
            continue
        card = json.loads(paper["card_json"] or "{}")
        changed = bool(s.get("token") and s["token"] != writing.source_token(paper))
        if changed and usage[sid]:
            issues.append({"reason": "来源卡片或题录有更新，请重新核对", "detail": sid, "at": ""})
        if usage[sid] and not (paper["year"] and paper["title"] and writing._who(paper)[0] != "Anon"):
            issues.append({"reason": "题录缺少作者、年份或标题", "detail": sid, "at": ""})
        excerpt = card.get("one_sentence", "") or next(iter(card.get("key_findings") or []), "")
        sources.append(dict(marker=sid, missing=False, id=paper["id"], title=paper["title"] or str(paper["id"]),
                            year=paper["year"], excerpt=excerpt, uses=usage[sid], changed=changed))
        cards[sid] = (_numbers(paper["card_json"] or ""), bool(OBSERVATIONAL.search(str(card.get("design", "")))))
    claims = with_sources = 0
    for i, para in enumerate(draft["raw"].splitlines(), 1):
        for j, part in enumerate(citecheck.SENT_SPLIT.split(para), 1):
            sent = re.sub(r"\[缺少证据[:：][^\]]*\]", "", part).strip()
            markers = set(MARKER.findall(sent))
            clean = MARKER.sub("", sent)
            if not re.search(r"\w", clean) or clean.lstrip().startswith("#"):
                continue
            claims += 1
            known = markers.intersection(cards)
            with_sources += bool(known)
            problems = []
            if not known:
                problems.append("这句话没有可追溯的引用")
            if markers.difference(ids) or citecheck.NUM_CIT.search(clean) or re.search(r"\[[Pp]\s*\d", clean):
                problems.append("发现未关联的引用标记")
            if CERTAINTY.search(clean):
                problems.append("结论语气较强，请核对适用范围")
            if known and CAUSE.search(clean) and any(cards[k][1] for k in known):
                problems.append("引用含观察性设计，请核对因果表述")
            if len(known) < 2 and CONTRAST.search(clean):
                problems.append("比较结论可能还需要另一方的证据")
            if known:
                numbers = _numbers(clean) - set().union(*(cards[k][0] for k in known))
                if numbers:
                    problems.append("引用卡片中未找到这些数字")
            for reason in problems:
                detail = sent[:340]
                if reason == "引用卡片中未找到这些数字":
                    detail = ", ".join(sorted(numbers)[:8]) + " · " + detail
                issues.append(dict(reason=reason, at=f"¶ {i}.{j}", detail=detail))
    return dict(total=claims, cited=with_sources, used=len(usage.keys() & cards.keys()),
                sources=sources, issues=issues[:200], count=len(issues))
