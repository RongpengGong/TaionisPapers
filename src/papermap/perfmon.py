"""Responsiveness monitor (2026-12-14): finds what makes the window stutter.

In the desktop app pywebview handles every key press in Python, so any Python work that holds the GIL for
long (in any thread) delays typing and scrolling; an ``async`` route that does blocking work delays every
other request, including the page's own polling. Two cheap probes measure both:

- a thread that sleeps ``TICK`` seconds and records how late it woke up (GIL or CPU starvation). On a stall
  it samples the stacks of the other threads, which shows who was holding the interpreter;
- an asyncio task that does the same on the server's event loop and records the requests in flight.

Stalls go to a small in-memory ring (the status page shows a summary) and to ``logs/perf.jsonl``.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import traceback
from collections import Counter, deque
from pathlib import Path

TICK = 0.025          # seconds between probes
STALL = 0.10          # a wake-up later than this is a stall worth recording
KEEP = 300            # stalls kept in memory
_OWN_FILES = ("perfmon.py", "threading.py", "selectors.py", "queue.py", "socket.py", "ssl.py")

_stalls: deque[dict] = deque(maxlen=KEEP)
_inflight: dict[int, tuple[str, float]] = {}  # id -> (request path, start)
_done: deque[tuple[str, float, float]] = deque(maxlen=50)  # (path, start, end): a blocking handler ends inside the stall
_lock = threading.Lock()
_started = False
_log: Path | None = None
_log_lock = threading.Lock()
_LOG_LIMIT = 2_000_000
_since = time.time()
_foreground = True  # web-only and desktop hosts without window notifications
_sampling = threading.Event()
_sampling.set()
_resumed = 0.0
_parked: set[asyncio.Future] = set()


def _resume(waiter: asyncio.Future, began: float) -> None:
    if not waiter.done():
        waiter.set_result(began)


def _update_sampling() -> None:
    """Under _lock. Do not schedule 25 ms timers for an idle background app."""
    global _resumed
    if not (_foreground or _inflight):
        _sampling.clear()
    elif not _sampling.is_set():
        began = time.perf_counter()
        _resumed = began
        _sampling.set()
        for waiter in _parked:
            try:
                waiter.get_loop().call_soon_threadsafe(_resume, waiter, began)
            except RuntimeError:  # loop closed during shutdown
                pass
        _parked.clear()


def set_foreground(active: bool) -> None:
    global _foreground
    with _lock:
        _foreground = active
        _update_sampling()


def _where(frame) -> str:
    """The innermost frame of our own code (or the innermost at all) as 'file:line func'."""
    stack = traceback.extract_stack(frame, limit=40)
    pick = None
    for fs in reversed(stack):
        name = Path(fs.filename).name
        if name in _OWN_FILES:
            continue
        if pick is None:
            pick = fs
        if "papermap" in fs.filename:
            pick = fs
            break
    if pick is None:
        return "?"
    parts = Path(pick.filename).parts
    short = "/".join(parts[parts.index("papermap"):]) if "papermap" in parts else Path(pick.filename).name
    return f"{short}:{pick.lineno} {pick.name}"


def _busy_threads(skip: int) -> list[str]:
    out = []
    names = {t.ident: t.name for t in threading.enumerate()}
    for ident, frame in sys._current_frames().items():  # noqa: SLF001 - sampling, read-only
        if ident == skip:
            continue
        code = frame.f_code
        # threads blocked waiting (sleep, lock, select, queue) are not the cause
        if code.co_name in ("wait", "sleep", "select", "_wait_for_tstate_lock", "get", "accept", "recv",
                            "recv_into", "read", "poll", "run_forever", "_run_once", "control", "readline"):
            continue
        out.append(f"{names.get(ident, ident)}: {_where(frame)}")
    return out[:6]


def _record(kind: str, late: float, detail: list[str]) -> None:
    item = {"t": time.time(), "kind": kind, "ms": round(late * 1000), "where": detail}
    with _lock:
        _stalls.append(item)
    if _log is not None:
        try:
            # A desktop session may last weeks. Enforce the limit during
            # that session as well as at startup, without locking requests.
            line = json.dumps(item, ensure_ascii=False) + "\n"
            with _log_lock:
                if _log.exists() and _log.stat().st_size + len(line.encode("utf-8")) > _LOG_LIMIT:
                    _log.replace(_log.with_suffix(".old.jsonl"))
                with _log.open("a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError:
            pass


def _gil_probe() -> None:
    me = threading.get_ident()
    while True:
        if not _sampling.is_set():
            _sampling.wait()
        began = time.perf_counter()
        time.sleep(TICK)
        now = time.perf_counter()
        # A request or a window may have woken the probe during a coalesced
        # sleep. Exclude time spent parked before this foreground interval.
        late = now - max(began, _resumed) - TICK
        if late > STALL and _sampling.is_set():
            _record("gil", late, _busy_threads(me))


def start(logs_dir: Path | None = None) -> None:
    """Start the thread probe once per process."""
    global _started, _log
    if _started:
        return
    _started = True
    if logs_dir is not None:
        _log = Path(logs_dir) / "perf.jsonl"
        try:
            if _log.exists() and _log.stat().st_size > _LOG_LIMIT:
                _log.replace(_log.with_suffix(".old.jsonl"))
        except OSError:
            pass
    threading.Thread(target=_gil_probe, name="perfmon", daemon=True).start()


async def loop_probe() -> None:
    """Run on the server's event loop: how late are its callbacks, and which requests were in flight."""
    loop = asyncio.get_running_loop()
    while True:
        with _lock:
            waiter = None if _sampling.is_set() else loop.create_future()
            if waiter is not None:
                _parked.add(waiter)
        if waiter is None:
            began = time.perf_counter()
            await asyncio.sleep(TICK)
        else:
            try:
                # Count from the wake signal, even if the first request
                # blocks this loop and finishes before the probe runs.
                began = await waiter
            finally:
                with _lock:
                    _parked.discard(waiter)
        now = time.perf_counter()
        began = max(began, _resumed)
        late = now - began - TICK
        if late > STALL:
            with _lock:
                busy = [f"{path} ({(now - start) * 1000:.0f} ms)" for path, start in _inflight.values()]
                busy += [f"{path} ({(end - start) * 1000:.0f} ms)" for path, start, end in _done if end >= began]
            if busy or _sampling.is_set():
                _record("loop", late, busy[:6])


def request_started(key: int, path: str) -> None:
    with _lock:
        _inflight[key] = (path, time.perf_counter())
        _update_sampling()


def request_finished(key: int) -> None:
    with _lock:
        item = _inflight.pop(key, None)
        if item is not None:
            _done.append((item[0], item[1], time.perf_counter()))
            _update_sampling()


def summary(window: float = 3600.0) -> dict:
    """Stalls in the last ``window`` seconds: count, worst, and the most frequent places."""
    cut = time.time() - window
    with _lock:
        recent = [s for s in _stalls if s["t"] >= cut]
    places = Counter()
    for s in recent:
        for w in s["where"][:2]:
            places[w.split(": ", 1)[-1] if s["kind"] == "gil" else w.rsplit(" (", 1)[0]] += 1
    return {"count": len(recent), "worst": max((s["ms"] for s in recent), default=0),
            "gil": sum(1 for s in recent if s["kind"] == "gil"),
            "loop": sum(1 for s in recent if s["kind"] == "loop"),
            "top": places.most_common(5), "since": _since, "running": _started}


def recent(n: int = 50) -> list[dict]:
    with _lock:
        return list(_stalls)[-n:]


def reset() -> None:
    with _lock:
        _stalls.clear()
        _done.clear()
