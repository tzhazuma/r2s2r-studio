# R2S2R Studio 打包脚本（packaging/）

本目录包含 R2S2R Studio 桌面端与 iOS 壳的可复现构建脚本。所有最终产物统一输出到仓库根目录的 `dist-packages/`（已加入 `.gitignore`，不入 git；发布时作为 GitHub Release 附件上传）。中间构建缓存放在 `build/`（同样已忽略）。

> 脚本只打包 Python 代码、预编译前端与依赖 wheel，不下载任何模型权重，也不包含任何个人密钥路径、服务器密码或内部凭据。

## 脚本一览

| 脚本 | 作用 | 产物（`dist-packages/`） |
| --- | --- | --- |
| `desktop_entry.py` | 桌面端统一入口（供 PyInstaller 使用，也可 `python packaging/desktop_entry.py` 直接源码运行） | — |
| `build_offline_packages.py` | 为 6 个 OS/架构下载 CPython 3.12 目标平台 wheel 并组装离线安装包 | `r2s2r-studio-1.0.0-{windows-x64,windows-arm64,macos-x64,macos-arm64}-offline.zip`、`r2s2r-studio-1.0.0-{linux-x64,linux-arm64}-offline.tar.gz` |
| `build_windows_native.py` | Windows x64 原生可执行版（PyInstaller onedir，隔离临时 venv + 自动冒烟测试） | `r2s2r-studio-1.0.0-windows-x64-native-exe.zip` |
| `build_linux_native.sh` | Linux x64 原生可执行版（WSL 内 PyInstaller onedir ELF + 自动冒烟测试） | `r2s2r-studio-1.0.0-linux-x64-native-elf.tar.gz` |
| `build_ios_webclip.py` | 生成 iOS Web Clip 描述文件（`.mobileconfig`）与使用说明 | `r2s2r-studio-1.0.0-ios-webclip.mobileconfig`、`iOS-使用说明.txt` |
| `build_ios_capacitor.py` | 生成 Capacitor 9 iOS Xcode 工程并打包（SPM、内置 `@capacitor/ios`、无 `node_modules`） | `r2s2r-studio-1.0.0-ios-capacitor-xcode.zip` |
| `build_manifest.py` | 汇总桌面 + iOS 交付物的大小 / SHA256 / 架构 / 说明 | `MANIFEST_DESKTOP_IOS.json` |
| `verify_offline_linux.sh` | 在 WSL/Linux 用真实 CPython 3.12 端到端验证 Linux x64 离线包（离线安装 + HTTP + pytest） | —（验证脚本） |
| `build_all.sh` | 串联执行上述所有构建步骤 | 全部 |

## 前置条件

- **Node.js 20+ / npm**：前端构建（`npm run build`）与 `npx cap add ios` 需要；仅重建离线包/WebClip 时不需要。
- **Python 3.10+ 且带 pip、可访问 PyPI**：用于下载目标平台的离线 wheel（仅下载 Python 依赖 wheel，不下载模型）。
- **Windows 原生 exe**：在 Windows 上运行 `build_windows_native.py`，脚本会在 `%TEMP%/r2s2r_win_build_venv` 创建隔离的构建 venv 并安装 `pyinstaller` 与 `backend/requirements.txt`。
- **Linux 原生 ELF**：在 Linux 或 Windows 的 WSL 中运行 `build_linux_native.sh`；脚本把源码复制到 WSL 原生文件系统（默认 `/tmp/r2s2r_linux_build`）并用隔离 venv `/tmp/r2s2r_linux_build_venv` 构建，最后回写 `dist-packages/`。
- **iOS Xcode 工程**：`npx cap add ios` 在 Windows / macOS / Linux 上均可生成工程；真机编译与导出 `.ipa` 需要 macOS + Xcode 16+（Capacitor 9 最低 iOS 16）。

## 快速开始

```bash
# 1) 前端类型检查 + 生产构建（修改 frontend/src 后必须执行）
cd frontend && npm run build && cd ..

# 2) 后端测试（8/8）
cd backend && .venv/Scripts/python.exe -m pytest tests -q && cd ..   # Windows
# cd backend && .venv/bin/python -m pytest tests -q && cd ..          # macOS / Linux

# 3) 一键全量构建（Python 解释器按需指定）
PYTHON=python bash packaging/build_all.sh
# Windows Git Bash 示例：
# PYTHON="/c/Program Files/Python314/python.exe" bash packaging/build_all.sh
```

也可以分步执行：

```bash
python packaging/build_offline_packages.py            # 6 个离线安装包
python packaging/build_ios_webclip.py                 # mobileconfig + 使用说明
python packaging/build_ios_capacitor.py               # iOS Capacitor Xcode 工程 zip
python packaging/build_windows_native.py              # Windows x64 原生 exe（仅 Windows）
# 以下在 WSL 中执行（Windows 下）：
MSYS_NO_PATHCONV=1 wsl bash -lc 'bash /mnt/c/<repo>/packaging/build_linux_native.sh'
bash packaging/build_linux_native.sh                  # Linux 本机
python packaging/build_manifest.py                    # 生成 MANIFEST
```

