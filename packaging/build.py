"""Build the Rust/Tauri desktop and its bundled local service.

    python packaging/build.py

macOS: dist/macos.noindex/Taionis Papers.app. Keep test builds and staging copies in
this unindexed directory. Move the final bundle to /Applications/Taionis Papers.app
when installing locally and use the same path for each update.
Windows: dist/TaionisPapers/TaionisPapers.exe.
Build on each target OS (PyInstaller does not cross-compile).
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _desktop() -> Path:
    crate = ROOT / "desktop"
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "build" / "cargo")).resolve()
    env = {**os.environ, "CARGO_TARGET_DIR": str(target)}
    subprocess.run(["cargo", "build", "--release", "--locked"], cwd=crate, env=env, check=True)
    return target / "release" / ("PaperMap.exe" if os.name == "nt" else "PaperMap")


def main() -> int:
    from build_native import build
    from rust_notices import notices

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-only", action="store_true", help="Package without the optional Rust modules")
    options = parser.parse_args()
    subprocess.check_call([sys.executable, str(ROOT / "packaging" / "make_icon.py")])
    dist = ROOT / "dist"
    if sys.platform == "darwin":
        dist = dist / "macos.noindex"
    name = "Taionis Papers" if sys.platform == "darwin" else "TaionisPapers"
    args = [
        sys.executable, "-m", "PyInstaller", str(ROOT / "packaging" / "launcher.py"),
        "--name", name, "--noconfirm", "--clean", "--onedir",
        "--paths", str(ROOT / "src"),
        "--collect-data", "papermap",          # templates, static, prompts, taxonomies
        "--add-data", f"{ROOT / 'LICENSE'}:licenses",
        "--add-data", f"{ROOT / 'THIRD_PARTY_NOTICES.md'}:licenses",
        "--add-data", f"{ROOT / 'src/papermap/extension_examples/event-inspector/handler.py'}:papermap/extension_examples/event-inspector",
        "--collect-submodules", "papermap",
        "--exclude-module", "claude_agent_sdk",
        "--add-data", f"{ROOT / 'src/papermap/workbench/claude_worker.py'}:papermap/workbench",
        "--collect-submodules", "uvicorn",     # uvicorn imports loops/protocols dynamically
        "--hidden-import", "watchdog.observers",
        "--hidden-import", "pystray", "--collect-submodules", "pystray",
        "--osx-bundle-identifier", "com.papermap.app",
        "--distpath", str(dist), "--workpath", str(ROOT / "build"),
        "--specpath", str(ROOT / "build"),
    ]
    # The companion does not need a console or a second windowing runtime.
    args.append("--windowed")
    desktop = None
    if options.python_only:
        args += ["--collect-submodules", "webview", "--collect-data", "webview"]
    else:
        desktop = _desktop()
        args += ["--exclude-module", "webview"]
        for binary in build():
            args += ["--add-binary", f"{binary}:native"]
        manifests = [ROOT / "native" / "core" / "Cargo.toml", ROOT / "desktop" / "Cargo.toml"]
        args += ["--add-data", f"{notices(ROOT, manifests)}:licenses"]
        sysroot = subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
        notice = Path(sysroot) / "share" / "doc" / "rust" / "COPYRIGHT-library.html"
        if notice.is_file():
            args += ["--add-data", f"{notice}:licenses"]
    if sys.platform == "darwin":
        args += ["--icon", str(ROOT / "build" / "PaperMap.icns")]
    elif sys.platform == "win32":
        args += ["--icon", str(ROOT / "build" / "PaperMap.ico")]
    rc = subprocess.call(args, cwd=ROOT)
    if rc == 0 and desktop:
        bin_dir = dist / "Taionis Papers.app" / "Contents" / "MacOS" if sys.platform == "darwin" else dist / name
        target = bin_dir / (name + desktop.suffix)
        target.rename(bin_dir / ("PaperMap-service" + desktop.suffix))
        shutil.copy2(desktop, target)
    if rc == 0 and sys.platform == "darwin":
        _patch_info_plist(dist / "Taionis Papers.app")
    return rc


def _patch_info_plist(app: Path) -> None:
    """Regular Dock app that accepts PDFs dropped on its icon; name and version."""
    import plistlib

    sys.path.insert(0, str(ROOT / "src"))
    from papermap import __version__

    info = app / "Contents" / "Info.plist"
    with open(info, "rb") as fh:
        data = plistlib.load(fh)
    data.pop("LSUIElement", None)
    data.update({
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "PDF document", "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Alternate",
            "LSItemContentTypes": ["com.adobe.pdf"],
        }],
        "CFBundleName": "Taionis Papers",
        "CFBundleDisplayName": "Taionis Papers",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "NSHumanReadableCopyright": "Taionis Papers",
        "NSDocumentsFolderUsageDescription": "Taionis Papers reads the PDFs in the inbox folders you choose.",
        "NSLocalNetworkUsageDescription": "Taionis Papers shares selected papers and reading notes with your paired phone on the same Wi-Fi when you turn on phone sync.",
        "NSDownloadsFolderUsageDescription": "Taionis Papers reads the PDFs in the inbox folders you choose.",
    })
    with open(info, "wb") as fh:
        plistlib.dump(data, fh)
    # the bundle was signed before the plist changed: re-sign ad hoc so macOS accepts it
    subprocess.check_call(["codesign", "--force", "--deep", "--sign", "-", str(app)])


if __name__ == "__main__":
    sys.exit(main())
