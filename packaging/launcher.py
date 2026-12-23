"""Entry point for the PyInstaller build: double-click starts PaperMap."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()  # page-render worker processes (papermap.reader)
    if sys.argv[1:2] == ["--desktop-service"]:
        from papermap import desktop_service

        del sys.argv[1]
        desktop_service.connect()
    if sys.argv[1:2] == ["--plugin-worker"]:
        from papermap.plugin_worker import main as worker_main

        sys.exit(worker_main(sys.argv[2:]))
    from papermap.cli import main

    sys.exit(main())
