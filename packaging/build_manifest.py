"""Write dist-packages/MANIFEST_DESKTOP_IOS.json describing the desktop + iOS deliverables.

Includes filename, byte size, SHA256, target OS/arch and a short description for
every desktop / iOS artifact produced by the other packaging scripts. Files
owned by other agents (e.g. Android/HarmonyOS shells) are ignored.

Usage:
    python packaging/build_manifest.py
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist-packages"
VERSION = "1.0.0"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def count_wheel_entries(path: Path) -> int:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            return sum(1 for n in zf.namelist() if "/wheels/" in n and n.endswith(".whl"))
    if path.name.endswith(".tar.gz"):
        with tarfile.open(path) as tf:
            return sum(1 for m in tf.getmembers() if "/wheels/" in m.name and m.name.endswith(".whl"))
    return 0


def deliverables(version: str) -> list[dict]:
    items: list[dict] = []
    offline = [
        ("windows-x64", "windows", "x64", "zip", ["win_amd64"]),
        ("windows-arm64", "windows", "arm64", "zip", ["win_arm64"]),
        ("macos-x64", "macos", "x64", "zip", ["macosx_10_9_x86_64", "macosx_10_9_universal2", "macosx_11_0_x86_64"]),
        ("macos-arm64", "macos", "arm64", "zip", ["macosx_11_0_arm64", "macosx_11_0_universal2"]),
        ("linux-x64", "linux", "x64", "tar.gz", ["manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux_2_28_x86_64"]),
        ("linux-arm64", "linux", "arm64", "tar.gz", ["manylinux2014_aarch64", "manylinux_2_17_aarch64", "manylinux_2_28_aarch64"]),
    ]
    for key, os_name, arch, fmt, plats in offline:
        ext = "offline.tar.gz" if fmt == "tar.gz" else "offline.zip"
        filename = f"r2s2r-studio-{version}-{key}-{ext}"
        label = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[os_name]
        items.append(
            dict(
                filename=filename,
                kind="offline-wheel-bundle",
                platform=os_name,
                arch=arch,
                format=fmt,
                wheel_python="cp312",
                wheel_platforms=plats,
                description=f"{label} {arch} 离线安装包：后端源码 + 预编译前端 + 对应平台 CPython 3.12 离线 wheel 仓库（wheels/）+ 一键启动脚本 + 中文安装说明；需要预装 Python 3.12。",
            )
        )
    items.extend(
        [
            dict(
                filename=f"r2s2r-studio-{version}-windows-x64-native-exe.zip",
                kind="native-executable",
                platform="windows",
                arch="x64",
                format="zip",
                description="Windows x64 原生可执行版（PyInstaller onedir）：内置 Python 运行时/依赖/前端与数据，免装 Python；解压后双击 `启动 R2S2R Studio.bat`，已实测 /api/health、/、静态资源、内置数据接口与 CORS。",
            ),
            dict(
                filename=f"r2s2r-studio-{version}-linux-x64-native-elf.tar.gz",
                kind="native-executable",
                platform="linux",
                arch="x64",
                format="tar.gz",
                description="Linux x86_64 原生可执行版（PyInstaller onedir ELF）：内置 Python 运行时/依赖/前端与数据，免装 Python；解压后 `./start.sh` 启动，已在 WSL 实测 /api/health、/、静态资源、内置数据接口与 CORS。",
            ),
            dict(
                filename=f"r2s2r-studio-{version}-ios-capacitor-xcode.zip",
                kind="ios-xcode-project",
                platform="ios",
                arch="arm64 (device) / arm64+x86_64 (simulator)",
                format="zip",
                description="iOS Capacitor 9.2.1 Xcode 工程（Swift Package Manager，已内置 vendored capacitor-ios，无 node_modules）：解压后用 Xcode 打开 ios/App/App.xcodeproj，修改 capacitor.config.json 的 server.url 后签名编译；含 Info.plist ATS/本地网络配置与中文编译说明。",
            ),
            dict(
                filename=f"r2s2r-studio-{version}-ios-webclip.mobileconfig",
                kind="ios-webclip-profile",
                platform="ios",
                arch="any iPhone/iPad",
                format="mobileconfig (XML plist)",
                description="Apple 配置描述文件（com.apple.webClip.managed）：把 R2S2R Studio 安装为 iPhone/iPad 主屏幕全屏 Web Clip，内嵌 512x512 PNG 图标（base64），URL 占位 http://192.168.1.100:8765，修改后 AirDrop 安装；已用 Python plistlib 校验合法。",
            ),
            dict(
                filename="iOS-使用说明.txt",
                kind="ios-usage-guide",
                platform="ios",
                arch="any iPhone/iPad",
                format="text (UTF-8 BOM)",
                description="iOS 两种安装方式中文说明：修改 .mobileconfig URL 后 AirDrop 安装 Web Clip；或 Safari 打开后端地址后“添加到主屏幕”。",
            ),
        ]
    )
    return items


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    files: list[dict] = []
    missing: list[str] = []
    for item in deliverables(args.version):
        path = out_dir / item["filename"]
        if not path.is_file():
            missing.append(item["filename"])
            continue
        entry = dict(item)
        entry["relative_path"] = path.relative_to(ROOT).as_posix()
        entry["absolute_path"] = str(path)
        entry["bytes"] = path.stat().st_size
        entry["size_mib"] = round(path.stat().st_size / 1024 / 1024, 3)
        entry["sha256"] = sha256_file(path)
        if item["kind"] == "offline-wheel-bundle":
            entry["wheel_count"] = count_wheel_entries(path)
        files.append(entry)

    manifest = {
        "manifest": "MANIFEST_DESKTOP_IOS.json",
        "project": "R2S2R Studio",
        "version": args.version,
        "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "output_dir": str(out_dir),
        "note": "Desktop + iOS packaging deliverables (offline wheel bundles, native executables, iOS Capacitor Xcode project, iOS WebClip profile). Mobile Android/HarmonyOS artifacts are produced separately and not listed here.",
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "files": files,
    }
    manifest_path = out_dir / "MANIFEST_DESKTOP_IOS.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {manifest_path} ({len(files)} files, {manifest['total_bytes'] / 1024 / 1024:.2f} MiB total)")
    if missing:
        print("[warn] missing deliverables: " + ", ".join(missing))
        return 1
    for f in files:
        print(f"  {f['filename']}  {f['bytes']} bytes  sha256={f['sha256'][:16]}...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
