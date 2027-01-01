"""Generate the R2S2R Studio iOS Capacitor Xcode project bundle.

Runs on Windows / macOS / Linux (needs Node.js + npm + network to fetch the
Capacitor packages). Steps:

1. Scaffold a temporary Capacitor project under ``dist-packages/_ios_build``.
2. ``npx cap add ios`` with the real ``webDir`` pointing at frontend/dist.
3. Vendor ``@capacitor/ios`` into ``ios/App/CapApp-SPM/symlinks/capacitor-ios``
   so the Xcode project resolves its Swift Package without node_modules.
4. Rewrite capacitor.config.json to a portable ``webDir: "www"`` layout,
   bundle ``www/`` + sync ``ios/App/App/public`` and the bundled config.
5. Patch Info.plist with ATS + local-network usage description.
6. Add the Chinese build guide, zip everything to ``dist-packages/`` (fixed
   timestamps, no node_modules) and remove the temporary build directory.

Usage:
    python packaging/build_ios_capacitor.py
    python packaging/build_ios_capacitor.py --keep-build --capacitor-version 9.2.1
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist-packages"
VERSION = "1.0.0"
DEFAULT_CAP_VERSION = "9.2.1"
PLACEHOLDER_URL = "http://192.168.1.100:8765"
APP_ID = "org.r2s2r.studio"
APP_NAME = "R2S2R Studio"
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
ZIP_ROOT = "r2s2r-studio-ios"

IOS_README = """# R2S2R Studio iOS 原生壳（Capacitor Xcode 工程）编译说明

本压缩包是 **R2S2R Studio {version}** 的 iOS 原生壳工程，由 Capacitor {cap_version} 生成，使用 **Swift Package Manager** 管理原生依赖（`@capacitor/ios` 已随工程内置于 `ios/App/CapApp-SPM/symlinks/capacitor-ios`，**无需 CocoaPods / `pod install`，无需联网解析 Swift 包**）。

- Bundle ID：`{app_id}`（可在 Xcode 中修改为自己唯一的 Bundle ID）
- App 名称：`{app_name}`
- 最低系统版本：iOS 16（Capacitor 9 要求）
- 工程入口：`ios/App/App.xcodeproj`（用 Xcode 16 及以上打开）

> 本工程的设计：WebView 通过 `capacitor.config.json` 中的 `server.url` **直接加载你局域网内运行的 R2S2R Studio 后端页面**。
> 这样页面与 `/api` 同源，REST 与 WebSocket 均无跨域问题，最稳定。后端本身提供已经构建好的前端静态资源，因此 App 无需内置前端也能工作（包内 `www/` 与 `ios/App/App/public/` 为兜底资源）。

---

## 一、在 Mac 上编译前的准备

1. **一台 Mac** + **Xcode 16 或更新版本**（App Store 免费下载；首次启动需同意许可协议并安装 iOS 平台组件）。
2. **iPhone / iPad**：系统 iOS 16 及以上。要真机安装，需要在 Xcode 中配置开发者签名（见下文“签名”）。
   - 仅使用免费的 Apple ID（Personal Team）即可把 App 直接 Run 到自己的设备（7 天有效，到期重新 Run 即可），但**不能**导出 `.ipa` 分发；
   - 如需导出 `.ipa`（Ad Hoc / App Store / TestFlight），需要付费的 Apple Developer Program 账号。
3. **后端准备**：在运行 R2S2R Studio 的电脑上让后端监听局域网并放行防火墙端口：
   - Windows：`set R2S2R_HOST=0.0.0.0` 后运行离线安装脚本或原生可执行版；
   - macOS / Linux：`R2S2R_HOST=0.0.0.0 ./install.sh`；
   - 用手机 Safari 访问 `http://<电脑局域网IP>:8765/` 能打开，说明网络已通。

## 二、修改服务器地址（必做）

本工程里有两处内容相同的 `capacitor.config.json`，App 实际读取的是 `ios/App/App/capacitor.config.json`（打包进 App 的那份）：

- `capacitor.config.json`（工程根目录）
- `ios/App/App/capacitor.config.json`（App 实际使用）

把其中的：

```json
"server": {{
  "url": "http://192.168.1.100:8765",
  ...
}}
```

中的 `http://192.168.1.100:8765` 改成你自己的后端地址（保留 `http://` 前缀、端口；手机和电脑需在同一局域网）。**两个文件都要改，保持内容一致。**

> 也可以在 Mac 上安装 Node.js 后，在工程根目录执行 `npm install && npx cap sync ios`，
> CLI 会自动用根目录的 `capacitor.config.json` 重新生成 `ios/App/App/capacitor.config.json`。
> 不装 Node.js 时直接手动修改上面两个 JSON 即可，效果完全相同。

`Info.plist` 已预先配置好以下内容（无需再改）：

