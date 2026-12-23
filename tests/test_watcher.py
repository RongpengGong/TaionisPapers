import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from papermap.watcher import Debouncer, Watcher, iter_inbox_pdfs


def test_debouncer_waits_for_stable_size(tmp_path):
    f = tmp_path / "x.pdf"
    f.write_bytes(b"a")
    out = []
    d = Debouncer(out.append, quiet_s=0.2)
    d.touch(str(f))
    d.check_once()
    assert out == []
    f.write_bytes(b"ab")  # still growing
    d.check_once()
    time.sleep(0.25)
    d.check_once()
    assert out == [f]


def test_startup_scan_respects_exclusions(config, pdfs):
    priv = config.inbox_dirs[0] / "_private"
    priv.mkdir()
    (priv / "secret.pdf").write_bytes(b"%PDF")
    names = {p.name for p in iter_inbox_pdfs(config)}
    assert "secret.pdf" not in names and "paper.pdf" in names


def test_quit_before_start_is_a_noop(config):
    watcher = Watcher(config, Mock())
    watcher.stop()
    watcher.start()
    assert watcher.observer.ident is None
    assert watcher._worker.ident is None
    watcher.pipeline.process_pending.assert_not_called()


def test_quit_during_macos_folder_prompt_never_starts_scanning(config, monkeypatch):
    entered, resume = threading.Event(), threading.Event()
    inbox = config.inbox_dirs[0]
    original = os.listdir

    def blocked(path):
        if path == inbox:
            entered.set()
            assert resume.wait(5)
        return original(path)

    watcher = Watcher(config, Mock())
    monkeypatch.setattr(os, "listdir", blocked)
    with ThreadPoolExecutor() as pool:
        start = pool.submit(watcher.start)
        try:
            assert entered.wait(5)
            pool.submit(watcher.stop).result(2)
            watcher.stop()
        finally:
            resume.set()
        start.result(5)
    assert watcher.observer.ident is None
    assert watcher._worker.ident is None
    watcher.pipeline.process_pending.assert_not_called()


def test_quit_during_observer_start_hands_cleanup_to_starter(config):
    entered, resume = threading.Event(), threading.Event()
    watcher = Watcher(config, Mock())

    def blocked():
        entered.set()
        assert resume.wait(5)

    watcher.observer = Mock()
    watcher.observer.start.side_effect = blocked
    with ThreadPoolExecutor() as pool:
        start = pool.submit(watcher.start)
        try:
            assert entered.wait(5)
            pool.submit(watcher.stop).result(2)
            watcher.observer.join.assert_not_called()
        finally:
            resume.set()
        start.result(5)
    watcher.stop()
    watcher.observer.stop.assert_called_once()
    watcher.observer.join.assert_called_once_with(timeout=5)
    assert watcher._worker.ident is None


def test_normal_watcher_scans_stops_and_does_not_run_pending_after_exit(config):
    processed = threading.Event()
    pipe = Mock(_lock=threading.Lock())
    pipe.handle_path.side_effect = lambda _: processed.set()
    inbox = config.imported_dir
    (inbox / "paper.PDF").write_bytes(b"fixture")
    watcher = Watcher(config, pipe)
    with pipe._lock:
        watcher.start()
        try:
            assert processed.wait(5)
        finally:
            watcher.stop()
            watcher.stop()
    watcher._worker.join(2)
    assert not watcher._worker.is_alive()
    assert not watcher.observer.is_alive()
    pipe.handle_path.assert_called_once_with(inbox / "paper.PDF")
    pipe.process_pending.assert_not_called()
