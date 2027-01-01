"""Build + smoke-test + package the Windows x64 native executable (PyInstaller onedir).

Flow:
1. Create/reuse an isolated build venv in ``%TEMP%/r2s2r_win_build_venv`` and
   install PyInstaller + backend/requirements.txt (build tooling only; no models).
2. Run PyInstaller in onedir mode with the bundled frontend and backend data
   files, ``packaging/desktop_entry.py`` as entry point.
3. Launch the built ``r2s2r-studio.exe`` on a test port (18765), verify
   /api/health, /, static assets, data-backed APIs (evolution summary, latency
   curve, seed benchmarks) and CORS ``*``; then terminate it cleanly and make
   sure the port is released.
4. Zip the app directory + ``启动 R2S2R Studio.bat`` + Chinese README into
   ``dist-packages/r2s2r-studio-1.0.0-windows-x64-native-exe.zip``.

Usage (Windows, any Python 3.10+; defaults to the 3.14/3.13 interpreter found):
    python packaging/build_windows_native.py
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist-packages"
VERSION = "1.0.0"
APP_NAME = "r2s2r-studio"
TEST_PORT = 18765
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
ZIP_ROOT = "r2s2r-studio"


def run(cmd: list[str], cwd: Path | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def default_build_python() -> str:
    for cand in (
        os.environ.get("R2S2R_BUILD_PYTHON", ""),
        r"C:\Program Files\Python314\python.exe",
        r"C:\Program Files\Python313\python.exe",
        r"C:\Program Files\Python312\python.exe",
        sys.executable,
    ):
        if cand and Path(cand).is_file():
            return cand
    return sys.executable


LAUNCH_BAT = """@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

if not defined R2S2R_RUNTIME_DIR set "R2S2R_RUNTIME_DIR=%USERPROFILE%\\.r2s2r-studio"
if not defined R2S2R_PORT set "R2S2R_PORT=8765"
if not defined R2S2R_HOST set "R2S2R_HOST=127.0.0.1"

echo 正在启动 R2S2R Studio ...
echo 访问地址: http://127.0.0.1:%R2S2R_PORT%/
echo 数据目录: %R2S2R_RUNTIME_DIR%
"%~dp0r2s2r-studio.exe"
if errorlevel 1 (
  echo.
  echo [错误] R2S2R Studio 异常退出。
  pause
)
"""

NATIVE_README = f"""# R2S2R Studio {VERSION} — Windows x64 原生可执行版（免装 Python）

本压缩包是 **R2S2R Studio {VERSION}** 的 Windows x64 原生可执行版本（使用 PyInstaller 打包，已内置 Python 运行时、全部后端依赖与预编译前端）。

- **无需安装 Python、Node.js 或任何依赖**
- **无需联网**（首次启动只做本地初始化）
- 适用系统：Windows 10 / 11 x64
- 默认监听：`127.0.0.1:8765`；默认运行时数据目录：`%USERPROFILE%\\.r2s2r-studio`

## 启动方法

1. 将压缩包**完整解压**到任意目录（例如 `D:\\Apps\\r2s2r-studio`）。
   - 请勿只把 `r2s2r-studio.exe` 单独拷走：`_internal\\` 目录包含运行时与依赖文件，必须与 exe 保持在同一目录。
2. 双击 **`启动 R2S2R Studio.bat`**（或直接双击 `r2s2r-studio.exe`）。
3. 程序会自动启动本地服务并打开默认浏览器访问 `http://127.0.0.1:8765/`。
4. 关闭命令行窗口或按 `Ctrl+C` 即可停止服务。

> 如果 Windows Defender SmartScreen 提示“已保护你的电脑”，请点击“更多信息 → 仍要运行”（本程序未做商业代码签名）。

## 自定义端口 / 局域网访问 / 数据目录

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `R2S2R_PORT` | `8765` | 服务端口 |
| `R2S2R_HOST` | `127.0.0.1` | 监听地址；设为 `0.0.0.0` 后同一局域网的手机/平板可访问 `http://<电脑局域网IP>:8765/` |
| `R2S2R_RUNTIME_DIR` | `%USERPROFILE%\\.r2s2r-studio` | 运行时数据目录（SQLite 数据库与主机配置） |
| `R2S2R_NO_BROWSER` | 未设置 | 设为 `1` 时启动后不自动打开浏览器 |
| `R2S2R_CORS_ORIGINS` | `*` | 允许跨源访问 `/api` 的来源（默认全部允许，适配 iOS / Android 原生壳） |

