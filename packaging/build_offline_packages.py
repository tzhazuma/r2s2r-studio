"""Build the six offline desktop bundles for R2S2R Studio.

Each bundle contains the backend source (with bundled data JSON files), the
pre-built frontend, an offline pip wheelhouse for the target OS/architecture
(CPython 3.12 ABI), one-click launch scripts and a Chinese README.

Usage (from the repository root, any Python 3.10+ with pip):

    python packaging/build_offline_packages.py
    python packaging/build_offline_packages.py --only windows-x64,linux-x64
    python packaging/build_offline_packages.py --skip-download

Outputs land in ``dist-packages/``. Intermediate wheel caches and staging dirs
live in ``build/offline/`` (git-ignored).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist-packages"
BUILD_DIR = ROOT / "build" / "offline"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
SIM_REQUIREMENTS = ROOT / "backend" / "requirements-sim.txt"
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
FIXED_TAR_MTIME = 1767225600  # 2026-01-01T00:00:00Z

TARGETS = [
    dict(
        key="windows-x64",
        os="windows",
        arch="x64",
        label="Windows x64",
        wheel_platforms=["win_amd64"],
        format="zip",
    ),
    dict(
        key="windows-arm64",
        os="windows",
        arch="arm64",
        label="Windows ARM64",
        wheel_platforms=["win_arm64"],
        format="zip",
    ),
    dict(
        key="macos-x64",
        os="macos",
        arch="x64",
        label="macOS Intel (x86_64)",
        wheel_platforms=["macosx_10_9_x86_64", "macosx_10_9_universal2", "macosx_11_0_x86_64"],
        format="zip",
    ),
    dict(
        key="macos-arm64",
        os="macos",
        arch="arm64",
        label="macOS Apple Silicon (arm64)",
        wheel_platforms=["macosx_11_0_arm64", "macosx_11_0_universal2"],
        format="zip",
    ),
    dict(
        key="linux-x64",
        os="linux",
        arch="x64",
        label="Linux x86_64",
        wheel_platforms=["manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux_2_28_x86_64"],
        format="tar.gz",
    ),
    dict(
        key="linux-arm64",
        os="linux",
        arch="arm64",
        label="Linux ARM64 (aarch64)",
        wheel_platforms=["manylinux2014_aarch64", "manylinux_2_17_aarch64", "manylinux_2_28_aarch64"],
        format="tar.gz",
    ),
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def run(cmd: list[str], *, cwd: Path | None = None, capture: bool = True) -> subprocess.CompletedProcess:
    print("$", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=capture,
        check=False,
    )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def extra_requirements(target: dict) -> list[str]:
    """Dependencies selected by environment markers on the target OS.

    pip evaluates ``sys_platform`` markers against the *host* when using
    ``--platform``, so non-Windows extras required by ``uvicorn[standard]``
    (uvloop) have to be requested explicitly.
    """
    if target["os"] == "windows":
        return []
    return ["uvloop>=0.15.1"]


def package_basename(version: str, target: dict) -> str:
    return f"r2s2r-studio-{version}-{target['key']}"


def output_filename(version: str, target: dict) -> str:
    suffix = "offline.tar.gz" if target["format"] == "tar.gz" else "offline.zip"
    return f"r2s2r-studio-{version}-{target['key']}-{suffix}"


# --------------------------------------------------------------------------- #
# wheel download + validation
# --------------------------------------------------------------------------- #
def download_wheels(pip_python: str, target: dict, wheels_dir: Path) -> None:
    if wheels_dir.exists():
        shutil.rmtree(wheels_dir)
    wheels_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        pip_python, "-m", "pip", "download",
        "--disable-pip-version-check",
        "--only-binary=:all:",
        "--dest", str(wheels_dir),
        "--python-version", "312",
        "--implementation", "cp",
        "--abi", "cp312",
    ]
    for platform_tag in target["wheel_platforms"]:
        cmd += ["--platform", platform_tag]
    cmd += ["-r", str(REQUIREMENTS)] + extra_requirements(target)
    proc = run(cmd, cwd=ROOT)
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr)
        raise SystemExit(f"[error] pip download failed for {target['key']}")
    if not any(wheels_dir.glob("*.whl")):
        raise SystemExit(f"[error] no wheels downloaded for {target['key']}")
    # Optional simulation/vision modeling extension wheels (best-effort per architecture; never breaks base)
    if SIM_REQUIREMENTS.exists():
        import tempfile
        sim_tmp = Path(tempfile.mkdtemp(prefix="r2s2r_sim_wh_"))
        try:
            scmd = list(cmd)
            # replace '-r REQUIREMENTS' with sim requirements
            while str(REQUIREMENTS) in scmd:
                scmd.remove(str(REQUIREMENTS))
            # also strip extra base requirements (uvloop) appended after requirements
            scmd = scmd[:scmd.index("-d") + 2] if "-d" in scmd else scmd
            scmd = [
                pip_python, "-m", "pip", "download",
                "--disable-pip-version-check", "--only-binary=:all:",
                "--dest", str(sim_tmp), "--python-version", "312",
                "--implementation", "cp", "--abi", "cp312",
            ]
            for platform_tag in target["wheel_platforms"]:
                scmd += ["--platform", platform_tag]
            scmd += ["-r", str(SIM_REQUIREMENTS)]
            sproc = run(scmd, cwd=ROOT)
            if sproc.returncode != 0:
                scmd_mirror = list(scmd) + ["--index-url", "https://pypi.tuna.tsinghua.edu.cn/simple"]
                print(f"[info] {target['key']}: PyPI sim wheel download failed, retrying via Tsinghua mirror")
                sproc = run(scmd_mirror, cwd=ROOT)
            if sproc.returncode == 0:
                copied = 0
                for whl in sim_tmp.glob("*.whl"):
                    dst = wheels_dir / whl.name
                    if not dst.exists():
                        shutil.copy2(whl, dst)
                        copied += 1
                print(f"[info] {target['key']}: bundled {copied} simulation-extension wheels")
            else:
                print(f"[warn] {target['key']}: simulation wheels not resolvable for this arch; base package unaffected")
        finally:
            shutil.rmtree(sim_tmp, ignore_errors=True)


def _platform_tag_allowed(tag: str, target: dict) -> bool:
    tag = tag.strip().lower()
    if not tag:
        return False
    if tag == "any":
        return True
    if target["os"] == "windows":
        return tag == {"x64": "win_amd64", "arm64": "win_arm64"}[target["arch"]]
    if target["os"] == "macos":
        if not tag.startswith("macosx_"):
            return False
        cpu_suffix = "_x86_64" if target["arch"] == "x64" else "_arm64"
        return tag.endswith(cpu_suffix) or tag.endswith("_universal2") or (target["arch"] == "x64" and tag.endswith("_intel"))
    if target["os"] == "linux":
        arch_tag = "x86_64" if target["arch"] == "x64" else "aarch64"
        if tag == f"linux_{arch_tag}":
            return True
        return tag.startswith("manylinux") and tag.endswith("_" + arch_tag)
    return False


def _python_abi_allowed(py_field: str, abi_field: str) -> bool:
    py_tags = [p.strip() for p in py_field.split(".") if p.strip()]
    abi_tags = [a.strip() for a in abi_field.split(".") if a.strip()]
    for py in py_tags:
        if py in ("py3", "cp312"):
            return True
        if py.startswith("cp3") and "abi3" in abi_tags:
            return True
    return False


def parse_wheel_filename(name: str) -> tuple[str, str, str, str]:
    if not name.endswith(".whl"):
        raise ValueError(f"not a wheel filename: {name}")
    parts = name[:-4].split("-")
    if len(parts) < 5:
        raise ValueError(f"unexpected wheel filename: {name}")
    py_tag, abi_tag, platform_tag = parts[-3], parts[-2], parts[-1]
    dist_name = parts[0]
    return dist_name, py_tag, abi_tag, platform_tag


def validate_wheels(wheels_dir: Path, target: dict) -> list[dict]:
    files = sorted(wheels_dir.iterdir())
    if not files:
        raise SystemExit(f"[error] {target['key']}: wheels directory is empty")
    records: list[dict] = []
    for f in files:
        if f.suffix != ".whl":
            raise SystemExit(f"[error] {target['key']}: non-wheel file in wheelhouse: {f.name}")
        dist, py_tag, abi_tag, plat_tag = parse_wheel_filename(f.name)
        platform_tags = plat_tag.split(".")
        if not all(_platform_tag_allowed(t, target) for t in platform_tags):
            raise SystemExit(
                f"[error] {target['key']}: wheel has foreign platform tag: {f.name} ({plat_tag})"
            )
        if not _python_abi_allowed(py_tag, abi_tag):
            raise SystemExit(
                f"[error] {target['key']}: wheel is not CPython 3.12 compatible: {f.name} ({py_tag}-{abi_tag})"
            )
        records.append(dict(filename=f.name, dist=dist, python=py_tag, abi=abi_tag, platform=plat_tag))
    if target["os"] != "windows" and not any(r["dist"].lower().startswith("uvloop") for r in records):
        raise SystemExit(f"[error] {target['key']}: uvloop wheel missing (required by uvicorn[standard] on non-Windows)")
    return records


def verify_offline_resolvable(pip_python: str, target: dict, wheels_dir: Path) -> None:
    """Re-resolve requirements.txt strictly offline from the wheelhouse."""
    tmp_dir = BUILD_DIR / "verify" / target["key"]
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        pip_python, "-m", "pip", "download",
        "--disable-pip-version-check",
        "--no-index",
        "--find-links", str(wheels_dir),
        "--only-binary=:all:",
        "--dest", str(tmp_dir),
        "--python-version", "312",
        "--implementation", "cp",
        "--abi", "cp312",
    ]
    for platform_tag in target["wheel_platforms"]:
        cmd += ["--platform", platform_tag]
    cmd += ["-r", str(REQUIREMENTS)] + extra_requirements(target)
    proc = run(cmd, cwd=ROOT)
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr)
        raise SystemExit(f"[error] offline resolution failed for {target['key']}")
    expected = {p.name for p in wheels_dir.glob("*.whl")}
    got = {p.name for p in tmp_dir.glob("*.whl")}
    if not (got <= expected):
        missing = sorted(expected - got)
        extra = sorted(got - expected)
        raise SystemExit(
            f"[error] {target['key']}: offline resolution mismatch; missing={missing} extra={extra}"
        )
    shutil.rmtree(tmp_dir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# launcher scripts / README
# --------------------------------------------------------------------------- #
def install_bat(version: str, target: dict) -> str:
    return rf"""@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "HOST=%R2S2R_HOST%"
