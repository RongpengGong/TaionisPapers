"""Count whole-file SHA-256 calls in repeated maintenance sweeps on generated PDFs."""
import argparse
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
root = parser.parse_args().repo.resolve()
sys.path[:0] = [str(root / "src"), str(root)]

from papermap import __version__, config, evidence, pdf_extract
from papermap.registry import Registry
from tests.conftest import BODY, make_pdf
from tests.test_pipeline import make_pipeline


def run(base, n):
    cfg = config.from_dict(
        {
            "inbox_dirs": [str(base / "inbox")],
            "data_dir": str(base / "data"),
            "taxonomy_file": "liver_omics",
            "update_check": False,
        },
        path=base / "data" / "config.yaml",
    )
    cfg.ensure_dirs()
    reg = Registry(cfg.db_path)
    pipe, comp = make_pipeline(cfg, reg)
    for i in range(n):
        f = make_pdf(base / f"file-{i}.pdf", [f"#Study number {i}\n{BODY}"])
        pid = reg.create_paper(title=f"Study {i}", status="done")
        stat = f.stat()
        reg.upsert_file(pdf_extract.sha256_file(f), str(f), stat.st_size, stat.st_mtime, pid)
    evidence._hash_revision.cache_clear()
    with patch.object(pdf_extract, "sha256_file", wraps=pdf_extract.sha256_file) as sh:
        for stage in ["initial", "unchanged", "cold-cache"]:
            if stage == "cold-cache":
                evidence._hash_revision.cache_clear()
            sh.reset_mock()
            changed = pipe.reindex_all()
            print(json.dumps({"version": __version__, "papers": n, "stage": stage, "indexed": changed,
                              "hash_calls": sh.call_count, "distinct_files": len({x.args[0] for x in sh.call_args_list})}),
                  flush=True)
            assert changed == (n if stage == "initial" else 0)
    for idx in (1, n):
        assert reg.one("SELECT count(*) AS n FROM search_index WHERE paper_id=?", (idx,))["n"] == 1
    assert comp.calls == 0
    reg.close()


for n in (64, 65, 96):
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), n)
