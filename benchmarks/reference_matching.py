"""Time the complete DOI-less matching stage against a generated library."""
import argparse
import random
import sys
import tempfile
from pathlib import Path

from desktop import WORDS, digest, emit, timed


def run(root, folder, count, papers, repetitions):
    sys.path[:0] = [str(root / "src"), str(root)]
    import papermap
    from papermap import citecheck, native_core
    from papermap.registry import Registry

    assert Path(papermap.__file__).resolve().is_relative_to(root.resolve())
    rng = random.Random(614)
    titles = [" ".join(rng.choices(WORDS, k=15)) for _ in range(papers)]
    registry = Registry(folder / "fixture.db")
    try:
        with registry.transaction() as con:
            con.executemany("INSERT INTO papers(id,title,status,created_at,updated_at) VALUES (?,?,'done','2026','2026')",
                            enumerate(titles, 1))
        expected = rng.sample(range(1, papers+1), count)
        refs = [f"Lee A. {titles[pid-1]}. Demo J. 2025." for pid in expected]
        if hasattr(citecheck, "reference_match"):
            def check():
                result, ambiguous = citecheck.reference_match.resolve(registry, refs)
                assert not ambiguous
                return [result[entry] for entry in refs]
        else:
            def check():
                return [citecheck.match_reference(registry, e)["id"] for e in refs]
        emit("version", app=papermap.__version__, native=bool(native_core.engine()), refs=count, papers=papers)

        def verify(ids):
            assert ids == expected
            return dict(digest=digest(ids), correct=len(ids))
        timed("match", repetitions, check, verify)
    finally:
        registry.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--papers", type=int, default=100_000)
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        run(args.repo, Path(tmp), args.count, args.papers, args.reps)