if not defined HOST set "HOST=127.0.0.1"
set "PORT=%R2S2R_PORT%"
if not defined PORT set "PORT=8765"
if not defined R2S2R_RUNTIME_DIR set "R2S2R_RUNTIME_DIR=%USERPROFILE%\.r2s2r-studio"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ============================================================
echo   R2S2R Studio {version} - {target['label']} 离线安装与启动
echo ============================================================
echo.

echo [1/3] 检测 Python 3.12 ...
set "PYEXE="
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3.12"
if defined PYEXE goto :have_python

python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :have_python

py -3.11 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3.11"
if defined PYEXE goto :have_python

py -3.13 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3.13"
if defined PYEXE goto :have_python

python -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :have_python

echo [错误] 未找到可用的 Python 3.12（推荐）或 3.11~3.13。
echo 请安装 64 位 Python 3.12（Windows x64 请选 Windows installer 64-bit），
echo 安装时勾选 "Add python.exe to PATH"，然后重新双击本脚本。
echo 若不想安装 Python，可改用 R2S2R Studio Windows x64 原生可执行版。
pause
exit /b 1

:have_python
echo [提示] 已选择解释器: %PYEXE%
if not exist ".venv\Scripts\python.exe" (
  echo [2/3] 正在创建本地虚拟环境 .venv ...
  %PYEXE% -m venv .venv
  if errorlevel 1 goto :fail
)
set "VPY=.venv\Scripts\python.exe"

