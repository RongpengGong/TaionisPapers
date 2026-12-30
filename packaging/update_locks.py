"""Write packaging/locks/*.txt: the exact packages (with hashes) each release build installs.

  python packaging/update_locks.py             after changing dependencies in pyproject.toml; keeps the other pins
  python packaging/update_locks.py --upgrade   move everything to the newest versions, then test before a release

Needs uv. Every platform is resolved on any machine; commit the three files together.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "packaging" / "locks"
PYTHON = "3.12"  # the version in .github/workflows/build.yml
# hatchling and editables build PaperMap itself, so that step downloads nothing unpinned either
BUILD_TOOLS = "hatchling\neditables\n"
TARGETS = {
    # name: (platform, oldest macOS its wheels may require, extra constraints)
    "macos-arm64": ("aarch64-apple-darwin", "14.0", ""),
    # PyMuPDF 2.x lacks Intel Mac wheels. Newer 1.x wheels miss words split across lines
    # in test_reader_performance.py on this platform.
    "macos-x64": ("x86_64-apple-darwin", "13.0", "pymupdf==1.26.7\n"),
    "windows-x64": ("x86_64-pc-windows-msvc", None, ""),
}


def main() -> None:
    LOCKS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tools = Path(tmp) / "build.in"
        tools.write_text(BUILD_TOOLS, "utf-8")
        for name, (platform, macos, extra) in TARGETS.items():
            limits = Path(tmp) / f"{name}.constraints"
            limits.write_text(extra, "utf-8")
            env = {**os.environ, **({"MACOSX_DEPLOYMENT_TARGET": macos} if macos else {})}
            subprocess.run(["uv", "pip", "compile", "--quiet", "pyproject.toml", str(tools), "--extra", "dev",
                            "--extra", "build", "--python-version", PYTHON, "--python-platform", platform,
                            "--constraint", str(limits), "--generate-hashes", "--no-annotate",
                            "--custom-compile-command", "python packaging/update_locks.py",
                            "--output-file", str(LOCKS / f"{name}.txt"), *sys.argv[1:]],
                           cwd=ROOT, env=env, check=True)
            print(name, sum(line[0].isalnum() for line in (LOCKS / f"{name}.txt").read_text("utf-8").splitlines() if line))


if __name__ == "__main__":
    main()
