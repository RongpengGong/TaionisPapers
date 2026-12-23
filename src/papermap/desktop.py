"""Native desktop window (pywebview) around the local web UI (CLAUDE.md §14.1).

- macOS: regular Dock app. Closing the window hides it (watching continues);
  clicking the Dock icon brings it back; dropping PDFs on the Dock icon
  imports them; Cmd+Q quits.
- Windows: closing hides the window to the notification-area icon.
- A second launch asks the running instance to show its window.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

_state = {"quitting": False, "window": None, "on_files": None, "shutdown": None, "base": "", "workbench": None,
          "meetings": None}


def exit_now(cleanup: Callable[[], None] | None = None, code: int = 0) -> None:
    """Stop the app ourselves instead of letting AppKit call C exit() or Python finalize.

    Either way MuPDF drops its per-thread contexts after Python has stopped serving callbacks:
    pending PDF warnings then call PyMuPDF's Python warning handler without the interpreter
    (crash reports with fz_drop_context -> SwigDirector_DiagnosticCallback, one per quit).
    Everything the library needs is already on disk (SQLite commits, atomic file writes),
    so after an orderly stop the process ends at once.
    """
    try:
        if cleanup is not None:
            cleanup()
    except Exception:  # noqa: BLE001 - never block quitting
        log.exception("cleanup before exit failed")
    finally:
        logging.shutdown()
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:  # noqa: BLE001
                pass
        os._exit(code)


def available() -> bool:
    try:
        import webview  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


class JsApi:
    """Functions callable from the page as window.pywebview.api.*"""

    def save_text(self, filename: str, text: str) -> str | None:
        """Native save dialog (pywebview blocks browser downloads)."""
        import webview

        w = _state["window"]
        if w is None:
            return None
        res = w.create_file_dialog(webview.FileDialog.SAVE, save_filename=filename)
        path = res if isinstance(res, str) else (res[0] if res else None)
        if not path:
            return None
        Path(path).write_text(text, "utf-8")
        return path

    def save_data(self, filename: str, data_b64: str) -> str | None:
        """Native save dialog for binary files (a PNG drawn in the page)."""
        import base64

        import webview

        w = _state["window"]
        if w is None:
            return None
        res = w.create_file_dialog(webview.FileDialog.SAVE, save_filename=filename)
        path = res if isinstance(res, str) else (res[0] if res else None)
        if not path:
            return None
        Path(path).write_bytes(base64.b64decode(data_b64.split(",", 1)[-1]))
        return path

    def set_theme(self, palette: str, mode: str) -> bool:
        """Retint the native title bar / force the window appearance to match the page."""
        if sys.platform != "darwin" or _state["window"] is None:
            return False
        from .themes import normalize

        t = normalize({"palette": palette, "mode": mode})
        try:
            from PyObjCTools import AppHelper

            from .mac_titlebar import apply_theme

            AppHelper.callAfter(apply_theme, _state["window"], t["palette"], t["mode"])
        except Exception:  # noqa: BLE001 - cosmetic only
            log.exception("could not apply theme to the window")
            return False
        return True

    def pick_folder(self) -> str | None:
        import webview

        w = webview.active_window() or _state["window"]
        if w is None:
            return None
        res = w.create_file_dialog(webview.FileDialog.FOLDER)
        return res[0] if res else None


    def open_workbench(self, path: str = "/workbench") -> bool:
        """The workbench gets its own window (CLAUDE.md §20); a second call brings it back."""
        return _own_window("workbench", "Taionis Papers · 工作台", path, (1440, 900), (960, 600), keep=True)

    def open_meetings(self, path: str = "/meetings") -> bool:
        """Meetings are a chat window of their own; calling it again keeps the open chat."""
        return _own_window("meetings", "Taionis Papers · 会议室", path, (1240, 820), (720, 540), keep=True)

    def open_main(self, path: str) -> bool:
        """A link to the library, followed in the chat window, opens in the main window."""
        w = _state["window"]
        if w is None or not path.startswith("/") or path.startswith("//"):
            return False
        w.load_url(_state["base"] + path)
        show_window()
        return True


def _own_window(key: str, title: str, path: str, size: tuple, min_size: tuple, keep: bool = False) -> bool:
    import webview

    home = "/" + key
    if path.split("?")[0] != home and not path.startswith(home + "/"):
        path = home
    plain = path.split("?")[0] == home and path.split("?")[-1] in (home, "win=1")
    w = _state[key]
    if w is not None:
        if not (keep and plain):
            w.load_url(_state["base"] + path)
        w.show()
        w.restore()
        return True
    w = webview.create_window(title, _state["base"] + path, width=size[0], height=size[1], min_size=min_size,
                              js_api=JsApi(), text_select=True, background_color="#FFFFFF")

    def closed():
        _state[key] = None

    w.events.closed += closed
    _state[key] = w
    return True


def show_window() -> None:
    w = _state["window"]
    if w is not None:
        w.show()
        w.restore()


def import_files(paths: list[str], imported_dir: Path, handle: Callable[[Path], object]) -> int:
    """Copy PDFs (from a Dock drop / menu) into the app's import folder and process them.
    The user's original files are never moved."""
    from .library import clone_copy
    from .pdf_import import publish_pdf, staged_file

    saved = []
    for p in paths:
        src = Path(p)
        if src.is_file() and src.suffix.lower() == ".pdf":
            with staged_file(imported_dir) as tmp:
                clone_copy(src, tmp)
                saved.append(publish_pdf(tmp, src.name))
    if saved:
        threading.Thread(target=lambda: [handle(x) for x in saved], daemon=True).start()
    return len(saved)


