"""R2S2R Studio desktop entry point.

Used both as the PyInstaller entry script (Windows / Linux native builds) and
for running the desktop app straight from a source checkout:

    python packaging/desktop_entry.py

Environment variables:
    R2S2R_HOST            bind address (default 127.0.0.1)
    R2S2R_PORT            bind port (default 8765)
    R2S2R_RUNTIME_DIR     runtime data directory (default ~/.r2s2r-studio)
    R2S2R_NO_BROWSER=1    do not auto-open the browser
    R2S2R_FRONTEND_DIST   override bundled frontend/dist location
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path


def _configure_environment() -> None:
    frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        frontend_dist = bundle_root / "frontend" / "dist"
    else:
        repo_root = Path(__file__).resolve().parent.parent
        frontend_dist = repo_root / "frontend" / "dist"
        backend_dir = repo_root / "backend"
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))

    if frontend_dist.is_dir():
        os.environ.setdefault("R2S2R_FRONTEND_DIST", str(frontend_dist))
    os.environ.setdefault("R2S2R_RUNTIME_DIR", str(Path.home() / ".r2s2r-studio"))
    os.environ.setdefault("R2S2R_CORS_ORIGINS", "*")


def _wait_and_open_browser(host: str, port: int, url: str, timeout_s: float = 30.0) -> None:
    deadline = time.time() + timeout_s
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    while time.time() < deadline:
        try:
            with socket.create_connection((connect_host, port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.25)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> int:
    _configure_environment()
    host = os.environ.get("R2S2R_HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.environ.get("R2S2R_PORT", "8765"))
    except ValueError:
        port = 8765
    auto_open = os.environ.get("R2S2R_NO_BROWSER", "").strip().lower() not in ("1", "true", "yes", "on")
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{port}/"

    import uvicorn

    from app.main import app as fastapi_app

    if auto_open:
        threading.Thread(target=_wait_and_open_browser, args=(host, port, url), daemon=True).start()

    print(f"R2S2R Studio 正在启动: {url}", flush=True)
    print(f"运行时数据目录: {os.environ.get('R2S2R_RUNTIME_DIR')}", flush=True)
    uvicorn.run(
        fastapi_app,
        host=host,
        port=port,
        log_level=os.environ.get("R2S2R_LOG_LEVEL", "info"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
