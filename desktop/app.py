"""ecolm desktop shell: the same FastAPI broker plus the built UI in a native window.

This is an additional entry point. Development still uses ``start.cmd`` /
``backend.api.server`` + Vite; nothing here changes how those behave.

    python -m desktop.app            real Ollama models
    python -m desktop.app --mock     synthetic mock models
    python -m desktop.app --import-from C:\\path\\to\\repo\\var
"""

from __future__ import annotations

import argparse
import ctypes
import os
import secrets
import socket
import sqlite3
import sys
from pathlib import Path

APP_NAME = "ecolm"
_MUTEX_NAME = "Local\\ecolm-desktop-single-instance"


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_NAME


def bundle_root() -> Path:
    """Folder holding bundled files: PyInstaller's unpack dir, or the repo."""
    frozen = getattr(sys, "_MEIPASS", None)
    return Path(frozen) if frozen else Path(__file__).resolve().parents[1]


def ui_dist() -> Path:
    root = bundle_root()
    for candidate in (root / "frontend_dist", root / "frontend" / "dist"):
        if (candidate / "index.html").is_file():
            return candidate
    raise SystemExit("The UI has not been built. Run: cd frontend && npm run build")


def acquire_single_instance() -> object | None:
    """Windows named mutex; returns None when another copy already runs."""
    if os.name != "nt":
        return object()
    kernel32 = ctypes.windll.kernel32
    handle: object = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle or kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def show_message(text: str) -> None:
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)
    else:
        print(text)


def import_existing_data(source: Path, target: Path) -> bool:
    """Copy (never move) a dev ``var/`` database into an empty desktop data dir.

    Uses SQLite's backup API so a WAL-mode database is copied consistently.
    The source is opened read-only and left untouched.
    """
    source_db = source / "broker.sqlite3"
    target_db = target / "broker.sqlite3"
    if target_db.exists() or not source_db.is_file():
        return False
    target.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"{source_db.as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target_db)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    routers = source / "routers"
    if routers.is_dir() and not (target / "routers").exists():
        import shutil

        shutil.copytree(routers, target / "routers", symlinks=False)
    return True


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=APP_NAME)
    parser.add_argument("--mock", action="store_true", help="use synthetic mock models")
    parser.add_argument("--data-dir", type=Path, help="override the data folder")
    parser.add_argument("--import-from", type=Path, help="copy an existing var/ folder once")
    parser.add_argument("--no-window", action="store_true", help="serve only (for testing)")
    parser.add_argument("--port", type=int, default=0, help="fixed port (default: any free)")
    args = parser.parse_args(argv)

    instance = acquire_single_instance()
    if instance is None:
        show_message("ecolm is already running.")
        return 1

    data_dir = (args.data_dir or default_data_dir()).resolve()
    os.environ["ECOLM_DATA_DIR"] = str(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        # Windowed build: no console. Startup messages and server warnings go
        # to a small log instead of nowhere (access logs stay off, so no
        # request content is written).
        log = open(data_dir / "desktop.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = log
    if args.mock:
        os.environ["MOCK_MODE"] = "1"
    else:
        os.environ.setdefault("MOCK_MODE", "0")

    source = args.import_from
    if source is None and not getattr(sys, "frozen", False):
        source = bundle_root() / "var"  # running from the repo: offer its data
    if source is not None and import_existing_data(source.resolve(), data_dir):
        print(f"Copied existing data from {source} (original left unchanged).")

    # This process holds the single-instance mutex, so a leftover lock can
    # only come from a crashed earlier run.
    stale = data_dir / "runtime.lock"
    if stale.exists():
        stale.unlink()

    # Imported after ECOLM_DATA_DIR / MOCK_MODE are set.
    from desktop.shell import build_desktop_app, run_server

    port = args.port or free_port()
    token = secrets.token_urlsafe(32)
    app = build_desktop_app(port=port, token=token, dist=ui_dist())
    url = f"http://127.0.0.1:{port}/"

    server, thread = run_server(app, port)
    if not server.started:
        show_message("ecolm could not start its local server. See the console for details.")
        return 1
    print(f"ecolm running at {url} (data: {data_dir})")
    try:
        if args.no_window:
            thread.join()
        else:
            import webview  # pywebview

            webview.create_window("ecolm", url, width=1280, height=860, min_size=(820, 600))
            webview.start(private_mode=False, storage_path=str(data_dir / "webview"))
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        thread.join(timeout=15)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