echo [3/3] 正在从本地 wheels 离线安装依赖（不访问网络）...
"%VPY%" -m pip install --disable-pip-version-check --no-index --find-links wheels -r backend\requirements.txt
if exist backend\requirements-sim.txt "%VPY%" -m pip install --disable-pip-version-check --no-index --find-links wheels -r backend\requirements-sim.txt
if errorlevel 1 echo [提示] 当前架构无可离线安装的仿真扩展 wheel，核心工作台已就绪（如需物理仿真可联网 pip install -r backend\requirements-sim.txt）
if errorlevel 1 goto :fail

echo.
echo R2S2R Studio 即将启动: http://127.0.0.1:%PORT%/
echo 运行时数据目录: %R2S2R_RUNTIME_DIR%
echo 关闭本窗口或按 Ctrl+C 可停止服务。
echo.
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:%PORT%/'" >nul 2>nul
"%VPY%" -m uvicorn app.main:app --app-dir backend --host %HOST% --port %PORT%
exit /b 0

:fail
echo.
echo [错误] 安装或启动失败。
echo 请确认：1) 使用 64 位 Python 3.12；2) wheels 目录完整未被杀毒软件删除；3) 当前目录有写入权限。
pause
exit /b 1
"""


def install_sh() -> str:
    return r"""#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

