"""Private companion to the Tauri host. No native RPC is exposed over HTTP.

The host creates a one-use control connection. Ready is sent only after this
process owns the web listener. Losing the host is equivalent to an orderly quit.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
import time

from . import __version__, desktop

log = logging.getLogger(__name__)
_channel: Channel | None = None


class Channel:
    def __init__(self, stream: socket.socket):
        self.socket = stream
        self.lock = threading.Lock()
        self.stopping = threading.Event()

    def send(self, kind, **fields):
        line = json.dumps({"type": kind, **fields}, ensure_ascii=False).encode() + b"\n"
        with self.lock:
            self.socket.sendall(line)

    def close(self):
        self.stopping.set()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()

    def receive(self, on_files, on_focus):
        try:
            with self.socket.makefile("rb") as reader:
                while not self.stopping.is_set():
                    line = reader.readline(4 * 1024 * 1024 + 1)
                    if not line or len(line) > 4 * 1024 * 1024:
                        break
                    event = json.loads(line)
                    kind = event["type"]
                    if kind == "quit":
                        break
                    if kind == "focus":
                        on_focus(event.get("active") is True)
                    if kind == "import":
                        paths = event.get("paths")
                        if isinstance(paths, list) and all(isinstance(p, str) for p in paths):
                            on_files(paths)
        except (OSError, KeyError, ValueError, TypeError):
            if not self.stopping.is_set():
                log.warning("Desktop connection closed unexpectedly")
        finally:
            self.stopping.set()


def connect():
    """Called only by the bundled worker entry point, before starting subprocesses."""
    global _channel
    port = int(os.environ.pop("PAPERMAP_HOST_PORT"))
    secret = os.environ.pop("PAPERMAP_HOST_KEY")
    stream = socket.create_connection(("127.0.0.1", port), timeout=5)
    stream.settimeout(None)
    _channel = Channel(stream)
    _channel.send("hello", key=secret, version=__version__)


def connected():
    return _channel is not None


def _listen(host, port):
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Desktop requires loopback")
    address = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((address, port))
        sock.listen(socket.SOMAXCONN)
        return sock
    except BaseException:
        sock.close()
        raise


def _raise_existing(origin, background):
    import httpx

    try:
        with httpx.Client(base_url=origin, trust_env=False, timeout=3) as client:
            state = client.get("/api/state").raise_for_status().json()
            if not isinstance(state, dict) or not {"papers", "list_version", "jobs_version"} <= set(state):
                return False
            return background or client.post("/api/app/show").raise_for_status().json().get("ok") is True
    except (httpx.HTTPError, AttributeError, ValueError):
        return False


def run(args, cfg, start_page: str):
    from .cli import _load

    control = _channel
    if control is None:
        raise RuntimeError("Missing desktop owner")
    host, port = cfg.web["host"], int(cfg.web["port"])
    origin = f"http://{'[::1]' if host == '::1' else '127.0.0.1'}:{port}"
    try:
        listener = _listen(host, port)
    except OSError:
        # Never navigate a privileged webview to another process's server.
        if _raise_existing(origin, args.background):
            control.send("existing")
            return 0
        control.send("error", message=f"Cannot open the local library on port {port}.")
        return 1
    with listener:
        cfg, reg, pipe = _load(args)
        return serve(control, cfg, reg, pipe, listener, origin, start_page, args.background)


def serve(control, cfg, reg, pipe, listener, origin, start_page, background):
    import uvicorn

    from . import pdf_tasks, perfmon, reader, themes
    from .watcher import Watcher
    from .web.app import create_app

    perfmon.set_foreground(False)
    app = create_app(cfg, reg, pipe)
    app.state.show_window = lambda: control.send("show")
    app.state.desktop_quit = lambda: control.send("quit")
    if start_page == "/":
        from . import reading_workspace

        start_page, app.state.reading_resume = reading_workspace.restore(cfg, reg)
    app.state.native_glass = sys.platform == "darwin"
    if app.state.native_glass:
        from AppKit import NSWorkspace

        app.state.reduce_glass = NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceTransparency
    watcher = Watcher(cfg, pipe)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=5))
    web = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, name="web", daemon=True)
    importer = threading.Lock()

    def start_import(paths):
        def work():
            try:
                with importer:
                    count = desktop.import_files(paths, cfg.imported_dir, pipe.handle_path)
                control.send("toast", text=desktop._t(cfg, "已导入 {n} 篇，正在处理…").format(n=count))
            except Exception:
                log.exception("Could not import dropped documents")
                if not control.stopping.is_set():
                    control.send("toast", text=desktop._t(cfg, "导入失败"))
        if not control.stopping.is_set():
            reg.start_worker(work, "desktop-import")

    def shutdown():
        control.close()
        server.should_exit = True
        watcher.stop()
        web.join(timeout=6)
        # desktop.exit_now deliberately skips Python finalization. Join both
        # queues first so the child processes can relinquish their semaphores.
        reader._reset_pool(wait=True)
        pdf_tasks.shutdown(wait=True)
        if not web.is_alive():
            reg.close()

    status = 0
    web.start()
    threading.Thread(target=control.receive, args=(start_import, perfmon.set_foreground),
                     name="desktop-events", daemon=True).start()
    try:
        deadline = time.monotonic() + 40
        while not server.started and not control.stopping.is_set():
            if not web.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Library server did not start")
            control.stopping.wait(.015)
        if not control.stopping.is_set():
            threading.Thread(target=watcher.start, name="watcher-start", daemon=True).start()
            labels = {key: desktop._t(cfg, key) for key in
                      ("文件", "导入 PDF…", "打开知识库文件夹", "打开数据文件夹", "编辑", "窗口", "论文", "工作台",
                       "会议室", "科研记忆", "独立阅读", "快捷操作", "设置", "切换侧栏", "关闭标签页", "退出 Taionis Papers", "显示 Taionis Papers", "视图",
                       "打开终端", "取消", "运行检查", "项目终端",
                       "终端以你的本机账户权限运行，可访问项目外文件。只运行可信命令，手动改动不在 Agent 撤销范围内。")}
            control.send("ready", origin=origin, page=start_page, background=background,
                         data=str(cfg.data_dir), knowledge=str(cfg.knowledge_dir), labels=labels,
                         mode=themes.normalize(cfg.raw.get("appearance"))["mode"])
            while not control.stopping.wait(1):
                if not web.is_alive():
                    raise RuntimeError("Library server stopped unexpectedly")
    except Exception:
        log.exception("Desktop service stopped")
        status = 1
    desktop.exit_now(shutdown, status)
    return status