- `NSAppTransportSecurity`：`NSAllowsArbitraryLoads`、`NSAllowsArbitraryLoadsInWebContent`、`NSAllowsLocalNetworking` 均为 `true`，允许 WKWebView 加载 `http://` 局域网地址；
- `NSLocalNetworkUsageDescription`：首次访问局域网时 iOS 会弹出“允许访问本地网络”的系统授权，请点“允许”。

## 三、用 Xcode 打开并运行

1. 解压本压缩包，得到 `r2s2r-studio-ios/` 目录。
2. 在 Mac 终端执行：

   ```bash
   open r2s2r-studio-ios/ios/App/App.xcodeproj
   ```

   也可以直接双击 `ios/App/App.xcodeproj`（或 `ios/App/App.xcodeproj/project.xcworkspace`）。
   - Capacitor 9 使用 Swift Package Manager，**没有 `.xcworkspace` 也不需要 CocoaPods**；Xcode 打开 `.xcodeproj` 时会自动解析本地包 `CapApp-SPM`。
3. 在 Xcode 左侧选择 **App** 工程 → TARGETS 下的 **App** → **Signing & Capabilities**：
   - 勾选 **Automatically manage signing**；
   - **Team** 选择你的 Apple ID / 开发者团队（Xcode → Settings → Accounts 可添加 Apple ID）；
   - 如果提示 Bundle ID 冲突，把 **Bundle Identifier** 改成唯一的标识（例如 `com.yourname.r2s2r.studio`）。
4. 用数据线连接 iPhone / iPad（首次需在手机上点“信任此电脑”；iOS 16+ 还需在 iPhone 的 设置 → 隐私与安全性 → 开发者模式 中打开开发者模式并重启）。
5. 在 Xcode 顶部工具栏选择你的设备，点击 **Run（⌘R）** 编译并安装到设备。
6. 首次打开 App 时，若弹出“允许访问本地网络”的权限请求，请点击“允许”；随后即可看到 R2S2R Studio 页面。

## 四、导出 `.ipa`（可选）

需要付费 Apple Developer 账号：

1. Xcode 顶部设备选择 **Any iOS Device (arm64)**；
2. 菜单 **Product → Archive**；
3. 在 Organizer 窗口中选择刚生成的 Archive → **Distribute App**：
   - **Ad Hoc**：导出 `.ipa` 给已注册 UDID 的设备安装；
   - **App Store Connect**：上传 TestFlight / App Store；
   - **Development**：开发调试用 `.ipa`。
4. 选择签名方式（自动签名即可），导出或上传。

> 免费 Apple ID（Personal Team）没有 Archive 分发权限，请直接用数据线 Run 到设备，或改用不依赖 Xcode 的 Web Clip 方案。

## 五、不装 Xcode 的替代方案

- 使用 `r2s2r-studio-{version}-ios-webclip.mobileconfig`：在文本编辑器里把 URL 改为你的后端地址后 AirDrop 到 iPhone / iPad 安装，即可以全屏独立 Web Clip 形式出现在主屏幕（详见 `iOS-使用说明.txt`）。
- 直接用 iPhone / iPad 的 Safari 打开后端地址 → 分享 → “添加到主屏幕”（PWA standalone）。

## 六、包内目录结构

```
r2s2r-studio-ios/
├── README-iOS编译说明.md        # 本文件
├── iOS-使用说明.txt             # Web Clip / 添加到主屏幕说明（备用安装方式）
├── capacitor.config.json        # 工程根配置（webDir=www，server.url=你的后端地址）
├── package.json / package-lock.json  # 可选：npm install 后使用 npx cap sync ios
├── www/                         # 预编译前端（兜底资源；与前端 frontend/dist 一致）
└── ios/
    ├── .gitignore
    └── App/
        ├── App.xcodeproj/       # 用 Xcode 打开此工程
        ├── App/                 # App 源码、Info.plist（已含 ATS）、capacitor.config.json、public/
        └── CapApp-SPM/          # Swift Package（capacitor-ios 已内置于 symlinks/）
```

## 七、常见问题

