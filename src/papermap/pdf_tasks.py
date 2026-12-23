"""One lazy background PDF process, separate from the interactive reader's pool.

Only pure, replayable work crosses the boundary. All SQLite writes, job state,
provider calls and publication of translations stay in the application.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import weakref
from typing import Callable, TypeVar

log = logging.getLogger(__name__)
_T = TypeVar("_T")
_enabled = False
_lock = threading.Lock()
_pool = None
_idle = None
_last = 0.0
_IDLE_SECONDS = 90
_keys = weakref.WeakValueDictionary()
_keys_lock = threading.Lock()


def enabled() -> bool:
    return _enabled


def key_lock(key):
    """Coalesce work on the same cache entry without retaining file names."""
    with _keys_lock:
        lock = _keys.get(key)
        if lock is None:
            lock = threading.Lock()
            _keys[key] = lock
        return lock


def enable() -> None:
    """Enable process isolation in the long-lived app/server. Short CLI tools stay inline."""
    global _enabled
    _enabled = os.environ.get("PAPERMAP_INLINE_PDF") != "1"


def watch_parent(parent: int) -> None:
    """Do not leave a worker running when a packaged app exits abruptly."""
    def watch():
        while os.getppid() == parent:
            time.sleep(2)
        os._exit(0)

    threading.Thread(target=watch, name="pdf-parent-watch", daemon=True).start()


def new_worker():
    """A single lazy process with a parent-death watchdog and stable task affinity."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    return ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                               initializer=watch_parent, initargs=(os.getpid(),))


def _start():
    return new_worker()


def _discard(*, wait: bool = False) -> None:
    global _pool
    pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)


def _schedule(delay: float) -> None:
    global _idle
    _idle = threading.Timer(delay, _release_idle)
    _idle.daemon = True
    _idle.start()


def _release_idle() -> None:
    global _idle
    with _lock:
        if _idle is not threading.current_thread():
            return
        _idle = None
        remaining = _last + _IDLE_SECONDS - time.monotonic()
        if _pool is not None and remaining > 0:
            _schedule(remaining)
        else:
            _discard()


def shutdown(*, wait: bool = False) -> None:
    global _idle, _enabled
    with _lock:
        _enabled = False
        if _idle is not None:
            _idle.cancel()
            _idle = None
        _discard(wait=wait)


def run(fn: Callable[..., _T], *args, **kwargs) -> _T:
    """Bound memory by admitting one job at a time; never queue whole books in the pool."""
    global _pool, _last
    if not _enabled:
        return fn(*args, **kwargs)
    from concurrent.futures.process import BrokenProcessPool

    with _lock:
        if not _enabled:
            return fn(*args, **kwargs)
        try:
            if _pool is None:
                _pool = _start()
            task = _pool.submit(fn, *args, **kwargs)
        except BrokenProcessPool as exc:
            _discard()
            raise RuntimeError("PDF worker exited unexpectedly") from exc
        except (RuntimeError, OSError, ImportError) as exc:
            _discard()
            log.warning("PDF process unavailable, processing inline: %s", exc)
            return fn(*args, **kwargs)
        try:
            return task.result()
        except BrokenProcessPool as exc:
            # Do not retry a native crash on the UI process. The next job gets a fresh worker.
            _discard()
            raise RuntimeError("PDF worker exited unexpectedly") from exc
        finally:
            _last = time.monotonic()
            if _pool is not None and _idle is None:
                _schedule(_IDLE_SECONDS)