def _monitor_mac_windows():
    """Track an active, unoccluded key window across the library and other views."""
    import AppKit as A

    from . import perfmon

    center = A.NSNotificationCenter.defaultCenter()

    def changed(notification):
        name = notification.name()
        if name in (A.NSWindowDidResignKeyNotification, A.NSApplicationDidResignActiveNotification):
            perfmon.set_foreground(False)
            return
        # A window can stay key on another Space or behind another window.
        # App Nap coalesces timers there. Read AppKit state only on its thread.
        app = A.NSApp()
        key = app.keyWindow() if app is not None and app.isActive() else None
        perfmon.set_foreground(bool(key is not None and key.occlusionState() & A.NSWindowOcclusionStateVisible))

    observers = [center.addObserverForName_object_queue_usingBlock_(name, None, None, changed)
                 for name in (A.NSWindowDidBecomeKeyNotification, A.NSWindowDidResignKeyNotification,
                              A.NSWindowDidChangeOcclusionStateNotification,
                              A.NSApplicationDidBecomeActiveNotification, A.NSApplicationDidResignActiveNotification)]
    perfmon.set_foreground(False)  # includes login launches with a hidden window

    def stop():
        for observer in observers:
            center.removeObserver_(observer)
        perfmon.set_foreground(True)

    return stop


def _install_mac_delegate() -> None:
    """Extend pywebview's NSApplication delegate: Dock reopen, Dock file drop, Cmd+Q."""
    from webview.platforms import cocoa

    base = cocoa.BrowserView.AppDelegate
    if getattr(base, "_papermap", False):
        return
    import objc

    class PaperMapAppDelegate(base):
        _papermap = True

        def applicationShouldTerminate_(self, app):
            _state["quitting"] = True  # let the window's close handler allow closing
            answer = objc.super(PaperMapAppDelegate, self).applicationShouldTerminate_(app)
            if answer:  # Cmd+Q / Quit from the Dock: end here, not through AppKit's exit()
                exit_now(_state["shutdown"])
            return answer

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
            show_window()
            return True

        def application_openFiles_(self, app, filenames):
            cb = _state["on_files"]
            if cb is not None:
                cb([str(f) for f in filenames])
            show_window()
            app.replyToOpenOrPrint_(0)  # NSApplicationDelegateReplySuccess

    cocoa.BrowserView.AppDelegate = PaperMapAppDelegate


def _wait_for(url: str, timeout: float = 20) -> None:
    import httpx

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.15)


def _t(cfg, text: str) -> str:
    """Native menu labels follow the interface language (applied at the next start)."""
    from . import i18n

    return i18n.translate(i18n.config_language(cfg), text)


