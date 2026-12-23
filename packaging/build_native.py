"""Build the Rust library, queue, retrieval planner, and text kernels."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _fts_flags(folder: Path) -> list[str]:
    """Use only the SDK headers. The host provides SQLite at run time."""
    compiler = shutil.which(os.environ["CC"]) if os.environ.get("CC") else shutil.which("cc") or shutil.which("clang")
    if not compiler:
        print("No C compiler found. Using built-in SQLite ranking.")
        return []
    probe = subprocess.run([compiler, "-fsyntax-only", "-x", "c", "-"], capture_output=True, input=b"""
        #include <sqlite3ext.h>
        int probe(fts5_api *fts, const sqlite3_api_routines *api) {
            return fts->iVersion && api->bind_pointer != 0;
        }
    """)
    if probe.returncode:
        print("Compatible SQLite extension headers not found. Using built-in SQLite ranking.")
        return []
    obj = folder / "phrase.o"
    subprocess.run([compiler, "-O3", "-fPIC", "-Wall", "-Wextra", "-c",
                    str(ROOT / "native" / "phrase.c"), "-o", str(obj)], check=True)
    return ["--cfg", "papermap_fts", "-C", f"link-arg={obj}"]


def _core(folder: Path, test: bool) -> Path:
    crate = ROOT / "native" / "core"
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "build" / "cargo")).resolve()
    env = {**os.environ, "PYO3_PYTHON": sys.executable, "CARGO_TARGET_DIR": str(target)}
    if test:
        subprocess.run(["cargo", "test", "--locked"], cwd=crate, env=env, check=True)
    subprocess.run(["cargo", "build", "--release", "--features", "extension", "--locked"],
                   cwd=crate, env=env, check=True)
    lib = {"darwin": "libpapermap_core.dylib", "win32": "papermap_core.dll"}.get(
        sys.platform, "libpapermap_core.so")
    dest = folder / ("papermap_core.pyd" if sys.platform == "win32" else "papermap_core.so")
    staging = dest.with_suffix(".tmp")
    shutil.copyfile(target / "release" / lib, staging)
    os.replace(staging, dest)
    return dest


def build(*, test: bool = False) -> tuple[Path, Path]:
    ext = {"darwin": ".dylib", "win32": ".dll"}.get(sys.platform, ".so")
    folder = ROOT / "build" / "native"
    folder.mkdir(parents=True, exist_ok=True)
    lib = folder / ("papermap_matcher" + ext)
    source = ROOT / "native" / "matcher.rs"
    if test:
        tests = folder / ("matcher-tests.exe" if os.name == "nt" else "matcher-tests")
        subprocess.run(["rustc", "--edition", "2021", "--test", str(source), "-o", str(tests)],
                       cwd=folder, check=True)
        subprocess.run([str(tests)], cwd=folder, check=True)
    subprocess.run(["rustc", "--edition", "2021", "--crate-type", "cdylib", "-O",
                    "--remap-path-prefix", f"{ROOT}=.", *_fts_flags(folder), str(source), "-o", str(lib)],
                   cwd=folder, check=True)
    core = _core(folder, test)
    # Check ABI, platform and architecture with the same interpreter as the build.
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PAPERMAP_DISABLE_NATIVE": "0"}
    subprocess.run([sys.executable, "-m", "papermap", "--check-native"], env=env, cwd=ROOT, check=True)
    return lib, core


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="Run the native unit tests before building.")
    print(build(test=parser.parse_args().test))