常用可选参数：

- `build_offline_packages.py --only windows-x64,linux-x64`：只重建指定目标；`--skip-download` 复用 `build/offline/wheels/<target>` 缓存；`--pip-python <python>` 指定执行 `pip download` 的解释器。
- `build_ios_capacitor.py --keep-build`：保留 `dist-packages/_ios_build`（不含 `node_modules`）用于检查；默认在成功生成 zip 后删除临时目录。
- `build_windows_native.py --skip-smoke`：跳过自动冒烟测试（默认会启动 18765 端口验证后清理）。
- `build_all.sh` 支持 `--skip-offline`、`--skip-ios-cap`、`--skip-windows`、`--skip-linux`、`--skip-frontend`。

## 离线安装包（6 个 OS/架构）

每个包内容一致（后端源码 + `backend/app/data/*.json` + 预编译 `frontend/dist` + 中文 `README-安装说明.md`），区别在于：

- `wheels/` 内为**目标平台**的 CPython 3.12 二进制 wheel（`--python-version 312 --implementation cp --abi cp312`），平台标签如下：

| 目标 | pip `--platform` 参数 | 包格式 |
| --- | --- | --- |
| `windows-x64` | `win_amd64` | zip |
| `windows-arm64` | `win_arm64` | zip |
| `macos-x64` | `macosx_10_9_x86_64`、`macosx_10_9_universal2`、`macosx_11_0_x86_64` | zip |
| `macos-arm64` | `macosx_11_0_arm64`、`macosx_11_0_universal2` | zip |
| `linux-x64` | `manylinux2014_x86_64`、`manylinux_2_17_x86_64`、`manylinux_2_28_x86_64` | tar.gz |
| `linux-arm64` | `manylinux2014_aarch64`、`manylinux_2_17_aarch64`、`manylinux_2_28_aarch64` | tar.gz |

- 一键脚本：Windows 为 `r2s2r-studio-1.0.0-<target>-install.bat`；macOS/Linux 为 `install.sh`（0755）、`R2S2R-Studio.command`（macOS 双击，0755）、`r2s2r-studio.desktop`（Linux 菜单快捷方式模板，0755）。
- 默认监听 `127.0.0.1:8765`，运行时数据目录 `%USERPROFILE%\.r2s2r-studio` / `$HOME/.r2s2r-studio`；支持 `R2S2R_HOST=0.0.0.0` 供局域网手机/原生壳访问。

### 实现要点（踩坑记录）

1. **`pip download --platform` 不做目标平台环境的 marker 求值**：在 Windows 上为 Linux/macOS 下载时，`uvicorn[standard]` 的 `uvloop`（marker 为 `sys_platform != "win32"`）会被漏掉。脚本对非 Windows 目标显式追加 `uvloop>=0.15.1` 并强制校验其存在，然后用 `pip download --no-index --find-links wheels ...` 重新离线解析一遍，确保 wheelhouse 自洽。
2. **wheel 平台校验**：脚本解析每个 wheel 文件名的 `python-abi-platform` 标签，拒绝任何混入的异平台二进制 wheel（只允许 `any` 或目标平台标签）以及非 CPython 3.12 兼容的 wheel（`py3`、`cp312`、`cp3x-abi3`）。
3. **权限与确定性**：zip 通过 `ZipInfo.external_attr` 写入 Unix 权限（`install.sh`/`.command`/`.desktop`/`.bat` 为 0755，其余 0644）并使用固定时间戳；tar.gz 使用 GNU `tar --sort=name --owner=0 --group=0 --mtime` + `gzip -n`，保留可执行位。

## Windows x64 原生可执行版

- PyInstaller `--onedir`，入口 `packaging/desktop_entry.py`；`desktop_entry.py` 在导入 `app.main` 前设置：
  - `R2S2R_RUNTIME_DIR` 默认 `~/.r2s2r-studio`（可用环境变量覆盖）；
  - `R2S2R_FRONTEND_DIST` 指向打包内的 `_internal/frontend/dist`；
  - `R2S2R_CORS_ORIGINS=*`。
- 打包参数：`--paths backend`、`--add-data backend/app/data;app/data`、`--add-data frontend/dist;frontend/dist`、`--collect-submodules uvicorn/app/paramiko`、`--hidden-import multipart/python_multipart`；启动时读取 `R2S2R_PORT`（默认 8765）、`R2S2R_HOST`、`R2S2R_NO_BROWSER`。
- 构建完成后脚本自动：用测试端口 `18765` 启动 exe → 校验 `/api/health`、`/`（HTML + 静态资源）、`/api/evolution/summary`、`/api/latency/simulate`、`/api/benchmarks`（种子数据）、`/api/serve-info`、CORS `*` → `taskkill /T /F` 终止并确认端口释放 → 打包 `r2s2r-studio-1.0.0-windows-x64-native-exe.zip`（含 `r2s2r-studio.exe`、`_internal/`、`启动 R2S2R Studio.bat`、中文 README）。
- 采用 onedir，因此不单独提供裸 `.exe`（避免用户漏拷 `_internal/` 导致无法运行）。

