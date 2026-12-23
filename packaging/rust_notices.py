"""Collect the declared licenses and upstream notices for the current Cargo target."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path


def notices(root: Path, manifests: list[Path]) -> Path:
    version = subprocess.check_output(["rustc", "-vV"], text=True)
    target = next(line.split()[1] for line in version.splitlines() if line.startswith("host:"))
    crates = {}
    for manifest in manifests:
        metadata = subprocess.check_output([
            "cargo", "metadata", "--locked", "--format-version", "1",
            "--filter-platform", target, "--manifest-path", str(manifest),
        ])
        for package in json.loads(metadata)["packages"]:
            if package["source"]:
                crates[package["name"], package["version"]] = package

    output = root / "build" / "RUST-NOTICES.txt"
    output.parent.mkdir(exist_ok=True, parents=True)
    with output.open("w", encoding="utf-8") as fh:
        fh.write("PaperMap · Rust dependencies (including build tools)\n")
        for (name, version), package in sorted(crates.items()):
            folder = Path(package["manifest_path"]).parent
            fh.write(f"\n{'=' * 70}\n{name} {version}\n{package['license'] or ''}\n")
            fh.write(f"https://crates.io/crates/{name}/{version}\n")
            if package["repository"]:
                fh.write(package["repository"] + "\n")
            names = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT", "UNLICENSE")
            paths = [p for p in folder.iterdir() if p.name.upper().startswith(names)]
            if package.get("license_file"):
                paths.append(folder / package["license_file"])
            texts = set()
            for file in sorted(set(paths)):
                files = sorted(file.iterdir()) if file.is_dir() else [file]
                for path in files:
                    if not path.is_file() or not path.resolve().is_relative_to(folder.resolve()):
                        continue
                    text = path.read_text("utf-8", errors="replace")
                    if text and text not in texts:
                        texts.add(text)
                        fh.write(f"\n{path.name}\n{text}\n")
    return output