示例（命令提示符中设置环境变量后再运行）：

```bat
set R2S2R_HOST=0.0.0.0
set R2S2R_PORT=8765
启动 R2S2R Studio.bat
```

设置 `R2S2R_HOST=0.0.0.0` 后，请同时在 Windows 防火墙中允许 `r2s2r-studio.exe` 或 TCP 8765 端口的入站连接；随后：
- iPhone / iPad：Safari 访问 `http://<电脑局域网IP>:8765/` → 分享 → 添加到主屏幕；也可安装 `r2s2r-studio-{VERSION}-ios-webclip.mobileconfig` 或使用 Capacitor Xcode 工程；
- Android / HarmonyOS：使用相应的移动端壳工程并指向 `http://<电脑局域网IP>:8765`。

## 目录结构

```
r2s2r-studio/
├── r2s2r-studio.exe          # 主程序（双击即可运行）
├── _internal/                # 内置 Python 运行时、依赖库、前端 dist 与后端数据（请勿删除）
├── 启动 R2S2R Studio.bat      # 一键启动脚本
└── README-安装说明.md         # 本文件
```

## 自检

启动后可在浏览器或命令行访问：

- `http://127.0.0.1:8765/api/health` → 返回 `{{"ok": true, "service": "r2s2r-studio", ...}}`
- `http://127.0.0.1:8765/` → R2S2R Studio 界面

## 其他平台 / 其他选择