def run(cfg, reg, pipe, background: bool, start_page: str = "/") -> int:
    """Start watcher + local server, then show the native window (blocks)."""
    import uvicorn
    import webview
    from webview.menu import Menu, MenuAction, MenuSeparator

    from .tray import open_folder
    from .watcher import Watcher
    from .web.app import create_app

    base = f"http://{cfg.web['host']}:{int(cfg.web['port'])}"
    watcher = Watcher(cfg, pipe)
    # The folder scan can block on macOS privacy prompts (e.g. an inbox inside
    # Documents): never let that hold up the window and the web server.
    threading.Thread(target=watcher.start, name="watcher-start", daemon=True).start()
    app = create_app(cfg, reg, pipe)
    app.state.show_window = show_window
    app.state.native_glass = sys.platform == "darwin"
    if app.state.native_glass:
        from AppKit import NSWorkspace

        app.state.reduce_glass = NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceTransparency

    server = uvicorn.Server(uvicorn.Config(app, host=cfg.web["host"], port=int(cfg.web["port"]), log_level="warning"))
    threading.Thread(target=server.run, name="web", daemon=True).start()
    _wait_for(base + "/static/style.css")

    _state["on_files"] = lambda paths: import_files(paths, cfg.imported_dir, pipe.handle_path)
    _state["base"] = base
    stop_monitor = None
    if sys.platform == "darwin":
        _install_mac_delegate()
        stop_monitor = _monitor_mac_windows()

    window = webview.create_window(
        "Taionis Papers", base + start_page, width=1320, height=860, min_size=(900, 600),
        js_api=JsApi(), hidden=background, text_select=True, background_color="#FFFFFF",
        transparent=app.state.native_glass, vibrancy=app.state.native_glass,
    )
    _state["window"] = window
    if sys.platform == "darwin":
        from . import mac_titlebar
        from .mac_titlebar import apply_titlebar, install_sidebar_button
        from .themes import normalize

        mac_titlebar.THEME.update(normalize(cfg.raw.get("appearance")))

        window.events.before_show += apply_titlebar
        window.events.before_show += install_sidebar_button

    def on_closing():
        if _state["quitting"]:
            return True
        window.hide()  # keep running in the background
        return False

    window.events.closing += on_closing

    def import_dialog():
        res = window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                        file_types=("PDF (*.pdf)",))
        if res:
            n = import_files(list(res), cfg.imported_dir, pipe.handle_path)
            window.evaluate_js("window.pmToast && pmToast(%s)" % json.dumps(_t(cfg, "已导入 {n} 篇，正在处理…").format(n=n)))

    def quit_app():
        _state["quitting"] = True
        window.destroy()

    menu = [
        Menu(_t(cfg, "文件"), [
            MenuAction(_t(cfg, "导入 PDF…"), import_dialog),
            MenuSeparator(),
            MenuAction(_t(cfg, "打开知识库文件夹"), lambda: open_folder(cfg.knowledge_dir)),
            MenuAction(_t(cfg, "打开数据文件夹"), lambda: open_folder(cfg.data_dir)),
        ]),
    ]

    tray_icon = None
    if os.name == "nt":  # Windows: hidden window lives in the notification area
        tray_icon = _windows_tray(base, cfg, quit_app)

    web_thread = next((t for t in threading.enumerate() if t.name == "web"), None)

    def shutdown():
        _state["quitting"] = True
        server.should_exit = True
        if stop_monitor is not None:
            stop_monitor()
        watcher.stop()
        if tray_icon is not None:
            tray_icon.stop()
        if web_thread is not None:
            web_thread.join(timeout=3)  # let requests in flight finish

    _state["shutdown"] = shutdown
    try:
        webview.start(menu=menu, private_mode=False, storage_path=str(cfg.data_dir / "webview"))
    except BaseException:  # noqa: BLE001 - logged, then the same orderly exit
        log.exception("window loop ended with an error")
        exit_now(shutdown, 1)
    exit_now(shutdown)
    return 0


def _windows_tray(base: str, cfg, quit_app):
    try:
        import pystray
        from importlib import resources

        from PIL import Image
    except Exception:  # noqa: BLE001
        return None
    with resources.as_file(resources.files("papermap.web").joinpath("static", "icon.png")) as p:
        image = Image.open(p).copy()
    from .tray import open_folder

    icon = pystray.Icon("Taionis Papers", image, "Taionis Papers", menu=pystray.Menu(
        pystray.MenuItem(_t(cfg, "打开 Taionis Papers"), lambda: show_window(), default=True),
        pystray.MenuItem(_t(cfg, "打开知识库文件夹"), lambda: open_folder(cfg.knowledge_dir)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(_t(cfg, "退出 Taionis Papers"), lambda: (icon.stop(), quit_app())),
    ))
    icon.run_detached()
    return icon