- **打开 Xcode 提示无法解析 Swift 包**：确认 `ios/App/CapApp-SPM/symlinks/capacitor-ios/Package.swift` 存在；若曾执行过 `npm install` / `npx cap sync`，CLI 可能把该目录恢复为指向 `node_modules` 的符号链接，此时请在工程根目录执行 `npm install` 或重新解压本压缩包。
- **App 白屏 / 显示无法打开页面**：多为 `server.url` 地址不可达（手机与电脑不在同一网络、后端未监听 `0.0.0.0`、防火墙拦截、端口写错）。先用 iPhone Safari 直接访问该地址验证。
- **提示“不受信任的开发者”**：iOS 设置 → 通用 → VPN与设备管理 → 信任你的开发者证书；个人免费证书 7 天后过期，重新在 Xcode Run 一次即可。
- **想更新前端页面**：使用 `server.url` 模式时页面由后端提供，更新后端的前端即可，无需重新编译 App；若想改为纯本地内置页面，可把 `www/` 替换为新的 `frontend/dist` 并同步到 `ios/App/App/public/`，再在 `capacitor.config.json` 中移除 `server.url`（此时需自行配置 API 基址）。
- **安全提示**：请在可信局域网内使用；不要把带 SSH 凭据操作能力的后端口暴露到公网。
""".format(version=VERSION, cap_version=DEFAULT_CAP_VERSION, app_id=APP_ID, app_name=APP_NAME)


def run(cmd: list[str], cwd: Path, timeout: int = 600) -> subprocess.CompletedProcess:
    print("$", " ".join(cmd), flush=True)
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        shell=(os.name == "nt"),
    )
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    return proc


def copy_tree_overwrite(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        target = dst / rel
        if p.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)


def remove_symlink_or_dir(path: Path) -> None:
    if path.is_symlink():
        try:
            path.unlink()
            return
        except OSError:
            os.rmdir(path)
            return
    if path.exists():
        shutil.rmtree(path)


def patch_info_plist(plist_path: Path) -> None:
    data = plistlib.loads(plist_path.read_bytes())
    data["NSAppTransportSecurity"] = {
        "NSAllowsArbitraryLoads": True,
        "NSAllowsArbitraryLoadsInWebContent": True,
        "NSAllowsLocalNetworking": True,
    }
    data["NSLocalNetworkUsageDescription"] = (
        "R2S2R Studio 需要访问本地网络，以连接您在局域网中运行的后端服务。"
    )
    plist_path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_XML, sort_keys=True))


def make_config(web_dir: str) -> dict:
    return {
        "appId": APP_ID,
        "appName": APP_NAME,
        "webDir": web_dir,
        "bundledWebRuntime": False,
        "server": {
            "url": PLACEHOLDER_URL,
            "cleartext": True,
            "allowNavigation": ["*"],
        },
        "ios": {
            "contentInset": "automatic",
            "allowsLinkPreview": False,
        },
    }


def zip_tree(src_root: Path, out_zip: Path, arc_root: str, exclude_dirs: set[str]) -> int:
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
            dirnames[:] = sorted(d for d in dirnames if d not in exclude_dirs)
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
                zi.external_attr = (0o100644 << 16)
                zi.create_system = 3
                zf.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                count += 1
    tmp.replace(out_zip)
    return count


def verify_project(project_root: Path, out_zip: Path) -> None:
    required = [
        project_root / "README-iOS编译说明.md",
        project_root / "capacitor.config.json",
        project_root / "www" / "index.html",
        project_root / "ios" / "App" / "App.xcodeproj" / "project.pbxproj",
        project_root / "ios" / "App" / "App" / "Info.plist",
        project_root / "ios" / "App" / "App" / "capacitor.config.json",
        project_root / "ios" / "App" / "App" / "public" / "index.html",
        project_root / "ios" / "App" / "CapApp-SPM" / "Package.swift",
        project_root / "ios" / "App" / "CapApp-SPM" / "symlinks" / "capacitor-ios" / "Package.swift",
    ]
    for p in required:
        if not p.exists():
            raise SystemExit(f"[error] missing required file in iOS project: {p}")
    if (project_root / "node_modules").exists():
        raise SystemExit("[error] node_modules still present in staging dir")

    cfg_root = json.loads((project_root / "capacitor.config.json").read_text(encoding="utf-8"))
    cfg_app = json.loads((project_root / "ios" / "App" / "App" / "capacitor.config.json").read_text(encoding="utf-8"))
    for cfg in (cfg_root, cfg_app):
        assert cfg["appId"] == APP_ID
        assert cfg["webDir"] == "www"
        assert cfg["server"]["url"] == PLACEHOLDER_URL
    info = plistlib.loads((project_root / "ios" / "App" / "App" / "Info.plist").read_bytes())
    ats = info.get("NSAppTransportSecurity", {})
    assert ats.get("NSAllowsArbitraryLoads") is True
    assert ats.get("NSAllowsArbitraryLoadsInWebContent") is True
    assert ats.get("NSAllowsLocalNetworking") is True
    assert info.get("NSLocalNetworkUsageDescription")

    # Make sure no local Windows user path leaked into the generated bundle.
    leaks: list[str] = []
    home_name = Path.home().name
    needles = ["C:/Users/", "C:\\Users\\", str(ROOT)]
    if len(home_name) >= 3:
        needles.append(home_name)
    for p in project_root.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".ttf", ".zip"):
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        lowered = text.lower()
        for needle in needles:
            if needle and needle.lower() in lowered:
                leaks.append(f"{p.relative_to(project_root)} contains local path/user token")
    if leaks:
        raise SystemExit("[error] local path leak(s) in iOS project:\n  " + "\n  ".join(leaks))

    # Validate the zip listing itself.
    with zipfile.ZipFile(out_zip) as zf:
        names = zf.namelist()
    assert any(n == f"{ZIP_ROOT}/ios/App/App.xcodeproj/project.pbxproj" for n in names)
    assert not any("node_modules" in n for n in names)
    assert not any("_ios_build" in n for n in names)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--capacitor-version", default=DEFAULT_CAP_VERSION)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--keep-build", action="store_true", help="keep dist-packages/_ios_build (without node_modules)")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    npx = shutil.which("npx.cmd") or shutil.which("npx")
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if not npx or not npm:
        raise SystemExit("[error] node/npm/npx not found on PATH")

    frontend_dist = ROOT / "frontend" / "dist"
    if not (frontend_dist / "index.html").is_file():
        raise SystemExit("[error] frontend/dist/index.html missing; run `cd frontend && npm run build` first")

    build_dir = out_dir / "_ios_build"
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)

    pkg_json = {
        "name": "r2s2r-studio-ios",
        "private": True,
        "version": args.version,
        "description": "R2S2R Studio iOS Capacitor shell",
        "dependencies": {
            "@capacitor/core": args.capacitor_version,
            "@capacitor/ios": args.capacitor_version,
        },
        "devDependencies": {
            "@capacitor/cli": args.capacitor_version,
        },
    }
    (build_dir / "package.json").write_text(json.dumps(pkg_json, indent=2) + "\n", encoding="utf-8")

    proc = run([npm, "install", "--no-audit", "--no-fund"], cwd=build_dir)
    if proc.returncode != 0:
        raise SystemExit("[error] npm install failed")

    # Absolute webDir for the initial `cap add ios` copy.
    (build_dir / "capacitor.config.json").write_text(
        json.dumps(make_config(frontend_dist.as_posix()), indent=2) + "\n", encoding="utf-8"
    )
    proc = run([npx, "cap", "add", "ios"], cwd=build_dir)
    if proc.returncode != 0:
        raise SystemExit("[error] npx cap add ios failed")

    ios_dir = build_dir / "ios"
    if not (ios_dir / "App" / "App.xcodeproj" / "project.pbxproj").is_file():
        raise SystemExit("[error] irregular Capacitor ios output; project.pbxproj missing")

    # Vendor @capacitor/ios so SPM works after node_modules is removed.
    link_path = ios_dir / "App" / "CapApp-SPM" / "symlinks" / "capacitor-ios"
    cap_ios_src = build_dir / "node_modules" / "@capacitor" / "ios"
    remove_symlink_or_dir(link_path)
    shutil.copytree(cap_ios_src, link_path)

    # Portable www/ layout + synced bundled copies.
    www_dir = build_dir / "www"
    copy_tree_overwrite(frontend_dist, www_dir)
    copy_tree_overwrite(frontend_dist, ios_dir / "App" / "App" / "public")

    portable_cfg = make_config("www")
    (build_dir / "capacitor.config.json").write_text(json.dumps(portable_cfg, indent=2) + "\n", encoding="utf-8")
    bundled_cfg = dict(portable_cfg)
    bundled_cfg["packageClassList"] = []
    (ios_dir / "App" / "App" / "capacitor.config.json").write_text(
        json.dumps(bundled_cfg, indent=2) + "\n", encoding="utf-8"
    )

    patch_info_plist(ios_dir / "App" / "App" / "Info.plist")

    readme = IOS_README.replace("Capacitor 9.2.1", f"Capacitor {args.capacitor_version}")
    (build_dir / "README-iOS编译说明.md").write_text(readme, encoding="utf-8", newline="\n")
    usage_txt = out_dir / "iOS-使用说明.txt"
    if usage_txt.is_file():
        shutil.copy2(usage_txt, build_dir / "iOS-使用说明.txt")

    # Strip node_modules before zipping.
    remove_symlink_or_dir(build_dir / "node_modules")

    out_zip = out_dir / f"r2s2r-studio-{args.version}-ios-capacitor-xcode.zip"
    exclude_dirs = {"node_modules", "Pods", "DerivedData", "xcuserdata", ".git", "__pycache__"}
    n_files = zip_tree(build_dir, out_zip, ZIP_ROOT, exclude_dirs)
    verify_project(build_dir, out_zip)
    print(f"[ok] wrote {out_zip} ({out_zip.stat().st_size / 1024 / 1024:.2f} MiB, {n_files} files)")

    if args.keep_build:
        print(f"[info] kept build directory: {build_dir}")
    else:
        shutil.rmtree(build_dir)
        print(f"[info] removed temporary build directory {build_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