HOST="${R2S2R_HOST:-127.0.0.1}"
PORT="${R2S2R_PORT:-8765}"
export R2S2R_HOST="$HOST"
export R2S2R_PORT="$PORT"
export R2S2R_RUNTIME_DIR="${R2S2R_RUNTIME_DIR:-$HOME/.r2s2r-studio}"

if [ "${1:-}" = "--install-desktop" ]; then
  APP_DIR="$(pwd)"
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/r2s2r-studio.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=R2S2R Studio
Comment=Real2Sim2Real remote SSH experiment and inference optimization workbench
Exec=bash "$APP_DIR/install.sh"
Path=$APP_DIR
Terminal=true
Categories=Development;Science;Network;
EOF
  chmod +x "$HOME/.local/share/applications/r2s2r-studio.desktop"
  echo "已安装应用菜单快捷方式: $HOME/.local/share/applications/r2s2r-studio.desktop"
  echo "可从应用菜单搜索 R2S2R Studio 启动。"
  exit 0
fi

find_python() {
  local cand
  for cand in python3.12 /usr/local/bin/python3.12 /opt/homebrew/bin/python3.12 python3.13 python3.11 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' >/dev/null 2>&1; then
        command -v "$cand"
        return 0
      fi
    fi
  done
  return 1
}

PY="$(find_python || true)"
if [ -z "${PY:-}" ]; then
  echo "[错误] 未找到 Python 3.12（推荐）或 3.11~3.13。" >&2
  echo "请先安装 64 位 CPython 3.12（macOS 可用 python.org 官方安装包或 Homebrew；" >&2
  echo "Debian/Ubuntu 可执行 sudo apt install python3.12 python3.12-venv）。" >&2
  exit 1
fi

PYVER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
echo "[提示] 使用 Python 解释器: $PY ($PYVER)"
if [ "$PYVER" != "3.12" ]; then
  echo "[警告] 当前 Python 版本为 $PYVER；本离线包的二进制 wheel 按 CPython 3.12 编译，" >&2
  echo "       非 3.12 版本可能安装失败，强烈建议使用 Python 3.12。" >&2
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 正在创建本地虚拟环境 .venv ..."
  "$PY" -m venv .venv
fi
VPY=".venv/bin/python"

echo "[2/3] 正在从本地 wheels 离线安装依赖（不访问网络）..."
"$VPY" -m pip install --disable-pip-version-check --no-index --find-links wheels -r backend/requirements.txt
if [ -f backend/requirements-sim.txt ]; then
  "$VPY" -m pip install --disable-pip-version-check --no-index --find-links wheels -r backend/requirements-sim.txt || echo "[提示] 当前架构无离线仿真扩展 wheel，核心工作台已就绪（可联网安装 requirements-sim.txt）"
fi

echo "[3/3] R2S2R Studio 即将启动: http://${HOST}:${PORT}/"
echo "运行时数据目录: $R2S2R_RUNTIME_DIR"
echo "关闭本终端或按 Ctrl+C 可停止服务。"

(
  sleep 2
  URL="http://127.0.0.1:${PORT}/"
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
) &

