"""Interactive macOS release check. Send menu shortcuts only to the fixture PID."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    exe = args.app.resolve()
    assert exe.is_file() and exe.name == "PaperMap" and not exe.is_relative_to(Path("/Applications"))
    import Quartz as Q
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication, NSWorkspace

    from Foundation import NSDate, NSRunLoop

    def tick(duration):
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(duration))

    assert Q.CGPreflightPostEventAccess()
    if args.screenshots:
        assert Q.CGPreflightScreenCaptureAccess()
        args.screenshots.mkdir(mode=0o700, exist_ok=False)
    from research_flow import Registry, config, seed

    from papermap import reading_workspace
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cfg = config.from_dict({"data_dir": str(root / "data"), "inbox_dirs": [],
                                "web": {"port": port}, "appearance": {"language": "zh-CN"},
                                "tracking": {"enabled": False}, "catch_downloads": {"enabled": False},
                                "update_check": False, "backup": {"enabled": False}},
                               path=root / "config.yaml")
        cfg.ensure_dirs()
        cfg.save()
        reg = Registry(cfg.db_path)
        try:
            seed(cfg, reg, root)
            reading_workspace.save(cfg, {"mode": "library", "current": "1",
                                        "tabs": [{"id": str(i), "at": i} for i in range(1, 4)]})
        finally:
            reg.close()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PAPERMAP_", "OPENAI_", "DEEPSEEK_"))}
        env.update(HOME=str(root), USERPROFILE=str(root), HTTP_PROXY="http://127.0.0.1:9",
                   HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")
        log = root / "host.log"
        previous = NSWorkspace.sharedWorkspace().frontmostApplication()
        with log.open("wb") as stream:
            proc = subprocess.Popen([str(exe), "--config", str(cfg.path), "app"], cwd=root,
                                    stdout=stream, stderr=subprocess.STDOUT, env=env)

        def windows():
            return [int(w["kCGWindowNumber"]) for w in Q.CGWindowListCopyWindowInfo(
                Q.kCGWindowListOptionOnScreenOnly, Q.kCGNullWindowID)
                if w["kCGWindowOwnerPID"] == proc.pid and w["kCGWindowLayer"] == 0
                and w["kCGWindowBounds"]["Width"] > 500 and w["kCGWindowBounds"]["Height"] > 400]

        def wait(predicate, label, timeout=7):
            end = time.monotonic() + timeout
            while not predicate():
                if time.monotonic() > end or proc.poll() is not None:
                    raise RuntimeError(f"{label} failed, visible windows {windows()}")
                tick(.075)

        def active():
            front = NSWorkspace.sharedWorkspace().frontmostApplication()
            return bool(front and front.processIdentifier() == proc.pid)

        def step(name, n, capture=True):
            wait(lambda: len(windows()) == n, name)
            tick(.48)
            ids = windows()
            assert len(ids) == n
            if capture and args.screenshots:
                subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l" + str(ids[0]),
                                str(args.screenshots / (name + ".png"))], check=True)
            print(json.dumps({"step": name, "windows": n}), flush=True)
            return ids[0]

        command, shift = Q.kCGEventFlagMaskCommand, Q.kCGEventFlagMaskShift

        def key(code, flags=command):
            # A native sheet or window transition may be briefly in front.
            wait(active, "focus before shortcut", 2)
            assert proc.poll() is None and windows(), "release fixture closed"
            for down in (True, False):
                e = Q.CGEventCreateKeyboardEvent(None, code, down)
                Q.CGEventSetFlags(e, flags)
                Q.CGEventPostToPid(proc.pid, e)
                time.sleep(.055)
            tick(.25)

        owner = None
        restore_focus = False
        try:
            wait(lambda: "PaperMap Tauri bridge ready" in log.read_text(errors="replace"), "bridge", 25)
            owner = NSRunningApplication.runningApplicationWithProcessIdentifier_(proc.pid)
            assert Path(owner.executableURL().path()).resolve() == exe
            owner.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
            step("ready", 1, False)
            wait(active, "activate")
            key(53, 0)  # Dismiss the first-run help on the disposable library.
            first = step("library", 1)
            key(35, command | shift)  # command palette
            step("commands", 1)
            key(53, 0)
            key(19)  # Cmd+2
            workbench = step("workbench", 2)
            assert workbench != first
            key(18)
            wait(lambda: windows()[0] == first, "return before workbench reuse")
            key(19)
            assert step("workbench-reuse", 2, False) == workbench
            key(13)
            wait(lambda: windows() == [first], "close workbench")
            key(21)  # Cmd+4
            memory = step("memory", 2)
            assert memory != first
            key(18)  # Cmd+1
            wait(lambda: windows()[0] == first, "return to library")
            key(45, command | shift)  # Cmd+Shift+N
            reader = step("reader", 3)
            key(18)
            wait(lambda: windows()[0] == first, "return to first tab")
            key(45, command | shift)
            assert step("reuse", 3, False) == reader
            key(18)
            wait(lambda: windows()[0] == first, "return before cycling")
            key(48, Q.kCGEventFlagMaskControl)  # Ctrl+Tab
            step("another-tab", 3)
            key(45, command | shift)
            second = step("reader2", 4)
            assert second not in {first, reader, memory}
            key(13)  # Cmd+W, save and close only the active reader
            wait(lambda: second not in windows() and len(windows()) == 3, "save before close")
            assert set(windows()) == {first, memory, reader}
            key(21)
            assert step("reuse-memory", 3, False) == memory
            key(13)
            wait(lambda: set(windows()) == {first, reader}, "close memory")
            restore_focus = active()
            assert owner.terminate()
            assert proc.wait(timeout=20) == 0 and "PaperMap desktop editors saved" in log.read_text(errors="replace")
            print(json.dumps({"saveAndQuit": True, "readerReuse": True, "memoryReuse": True, "workbenchReuse": True}))
        finally:
            if proc.poll() is None:
                if owner is not None:
                    owner.terminate()
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)
            if (restore_focus and previous and not previous.isTerminated()
                    and NSWorkspace.sharedWorkspace().frontmostApplication() is None):
                previous.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
            if sys.exc_info()[0]:
                print(log.read_text(errors="replace")[-1200:], file=sys.stderr)


if __name__ == "__main__":
    main()
