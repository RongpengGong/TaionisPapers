"""Manual or explicitly enabled catch-up for failed PubMed watches."""
from __future__ import annotations

import html
import re
from datetime import date

from .doi import normalize
from .metadata import MetadataClient


class EuropePMC:
    API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    def __init__(self, registry, *, client=None):
        # Do not forward the user's OpenAlex key, cookies or NCBI contact address.
        self.client = client or MetadataClient(registry, min_interval_s=0.4, retries=2)

    def supports(self, kind):
        return kind in ("field", "gap")

    def fetch(self, registry, watch, since, per_page):
        q = (watch["query"] or "").strip()
        if not q:
            return []
        if "[" in q or "]" in q:
            raise ValueError("Europe PMC: PubMed field tags are not supported")
        params = {
            "query": f"SRC:MED AND FIRST_IDATE:[{since.isoformat()} TO {date.today().isoformat()}] AND ({q})",
            "resultType": "core", "format": "json", "pageSize": max(1, min(100, per_page)),
        }
        data = self.client._get_json(self.API, params, cache=False)
        if not isinstance(data, dict) or type(data.get("hitCount")) is not int or data["hitCount"] < 0:
            raise RuntimeError("Europe PMC: invalid search response")
        results = (data.get("resultList") or {}).get("result")
        if data["hitCount"] == 0 and not results:
            return []
        if not isinstance(results, list) or not results or len(results) > data["hitCount"]:
            raise RuntimeError("Europe PMC: missing results")
        if not all(isinstance(hit, dict) for hit in results):
            raise RuntimeError("Europe PMC: invalid search response")
        if not any(hit.get("source") == "MED" for hit in results):
            raise RuntimeError("Europe PMC: missing results")
        if any(not str(hit.get("pmid") or "").isdigit() or not (hit.get("title") or "").strip()
               for hit in results if hit.get("source") == "MED"):
            raise RuntimeError("Europe PMC: incomplete MED records")
        return [rec for hit in results if (rec := self.parse(hit))]

    @staticmethod
    def parse(hit):
        pmid = str(hit.get("pmid") or "")
        if hit.get("source") != "MED" or not pmid.isdigit():
            return None
        types = {s.lower() for s in (hit.get("pubTypeList") or {}).get("pubType", [])}
        if types & {"erratum", "published erratum", "retraction of publication", "comment", "editorial"}:
            return None
        authors = [a.get("fullName") for a in (hit.get("authorList") or {}).get("author", []) if a.get("fullName")]
        pmc = hit.get("pmcid") or ""
        year = str(hit.get("pubYear") or "")
        journal = (hit.get("journalInfo") or {}).get("journal") or {}
        doi = normalize(hit.get("doi") or "")

        def plain(key):
            return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", hit.get(key) or "")).split())

        return {
            "title": plain("title").rstrip("."), "abstract": plain("abstractText"), "pmid": pmid,
            "doi": doi, "openalex_id": None, "journal": journal.get("title") or "",
            "authors": authors[:30], "year": int(year) if re.fullmatch(r"[0-9]{4}", year) else None,
            "pub_date": hit.get("firstPublicationDate"), "is_preprint": "preprint" in types,
            "references": [], "oa_urls": [f"pmc:{pmc}"] if re.fullmatch(r"PMC\d+", pmc) else [],
            "landing": f"https://europepmc.org/article/MED/{pmid}",
        }