exec "$VPY" -m uvicorn app.main:app --app-dir backend --host "$HOST" --port "$PORT"
"""


MAC_COMMAND = """#!/bin/bash
cd "$(dirname "$0")" || exit 1
exec bash ./install.sh
"""

LINUX_DESKTOP = """[Desktop Entry]
Type=Application
Version=1.0
Name=R2S2R Studio
Comment=Real2Sim2Real remote SSH experiment and inference optimization workbench
Exec=bash /path/to/r2s2r-studio/install.sh
Path=/path/to/r2s2r-studio
Terminal=true
Categories=Development;Science;Network;
"""


def readme_md(version: str, target: dict) -> str:
    key = target["key"]
    os_name = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[target["os"]]
    arch_name = {"x64": "x64 (64 位 Intel/AMD)", "arm64": "ARM64"}[target["arch"]]
    native_note = ""
    if key in ("windows-x64", "linux-x64"):
        native_note = f"""
## 免装 Python 的原生可执行版

本平台另有原生可执行版本（已用 PyInstaller 打包好 Python 运行时与全部依赖，无需预装 Python）：

- Windows x64：`r2s2r-studio-{version}-windows-x64-native-exe.zip`（解压后双击 `启动 R2S2R Studio.bat`）
- Linux x64：`r2s2r-studio-{version}-linux-x64-native-elf.tar.gz`（解压后执行 `./start.sh`）

如果你不想管理 Python 环境，推荐直接使用对应的原生可执行版。
"""
    unix_launch = ""
    if target["os"] == "macos":
        unix_launch = """- **macOS 双击启动**：在访达中双击 `R2S2R-Studio.command`（首次若被 Gatekeeper 拦截，请右键 → 打开；或执行 `xattr -dr com.apple.quarantine r2s2r-studio-*` 后重试）。
"""
    elif target["os"] == "linux":
        unix_launch = """- **Linux 应用菜单快捷方式**：执行 `./install.sh --install-desktop` 可自动在 `~/.local/share/applications/` 生成菜单项；也可手动编辑包内 `r2s2r-studio.desktop` 里的 `/path/to/r2s2r-studio` 为实际解压路径后复制到 `~/.local/share/applications/`。
- Debian/Ubuntu 若创建 venv 失败，请先安装：`sudo apt install python3.12 python3.12-venv`。
"""
    if target["os"] == "windows":
        launch = f"""## 安装与启动（Windows）

1. 将压缩包解压到任意英文路径目录（例如 `D:\\Apps\\r2s2r-studio-{version}-{key}`）。
2. 双击包根目录下的 **`{package_basename(version, target)}-install.bat`**。
   - 脚本会自动检测 `py -3.12` 或 `python`，在包目录内创建 `.venv` 虚拟环境；
   - 然后执行 `python -m pip install --no-index --find-links wheels -r backend\\requirements.txt`，全程不访问网络；
   - 安装完成后自动启动后端并打开浏览器访问 `http://127.0.0.1:8765/`。
3. 首次运行会自动创建运行时数据目录：`%USERPROFILE%\\.r2s2r-studio`。
4. 关闭命令行窗口或按 `Ctrl+C` 即可停止服务。
"""
        open_browser = "脚本会自动打开浏览器访问 `http://127.0.0.1:8765/`。"
    else:
        launch = f"""## 安装与启动（{os_name}）

1. 解压压缩包到任意目录，并在终端进入解压出的 `r2s2r-studio` 目录。
2. 执行以下命令（脚本会自动创建 `.venv` 并从 `wheels/` 离线安装依赖，全程不访问网络）：

   ```bash
   chmod +x install.sh R2S2R-Studio.command
   ./install.sh
   ```

3. Mac 也可在访达中直接双击 `R2S2R-Studio.command` 启动。
4. 首次运行会自动创建运行时数据目录：`~/.r2s2r-studio`。
5. 按 `Ctrl+C` 即可停止服务。
{unix_launch}"""
        open_browser = "启动后会自动调用 `open`（macOS）或 `xdg-open`（Linux）打开浏览器访问 `http://127.0.0.1:8765/`，也可手动在浏览器打开。"

    python_req = "64 位 CPython 3.12"
    if target["arch"] == "arm64" and target["os"] == "windows":
        python_req = "ARM64 版 CPython 3.12"
    elif target["os"] == "macos":
        python_req = "CPython 3.12（" + ("universal2 / arm64 版" if target["arch"] == "arm64" else "universal2 / x86_64 版") + "）"
    elif target["os"] == "linux":
        python_req = "CPython 3.12（" + ("x86_64 版" if target["arch"] == "x64" else "aarch64 版") + "）"

    py_venv_hint = ""
    if target["os"] == "linux":
        py_venv_hint = "\n- Debian/Ubuntu 若提示缺少 venv/ensurepip：`sudo apt install python3.12 python3.12-venv`。"
    elif target["os"] == "macos":
        py_venv_hint = "\n- macOS 若提示找不到 python3.12：可用 python.org 官方安装包，或 `brew install python@3.12`。"
    elif target["os"] == "windows":
        py_venv_hint = "\n- Windows 安装 Python 3.12 时请勾选 **Add python.exe to PATH**，并确保安装的是对应架构（" + ("ARM64" if target["arch"] == "arm64" else "64-bit x64") + "）版本。"

    return f"""# R2S2R Studio {version} 离线安装包 — {target['label']}