- 需要自行管理 Python 环境或使用其他架构（Windows ARM64、macOS Intel/Apple Silicon、Linux x64/ARM64）：请使用对应的 `r2s2r-studio-{VERSION}-<平台>-offline` 离线安装包（内含该平台的离线 wheel，需要预装 Python 3.12）。
- 安全说明：SSH 登录密码只保存在后端进程内存中，不会写入磁盘；`hosts.json` 仅保存地址、端口、用户名、密钥路径与回退列表等非敏感配置。
"""


def ensure_build_venv(python_exe: str, venv_dir: Path) -> Path:
    vpy = venv_dir / "Scripts" / "python.exe"
    if not vpy.is_file():
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        venv_dir.parent.mkdir(parents=True, exist_ok=True)
        proc = run([python_exe, "-m", "venv", str(venv_dir)])
        if proc.returncode != 0:
            raise SystemExit("[error] failed to create build venv")
    proc = run(
        [str(vpy), "-m", "pip", "install", "--disable-pip-version-check", "-q", "pyinstaller", "-r", str(ROOT / "backend" / "requirements.txt"), "-r", str(ROOT / "backend" / "requirements-sim.txt"), "pyopengl", "glfw"]
    )
    if proc.returncode != 0:
        raise SystemExit("[error] failed to install build dependencies")
    return vpy


def build_exe(vpy: Path, build_root: Path) -> Path:
    for sub in ("dist", "work", "spec"):
        p = build_root / sub
        if p.exists():
            shutil.rmtree(p)
        p.mkdir(parents=True, exist_ok=True)
    data_sep = ";"
    cmd = [
        str(vpy), "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onedir",
        "--name", APP_NAME,
        "--distpath", str(build_root / "dist"),
        "--workpath", str(build_root / "work"),
        "--specpath", str(build_root / "spec"),
        "--paths", str(ROOT / "backend"),
        "--add-data", f"{ROOT / 'backend' / 'app' / 'data'}{data_sep}app/data",
        "--add-data", f"{ROOT / 'frontend' / 'dist'}{data_sep}frontend/dist",
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "app",
        "--collect-submodules", "paramiko",
        "--collect-all", "mujoco",
        "--collect-all", "glfw",
        "--collect-all", "OpenGL",
        "--collect-all", "cv2",
        "--collect-all", "imageio_ffmpeg",
        "--hidden-import", "multipart",
        "--hidden-import", "python_multipart",
        str(ROOT / "packaging" / "desktop_entry.py"),
    ]
    proc = run(cmd, cwd=ROOT, timeout=900)
    if proc.returncode != 0:
        raise SystemExit("[error] PyInstaller build failed")
    exe_dir = build_root / "dist" / APP_NAME
    exe = exe_dir / f"{APP_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"[error] built exe not found: {exe}")
    internal = exe_dir / "_internal"
    for rel in ("frontend/dist/index.html", "app/data/seed_benchmarks.json", "app/data/repair_cases.json"):
        if not (internal / rel).is_file():
            raise SystemExit(f"[error] bundled resource missing: _internal/{rel}")
    return exe


_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def http_post_json(url: str, payload: dict, timeout: float = 5.0) -> tuple[int, bytes]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)


def smoke_test(exe: Path, build_root: Path) -> None:
    if port_open(TEST_PORT):
        raise SystemExit(f"[error] test port {TEST_PORT} is already in use")
    runtime_dir = Path(tempfile.mkdtemp(prefix="r2s2r_native_win_test_rt_"))
    log_path = build_root / "smoke_test.log"
    env = os.environ.copy()
    env.update(
        {
            "R2S2R_PORT": str(TEST_PORT),
            "R2S2R_HOST": "127.0.0.1",
            "R2S2R_NO_BROWSER": "1",
            "R2S2R_RUNTIME_DIR": str(runtime_dir),
            "R2S2R_LOG_LEVEL": "warning",
        }
    )
    log_fh = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), env=env, stdout=log_fh, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                raise SystemExit(f"[error] exe exited early with code {proc.returncode}; log:\n{log_path.read_text(errors='replace')[-4000:]}")
            try:
                status, _, body = http_get(f"http://127.0.0.1:{TEST_PORT}/api/health", timeout=2)
                if status == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.5)
        if not ready:
            raise SystemExit(f"[error] exe did not become ready on port {TEST_PORT}; log:\n{log_path.read_text(errors='replace')[-4000:]}")

        checks: list[str] = []

        status, _, body = http_get(f"http://127.0.0.1:{TEST_PORT}/api/health")
        data = json.loads(body)
        assert status == 200 and data.get("ok") is True and data.get("service") == "r2s2r-studio", data
        checks.append(f"/api/health -> 200 {data}")

        status, headers, body = http_get(f"http://127.0.0.1:{TEST_PORT}/", headers={"Origin": "http://192.168.1.50:8765"})
        html = body.decode("utf-8", "replace")
        assert status == 200 and "R2S2R Studio" in html and "/assets/" in html
        assert headers.get("access-control-allow-origin") == "*", headers
        checks.append("/ -> 200 HTML (bundled frontend served), CORS ACAO=*")

        import re
        m = re.search(r'src="(/assets/[^"]+\.js)"', html)
        assert m, "built JS asset link not found in index.html"
        status, _, js = http_get(f"http://127.0.0.1:{TEST_PORT}{m.group(1)}")
        assert status == 200 and len(js) > 50_000
        checks.append(f"{m.group(1)} -> 200 ({len(js)} bytes)")

        status, _, body = http_get(f"http://127.0.0.1:{TEST_PORT}/api/evolution/summary")
        summary = json.loads(body)
        assert status == 200 and isinstance(summary, dict) and len(summary) > 0, summary
        checks.append(f"/api/evolution/summary -> 200 (keys={len(summary)}, bundled data found)")

        status, body = http_post_json(
            f"http://127.0.0.1:{TEST_PORT}/api/latency/simulate",
            {"delay_s": 0.8, "use_foresight": True, "use_contract": True, "friction_scale": 1.0},
        )
        sim = json.loads(body)
        assert status == 200 and sim.get("selected") and "F_freeze" in sim["selected"], sim
        checks.append("/api/latency/simulate -> 200 (latency_curve.json bundled data found)")

        status, _, body = http_get(f"http://127.0.0.1:{TEST_PORT}/api/benchmarks")
        bench = json.loads(body)
        assert status == 200 and len(bench.get("records", [])) >= 5, bench
        checks.append(f"/api/benchmarks -> 200 ({len(bench['records'])} seed records loaded)")

        status, _, body = http_get(f"http://127.0.0.1:{TEST_PORT}/api/serve-info")
        info = json.loads(body)
        assert status == 200 and info.get("dist_built") is True, info
        checks.append(f"/api/serve-info -> 200 {info}")

        for c in checks:
            print("  [PASS]", c)
        print(f"[ok] Windows native smoke test passed on port {TEST_PORT}")
    finally:
        if proc.poll() is None:
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log_fh.close()
        deadline = time.time() + 15
        while time.time() < deadline and port_open(TEST_PORT):
            time.sleep(0.3)
        if port_open(TEST_PORT):
            raise SystemExit(f"[error] port {TEST_PORT} still open after terminating exe")
        print(f"[ok] terminated test process; port {TEST_PORT} released")
        shutil.rmtree(runtime_dir, ignore_errors=True)


def zip_tree(src_root: Path, out_zip: Path, arc_root: str) -> int:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_zip.with_suffix(out_zip.suffix + ".tmp")
    count = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        root_info = zipfile.ZipInfo(arc_root + "/", date_time=FIXED_ZIP_TIME)
        root_info.external_attr = (0o040755 << 16) | 0x10
        root_info.compress_type = zipfile.ZIP_STORED
        zf.writestr(root_info, b"")
        entries: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(src_root):
            dirnames[:] = sorted(dirnames)
            base = Path(dirpath)
            for d in dirnames:
                entries.append(base / d)
            for f in sorted(filenames):
                entries.append(base / f)
        for p in entries:
            arc = f"{arc_root}/{p.relative_to(src_root).as_posix()}"
            if p.is_dir():
                zi = zipfile.ZipInfo(arc + "/", date_time=FIXED_ZIP_TIME)
                zi.external_attr = (0o040755 << 16) | 0x10
                zi.compress_type = zipfile.ZIP_STORED
                zf.writestr(zi, b"")
            elif p.is_file():
                zi = zipfile.ZipInfo(arc, date_time=FIXED_ZIP_TIME)
                mode = 0o755 if p.suffix.lower() in (".exe", ".dll", ".bat", ".pyd") else 0o644
                zi.external_attr = (0o100000 | mode) << 16
                zi.create_system = 3
                zf.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                count += 1
    tmp.replace(out_zip)
    return count


def package_exe(exe: Path, out_dir: Path, version: str) -> Path:
    build_root = exe.parent.parent.parent  # build/pyinstaller-win
    stage = build_root / "stage" / APP_NAME
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    exe_dir = exe.parent
    shutil.copy2(exe_dir / exe.name, stage / exe.name)
    shutil.copytree(exe_dir / "_internal", stage / "_internal")
    (stage / "启动 R2S2R Studio.bat").write_text(LAUNCH_BAT, encoding="utf-8", newline="\r\n")
    (stage / "README-安装说明.md").write_text(NATIVE_README, encoding="utf-8", newline="\r\n")
    out_zip = out_dir / f"r2s2r-studio-{version}-windows-x64-native-exe.zip"
    n_files = zip_tree(stage, out_zip, ZIP_ROOT)
    print(f"[ok] wrote {out_zip} ({out_zip.stat().st_size / 1024 / 1024:.2f} MiB, {n_files} files)")
    return out_zip


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--python", default=default_build_python(), help="base interpreter for the isolated build venv")
    parser.add_argument("--venv", default=str(Path(tempfile.gettempdir()) / "r2s2r_win_build_venv"))
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args()

    if os.name != "nt":
        raise SystemExit("[error] build_windows_native.py must run on Windows")
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    build_root = ROOT / "build" / "pyinstaller-win"
    build_root.mkdir(parents=True, exist_ok=True)

    print(f"[info] base python: {args.python}")
    vpy = ensure_build_venv(args.python, Path(args.venv))
    exe = build_exe(vpy, build_root)
    if not args.skip_smoke:
        smoke_test(exe, build_root)
    out_zip = package_exe(exe, out_dir, args.version)
    print(f"[done] {out_zip}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
