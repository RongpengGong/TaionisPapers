"""Local-only portable library operations; a single short-lived worker per service."""
from __future__ import annotations

import sqlite3
import threading

from fastapi import Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from .. import backup, library_health, library_switch, portable, taxonomy
from ..config import ConfigError
from ..portable_archive import ArchiveError

ACCESS = "操作未完成，请检查文件夹权限、可用空间和迁移包。"
WAIT = "已有资料任务正在运行，请稍后重试。"


def mount_portable(app, config, registry, render, json_body, tr, reveal, busy, writing):
    lock = threading.Lock()
    state = {"running": False}
    base = "/api/backup/portable"

    def state_copy():
        with lock:
            return dict(state)

    @app.get("/backup/portable", response_class=HTMLResponse)
    def portable_page(request: Request):
        return render(request, "portable.html", source=str(config.knowledge_dir), folder=str(backup.backup_dir(config)))

    @app.get(base + "/status")
    def progress():
        job = state_copy()
        if job.get("error"):
            job["error"] = tr(job["error"])
        return dict(ok=True, job=job)

    @app.post(base)
    async def command(request: Request):
        body = await json_body(request)
        action = body.get("action")
        folder, name = body.get("folder", ""), body.get("name", "")
        try:
            if action == "list":
                rows = await run_in_threadpool(portable.packages, config, folder)
                return dict(ok=True, packages=rows, libraries=library_switch.choices(config))
            if action == "show":
                reveal(portable.package(config, name, folder))
                return dict(ok=True)
            if action not in ("inspect", "create", "verify", "restore", "select"):
                raise ArchiveError(portable.INVALID)
            if state_copy()["running"]:
                raise ArchiveError(WAIT)
            if action in ("restore", "select") and body.get("confirmed") is not True:
                raise ArchiveError(portable.INVALID)
            if action == "select":
                return dict(ok=True, libraries=library_switch.select(config, body.get("library")))
            if action == "create" and writing():
                raise ArchiveError(WAIT)
            path = portable.package(config, name, folder) if action in ("verify", "restore") else None
            # Captured by the worker only. Never put passwords in state, logs, URLs, or settings.
            password = body.get("password", "")
            with lock:
                if state["running"]:
                    raise ArchiveError(WAIT)
                state.clear()
                state.update(action=action, running=True, stage="start", done=0, total=0)
            busy.add("library-transfer")
            task = registry.activity.start("library-" + action, "/backup/portable")

            def send(stage, done, total):
                task.progress(done, total, stage)
                with lock:
                    state.update(stage=stage, done=done, total=total)

            def worker():
                end = {"error": ACCESS}
                try:
                    if action == "inspect":
                        result = library_health.inspect(config, registry, lambda n, k: send("inspect", n, k))
                    elif action == "create":
                        result = portable.create(config, registry, password, send)
                    elif action == "restore":
                        result = portable.restore(config, path, password, send)
                    else:
                        result = portable.verify(path, password, send)
                    end = {"result": result}
                except ArchiveError as exc:
                    end = {"error": str(exc)}
                except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, ConfigError, taxonomy.TaxonomyError):
                    pass
                finally:
                    with lock:
                        state.update(end, running=False)
                    task.finish("error" if "error" in end else "done")
                    busy.discard("library-transfer")

            try:
                if not registry.start_worker(worker, "library-transfer"):
                    raise ArchiveError(WAIT)
            except (RuntimeError, ArchiveError):
                with lock:
                    state.update(error=WAIT, running=False)
                task.finish("error")
                busy.discard("library-transfer")
                raise ArchiveError(WAIT) from None
            return dict(ok=True)
        except ArchiveError as exc:
            return dict(ok=False, message=tr(str(exc)))
        except (OSError, ValueError, TypeError, KeyError):
            return dict(ok=False, message=tr(ACCESS))