本压缩包是 **R2S2R Studio {version}** 面向 **{os_name} / {arch_name}** 平台的**离线安装包**。

- 适用系统：{target['label']}
- 需要预装：**{python_req}**（Windows/macOS/Linux 均需 64 位；本包内 `wheels/` 的二进制轮子统一按 CPython 3.12 ABI 编译）
- 依赖：`wheels/` 目录内已包含全部依赖的离线 wheel（约 {len(list((BUILD_DIR / 'wheels' / key).glob('*.whl')) or [1])} 个），**无网络也能完成安装**，安装过程使用 `pip install --no-index --find-links wheels`，不会访问 PyPI。
- 后端源码：`backend/app/`（纯 Python 源码，含 `data/*.json` 初始数据）
- 前端：`frontend/dist/`（已预编译，无需 Node.js）
- 默认监听：`127.0.0.1:8765`；默认运行时数据目录：{"`%USERPROFILE%\\.r2s2r-studio`" if target['os'] == 'windows' else "`~/.r2s2r-studio`"}

{native_note}
{launch}
{open_browser}

### 自定义端口 / 监听地址 / 数据目录

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `R2S2R_PORT` | `8765` | 服务端口 |
| `R2S2R_HOST` | `127.0.0.1` | 监听地址；设为 `0.0.0.0` 可让手机/平板/局域网其他设备访问 `http://<本机局域网IP>:8765/` |
| `R2S2R_RUNTIME_DIR` | `~/.r2s2r-studio` | 运行时数据目录（SQLite 数据库与主机配置） |
| `R2S2R_CORS_ORIGINS` | `*` | 允许跨源访问 `/api` 的来源（默认允许全部，适配移动端原生壳） |

Windows 示例（命令提示符）：

```bat
set R2S2R_PORT=9000
{package_basename(version, target)}-install.bat
```

macOS / Linux 示例：

```bash
R2S2R_PORT=9000 R2S2R_HOST=0.0.0.0 ./install.sh
```

### 目录结构

```
r2s2r-studio/
├── backend/
│   ├── app/                # 后端源码（main.py、presets.py、job_manager.py 等）
│   │   └── data/           # 内置 JSON 数据（种子基准、修复用例、演化摘要等）
│   ├── tests/              # pytest 测试
│   └── requirements.txt    # 固定版本的依赖清单
├── frontend/
│   └── dist/               # 预编译前端静态资源
├── wheels/                 # 本平台离线 wheel 仓库（CPython 3.12）
├── README-安装说明.md       # 本文件
└── 启动脚本
```

### 离线自检（可选）

解压后、联网前即可验证离线 wheel 仓库是否完整：

```bash
# macOS / Linux
.venv/bin/python -m pip install --no-index --find-links wheels -r backend/requirements.txt
.venv/bin/python -m pytest backend/tests -q
```

Windows：

```bat
.venv\\Scripts\\python.exe -m pytest backend\\tests -q
```

### 手机 / 平板访问（配合 iOS / Android 壳）

1. 启动时设置 `R2S2R_HOST=0.0.0.0`（例如 `R2S2R_HOST=0.0.0.0 ./install.sh`）。
2. 在手机浏览器或原生壳中访问 `http://<电脑的局域网 IP>:8765/`。
3. 后端已默认允许跨源调用 `/api`（`R2S2R_CORS_ORIGINS=*`）。
4. iOS 用户可额外使用 `r2s2r-studio-{version}-ios-webclip.mobileconfig` 主屏幕 Web Clip，或 `r2s2r-studio-{version}-ios-capacitor-xcode.zip` Xcode 工程；Android / HarmonyOS 原生壳请使用对应的移动端壳工程。