## Linux x64 原生可执行版

- 在 WSL（或 Linux）中由 `build_linux_native.sh` 生成 onedir ELF：`r2s2r-studio` + `_internal/` + `start.sh` + `README-安装说明.md`，输出 `r2s2r-studio-1.0.0-linux-x64-native-elf.tar.gz`。
- 构建脚本自动用测试端口 `18766` 启动 ELF 并校验同样的接口集合（脚本内 HTTP 探测显式绕过 `http_proxy`，避免 WSL 代理环境干扰 127.0.0.1 访问），随后终止并确认端口释放。
- 兼容性：ELF 动态链接构建环境的 glibc（WSL 环境下为 glibc 2.44），较旧发行版请使用 `linux-x64-offline.tar.gz` 离线 wheel 包；包内 README 会写入构建环境的 glibc 版本。

## iOS 壳

### 1. Web Clip 配置描述文件

- `build_ios_webclip.py` 用 `plistlib` 生成 XML plist：顶层 `PayloadType=Configuration`、`PayloadVersion=1`，`PayloadContent` 含单个 `com.apple.webClip.managed` 字典（`Label`、`URL`、`Icon`（base64 PNG，来自 `frontend/public/icon-512.png`）、`IsRemovable=true`、`FullScreen=true` 等），UUID 由固定命名空间派生。
- 占位 URL 为 `http://192.168.1.100:8765`；用户用文本编辑器改成自己的服务器地址后 AirDrop 安装。`iOS-使用说明.txt` 同时给出 Safari“添加到主屏幕”方式。
- 生成后用 `plistlib.loads` 反向校验字段与 PNG 前缀；若系统有 `plutil` 还会额外执行 `plutil -lint`。

### 2. Capacitor iOS Xcode 工程

- `build_ios_capacitor.py` 在 `dist-packages/_ios_build/` 中 `npm install @capacitor/{core,ios,cli}@9.2.1`，以绝对 `webDir` 执行 `npx cap add ios`，随后：
  - 把 `node_modules/@capacitor/ios` 复制到 `ios/App/CapApp-SPM/symlinks/capacitor-ios`（替代符号链接），使工程在**删除 `node_modules` 后仍可通过 Swift Package Manager 离线解析依赖**（Capacitor 9 无需 CocoaPods）；
  - 将根目录 `capacitor.config.json` 与 `ios/App/App/capacitor.config.json` 改为可移植的 `webDir: "www"`，`server.url` 保持占位 `http://192.168.1.100:8765`、`cleartext: true`；
  - 同步 `www/` 与 `ios/App/App/public/`；
  - 给 `Info.plist` 写入 `NSAppTransportSecurity`（`NSAllowsArbitraryLoads`、`NSAllowsArbitraryLoadsInWebContent`、`NSAllowsLocalNetworking`）与 `NSLocalNetworkUsageDescription`；
  - 写入中文《README-iOS编译说明.md》，删除 `node_modules` 后压缩（固定时间戳），并校验无 `node_modules`、无本地路径泄漏、关键文件齐全，默认删除临时 `_ios_build/`。
- 工程使用 `server.url` 模式：WebView 直接从局域网后端加载页面，REST/WebSocket 与页面同源，无跨域问题；在 Mac 上打开 `ios/App/App.xcodeproj`，按 README 修改 `server.url`、配置签名后即可编译，付费开发者账号可通过 Product → Archive 导出 `.ipa`。

## 验证清单

- 后端 `pytest`：8 passed。
- 前端 `npm run build`（含 `tsc --noEmit`）：通过。
- 6 个离线包：每个 wheelhouse 通过平台标签校验 + `--no-index` 离线重解析（Windows 35 个 wheel；非 Windows 36 个 wheel，含 `uvloop`）。
- Linux x64 离线包：`packaging/verify_offline_linux.sh` 在 WSL 用 CPython 3.12 真实离线安装、启动、HTTP 校验、`pytest` 8 passed、进程停止与端口释放全部通过。
- Windows x64 原生 exe：PyInstaller 构建 + 18765 端口冒烟测试通过。
- Linux x64 原生 ELF：WSL PyInstaller 构建 + 18766 端口冒烟测试通过。
- iOS：`.mobileconfig` 通过 `plistlib.loads` 校验；Capacitor 工程 zip 通过结构 / 配置 / Info.plist / 无 node_modules / 无路径泄漏检查。

## 发布

`dist-packages/` 不提交到 git。发布时可直接把其中的安装包、`r2s2r-studio-1.0.0-ios-webclip.mobileconfig`、`iOS-使用说明.txt` 与 `MANIFEST_DESKTOP_IOS.json` 作为 GitHub Release 附件上传。