### 常见问题

- **提示找不到 Python 3.12**：请安装对应架构的 CPython 3.12，并确认 `python3.12 --version`（macOS/Linux）或 `py -3.12 --version`（Windows）可用。{py_venv_hint}
- **pip 报 `No matching distribution found`**：通常是没有使用 Python 3.12，或 `wheels/` 目录被移动/删改。请重新解压原始压缩包并使用 Python 3.12。
- **端口 8765 被占用**：设置 `R2S2R_PORT` 为其他端口后重新启动。
- **macOS 首次双击 `.command` 提示无法打开**：右键该文件 → 打开；或在终端执行 `xattr -dr com.apple.quarantine <解压目录>`。
- **安全说明**：SSH 登录密码只保存在后端进程内存中，不会写入磁盘；`hosts.json` 仅保存地址、端口、用户名、密钥路径与回退列表等非敏感配置。
"""


# --------------------------------------------------------------------------- #
# staging + archives
# --------------------------------------------------------------------------- #
def _ignore_caches(_dir: str, names: list[str]) -> set[str]:
    ignored = set()
    for n in names:
        if n in ("__pycache__", ".pytest_cache", ".mypy_cache", ".DS_Store", "Thumbs.db"):
            ignored.add(n)
        elif n.endswith(".pyc") or n.endswith(".pyo"):
            ignored.add(n)
    return ignored


def stage_package(version: str, target: dict, wheels_dir: Path, stage_parent: Path) -> Path:
    pkg_root = stage_parent / "r2s2r-studio"
    if pkg_root.exists():
        shutil.rmtree(pkg_root)
    (pkg_root / "backend").mkdir(parents=True, exist_ok=True)

    shutil.copytree(ROOT / "backend" / "app", pkg_root / "backend" / "app", ignore=_ignore_caches)
    tests_src = ROOT / "backend" / "tests"
    if tests_src.is_dir():
        shutil.copytree(tests_src, pkg_root / "backend" / "tests", ignore=_ignore_caches)
    shutil.copy2(REQUIREMENTS, pkg_root / "backend" / "requirements.txt")
    if SIM_REQUIREMENTS.exists():
        shutil.copy2(SIM_REQUIREMENTS, pkg_root / "backend" / "requirements-sim.txt")

    dist_src = ROOT / "frontend" / "dist"
    if not (dist_src / "index.html").is_file():
        raise SystemExit("[error] frontend/dist/index.html not found; run `cd frontend && npm run build` first")
    shutil.copytree(dist_src, pkg_root / "frontend" / "dist")

    shutil.copytree(wheels_dir, pkg_root / "wheels")

    if target["os"] == "windows":
        bat_name = f"{package_basename(version, target)}-install.bat"
        (pkg_root / bat_name).write_text(install_bat(version, target), encoding="utf-8", newline="\r\n")
    else:
        (pkg_root / "install.sh").write_text(install_sh(), encoding="utf-8", newline="\n")
        (pkg_root / "R2S2R-Studio.command").write_text(MAC_COMMAND, encoding="utf-8", newline="\n")
        (pkg_root / "r2s2r-studio.desktop").write_text(LINUX_DESKTOP, encoding="utf-8", newline="\n")

    (pkg_root / "README-安装说明.md").write_text(readme_md(version, target), encoding="utf-8", newline="\n")
    return pkg_root


def _mode_for(rel: Path) -> int:
    if rel.suffix in (".sh", ".command", ".desktop", ".bat"):
        return 0o755
    return 0o644


def build_zip(pkg_root: Path, out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_zip.with_suffix(out_zip.suffix + ".tmp")
    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        dirs = [pkg_root] + sorted([p for p in pkg_root.rglob("*") if p.is_dir()])
        for d in dirs:
            arc = d.relative_to(pkg_root.parent).as_posix() + "/"
            zi = zipfile.ZipInfo(arc, date_time=FIXED_ZIP_TIME)
            zi.external_attr = (0o040755 << 16) | 0x10
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, b"")
        files = sorted(p for p in pkg_root.rglob("*") if p.is_file())
        for f in files:
            rel = f.relative_to(pkg_root)
            arc = f.relative_to(pkg_root.parent).as_posix()
            zi = zipfile.ZipInfo(arc, date_time=FIXED_ZIP_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = ((0o100000 | _mode_for(rel)) << 16)
            zi.create_system = 3  # Unix, so unzip/Archive Utility honours exec bits
            zf.writestr(zi, f.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    tmp_zip.replace(out_zip)


def build_tar_gz(pkg_root: Path, out_tar: Path) -> None:
    out_tar.parent.mkdir(parents=True, exist_ok=True)
    tmp_tar = out_tar.with_suffix(out_tar.suffix + ".tmp")
    raw = tmp_tar.open("wb")
    try:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
                entries = [pkg_root] + sorted(pkg_root.rglob("*"))
                for p in entries:
                    arc = p.relative_to(pkg_root.parent).as_posix()
                    ti = tf.gettarinfo(str(p), arcname=arc)
                    ti.uid = 0
                    ti.gid = 0
                    ti.uname = "root"
                    ti.gname = "root"
                    ti.mtime = FIXED_TAR_MTIME
                    if p.is_dir():
                        ti.mode = 0o755
                        ti.type = tarfile.DIRTYPE
                        tf.addfile(ti)
                    elif p.is_file():
                        rel = p.relative_to(pkg_root)
                        ti.mode = _mode_for(rel)
                        ti.size = p.stat().st_size
                        with p.open("rb") as fh:
                            tf.addfile(ti, fh)
    finally:
        raw.close()
    tmp_tar.replace(out_tar)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description="Build R2S2R Studio offline desktop bundles")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--only", default="", help="comma separated target keys")
    parser.add_argument("--skip-download", action="store_true", help="reuse wheels cached in build/offline/wheels")
    parser.add_argument("--pip-python", default=sys.executable, help="Python interpreter used to run pip download")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    selected = [t for t in TARGETS if not args.only or t["key"] in {x.strip() for x in args.only.split(",") if x.strip()}]
    if not selected:
        raise SystemExit("[error] no matching targets")

    summary: list[dict] = []
    for target in selected:
        t0 = time.time()
        key = target["key"]
        print(f"\n===== [{key}] downloading / validating wheels =====", flush=True)
        wheels_dir = BUILD_DIR / "wheels" / key
        if args.skip_download and wheels_dir.is_dir() and any(wheels_dir.glob("*.whl")):
            print(f"[{key}] reusing cached wheels in {wheels_dir}", flush=True)
        else:
            download_wheels(args.pip_python, target, wheels_dir)
        records = validate_wheels(wheels_dir, target)

        verify_offline_resolvable(args.pip_python, target, wheels_dir)

        print(f"[{key}] staging package ({len(records)} wheels)", flush=True)
        stage_parent = BUILD_DIR / "stage" / key
        if stage_parent.exists():
            shutil.rmtree(stage_parent)
        stage_parent.mkdir(parents=True, exist_ok=True)
        pkg_root = stage_package(args.version, target, wheels_dir, stage_parent)

        out_name = output_filename(args.version, target)
        out_path = out_dir / out_name
        if target["format"] == "zip":
            build_zip(pkg_root, out_path)
        else:
            build_tar_gz(pkg_root, out_path)

        size = out_path.stat().st_size
        digest = sha256_file(out_path)
        summary.append(
            dict(
                key=key,
                label=target["label"],
                os=target["os"],
                arch=target["arch"],
                filename=out_name,
                path=str(out_path),
                bytes=size,
                sha256=digest,
                wheels=len(records),
                wheel_platforms=target["wheel_platforms"],
                wheel_files=[r["filename"] for r in records],
                seconds=round(time.time() - t0, 1),
            )
        )
        print(f"[{key}] wrote {out_name} ({size / 1024 / 1024:.2f} MiB, {len(records)} wheels, sha256={digest[:16]}...) in {time.time() - t0:.1f}s", flush=True)

    summary_path = BUILD_DIR / "offline_packages_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    if args.only and summary_path.exists():
        try:
            existing = {x["key"]: x for x in json.loads(summary_path.read_text(encoding="utf-8"))}
        except Exception:
            existing = {}
        for item in summary:
            existing[item["key"]] = item
        summary = list(existing.values())
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSummary written to {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
