# R2S2R Studio — Real2Sim2Real 远程实验与推理优化工作台

> **GitHub 仓库**：https://github.com/tzhazuma/r2s2r-studio ｜ **最新完整平台多平台安装包（Release v1.1.0）**：https://github.com/tzhazuma/r2s2r-studio/releases/tag/v1.1.0

R2S2R Studio 是一个面向机器人 Real2Sim2Real（Real2Sim → 仿真自进化 → Sim2Real）流程的**工程化、多平台、可配置远程 SSH 实验工作台**。它把分散在多台 GPU 服务器上的主机管理、大模型推理引擎基准下发、物理规则契约验证、RSI 自进化结果可视化与延迟/摩擦模拟整合到一个干净的客户端-服务端应用里。

## 界面预览（桌面 / 平板 / 手机实测截图）

| 桌面端（1440×900） | 规划契约工作台 | 移动端（390×844 PWA） |
|---|---|---|
| ![桌面总览](docs/screenshots/01_overview_desktop.png) | ![契约工作台](docs/screenshots/05_planner_contract_desktop.png) | ![手机端](docs/screenshots/08_mobile_overview.png) |

更多实测截图见 [`docs/screenshots/`](docs/screenshots/)（含 149→148 自动故障回退真实日志截图 `03_job_failover_149_to_148.png`、平板 834×1112 布局 `07_tablet_overview.png`）。

## 核心功能

1. **SSH 主机配置与远程运行**
   - 支持三种认证：`私钥文件`（可带 passphrase）、`密码`、`SSH Agent`。
   - **密码绝不写入磁盘**：密码只保存在后端进程内存字典中，重启即失效；写入 `hosts.json` 的只有非敏感配置（地址、端口、用户名、密钥路径、备用节点列表）。前端与 API 返回值均不回传密码字段，提供一键“清除内存密码”。
   - 一键连接测试返回：RTT 延迟、主机名、GPU 型号/总显存/已用/空闲/利用率、内存可用量、工作盘剩余空间。
2. **故障自动回退（如 149 不可达自动用 148）**
   - 每台主机可配置有序 `fallback_ids` 列表；下发任务开启“自动回退”后，App 依次尝试主目标及备用节点的 SSH 连接（含超时和抖动重试），全部失败才报错；切换过程实时写入任务日志并在前端显示“已自动回退”徽标。
3. **多引擎大模型推理基准下发与对比**
   - 支持三类引擎的远程启动、健康检查、流式压测、4 路并发压测、同口径 DSL 修复准确率评测：
     - **llama.cpp**：`-ngl`、`-ncmoe`（前 N 层专家在 CPU）、`-cmoe`（全部专家在 CPU）、`-nkvo`（KV 在 CPU）、`--split-mode`、KV q8_0 量化等；
     - **vLLM**：`--tensor-parallel-size`、`--gpu-memory-utilization`、`--cpu-offload-gb`（CPU 权重卸载）、`--kv-cache-dtype`（FP8 KV）、`--enforce-eager` / CUDA Graph 对比；
     - **Basalt**：Blackwell NVFP4 MoE 引擎的 `--kv`（fp16/int8/nvfp4）、`--ple-io`（PLE n-gram 表放磁盘还是内存）、多卡 `--gpu` / `--gpu-mode`、`lib_dir` 自定义 CUDA/cuBLAS 用户态动态库目录（支持冒号分隔多路径）等；三类预置均支持 `lib_dir` 注入并采用与论文一致的 `tol=0.5` 语义容差判分（`repair_sem_acc` 自动入库语义正确率而非严格字符串比对）。
   - 基准脚本由后端生成并通过 **SFTP 上传**到远程 `/tmp`，以独立进程组启动与清理（绝不触碰其他用户进程），缓存目录可指向内存盘；内置**修复测试时间预算护栏**，防止慢速 CPU 卸载模型长时间拖住任务。
   - 实时日志通过 **WebSocket 流式推送**（断线自动降级为轮询），结果自动写入 **SQLite 对比库**，支持柱状图对比与 CSV 导出。后端启动时会幂等刷新内置种子基准（`source="preset"` 的先清后插，绝不触碰用户运行或手动导入的记录）。
   - 另支持直接下发只读巡检（`gpu_survey`）、带确认勾选的自定义远程命令、自定义 Python 脚本远程执行。
4. **原子 DSL 与物理规则契约工作台**
   - 无需 SSH 即可本地使用：内置交接臂错误、左侧物体默认臂错误、超包络坐标截断、原本正确零损伤等场景。
   - 展示修复前后 DSL、文法 AST 合法性、持物手链一致性、坐标包络检查，以及可选 GT 语义判分（容差 `tol=0.5`，GT 绝不参与契约修复）。
   - 可配置任意 OpenAI 兼容端点（`base_url`、`model`、`api_key`）直接调用远程 Basalt / vLLM / llama.cpp 服务生成规划并验证契约效果。
5. **RSI 自进化看板与延迟/摩擦交互模拟**
   - 预置项目真实实验摘要：5 个模型基座 R1 对照、跨家族规则契约零重搜迁移（45 格非退化矩阵累计 2,449 胜 0 负）、反事实最小对因果敏感度。
   - 延迟前推模拟器基于真实 128 种子 MuJoCo 曲线插值与 StressBench 摩擦趋势，滑块实时预览四种执行策略 SR 变化。

## 实测推理基准摘要（均已入库为默认种子数据）

以下数字来自本工作台及配套基准脚本在真实服务器上的测量（单请求为流式解码吞吐；精度为 DSL 故障归因修复集规范化后的语义正确率，不同样本量已在括号注明）：

| 模型 / 引擎 / 节点 | 放置策略 | 单请求解码 | 4 并发聚合 | 显存增量 | 语义修复率 |
| --- | --- | --- | --- | --- | --- |
| Qwen4-35B-A3B Q4_K_M · llama.cpp · 桌面 32GB | `-cmoe` 专家全 CPU | 9.67 tok/s | — | 3.47 GB | 90.9% (n=11) |
| 同上 | `-ncmoe 12`（12 层专家在 CPU） | 102.80 tok/s | — | 16.92 GB | 90.9% (n=11) |
| 同上 | `-ncmoe 0` 全专家上 GPU | 207.33 tok/s（App 下发 212.16） | App 下发 477.07 tok/s | ~22.0 GB | 81.8% (n=11) / App 4题 100% |
| Qwen4-35B-A3B NVFP4 · Basalt · 桌面 32GB | PLE 驻 RAM / KV int8 | 794.86 tok/s（App 下发 836.21） | 1,134.3（App 下发 1,096.2） | 21.09 GB | 50.0% (n=12 官方验证器) / App 4题 75% |
| Qwen4-35B-A3B NVFP4 · Basalt | PLE 驻 RAM / KV NVFP4 | 694.68 tok/s | 1,254.4 tok/s | 21.07 GB | 50.0% (n=12) |
| Qwen3.8-27B Q4_K_XL · llama.cpp · 149 独占单卡 | 全层 GPU + KV GPU | 74.22 tok/s | 173.01 tok/s | 17.60 GB | 83.3% (n=12) |
| 同上 | 全层 GPU + KV CPU (`-nkvo`) | 19.16 tok/s | 21.48 tok/s | 16.52 GB | 75.0% (n=12) |
| 同上 · 148 共享双卡层切分 | 全层 GPU + KV GPU | 32.99 tok/s | 52.18 tok/s（2 路并发） | 18.44 GB | 见库内记录 |
| Qwen3.5-4B BF16 · vLLM 0.36 纯 GPU 全驻留 | BF16 KV + CUDA Graph | 162.82 tok/s | 566.39 tok/s（8 并发 990.59） | 25.83 GB | 62.5% (n=8，裸基座零样本) |
| Qwen3.5-9B BF16 · vLLM 0.36 纯 GPU 全驻留 | BF16 KV + CUDA Graph | 93.88 tok/s | 342.89 tok/s（8 并发 661.05） | ~27.7 GB | 62.5% (n=8，裸基座零样本) |
| Qwen3.8-27B FP8 · vLLM 0.36 UVA 卸载 | `--cpu-offload-gb 8`（权重 CPU 内存 UVA 直读） | 2.56 tok/s | 9.98 tok/s（8 并发 9.82） | 28.10 GB | 75.0% (n=8) |

关键工程结论：MoE 文件体积不等于专家驻卡显存（全专家上卡仅增约 22GB，提速 21 倍）；KV cache 放 CPU 会损失 3.9–8.1 倍吞吐；Basalt NVFP4 吞吐极高但对精确坐标纠错有精度损失，适合文本候选生成，坐标精确纠错推荐 Q4_K_M + 规则约束。此外在 SGLang 混合线性注意力 FP8 上观察到确定性重复退化（换 FP8 GEMM/卸载/模板开关均复现），提醒我们任何引擎接入前都必须先过语义健康闸，单看 tok/s 会被坏模型误导。

## 多平台适配方案

| 平台 | 运行方式 |
|---|---|
| Windows / macOS / Linux 桌面 | 方式一：浏览器直接访问（推荐）；方式二：`./start_studio.sh` 或 `start_studio.bat` 一键启动本地服务并自动开浏览器；方式三：Docker 单容器 |
| Android / iOS 手机与平板 | 响应式 Web（≤720px 切换底部标签栏、触控按钮 ≥44px、无横向滚动）+ PWA 添加到主屏幕（standalone 全屏）；原生壳可用根目录 `capacitor.config.json` 打包 |
| 任意服务器 / NAS / 云端 | `docker compose up -d --build`，映射 8765 端口和 `~/.ssh`（只读挂载私钥） |

PWA 已内置 `manifest.webmanifest`、`sw.js`、SVG 与 192/512 PNG 图标，生产构建下自动注册 Service Worker，静态外壳支持离线缓存（API 与实时任务仍走在线请求）。

## 平台新定位：从推理评测工具升级为完整 R2S2R 自进化平台

除原有 SSH 远程运行与多引擎推理优化模块外，当前版本新增四个核心工作台（侧栏顶部前四位：建模工坊、自进化仿真、Agent 助手、真机部署）：

1. **建模工坊（Real2Sim 自动建模）**
   - 上传多张照片或实拍视频（内置静态 ffmpeg 抽帧，无需系统安装 ffmpeg），自动检测 ArUco 标定板做单应/外参标定；无标定板时回退到带物理尺寸过滤的桌面平面颜色块检测与多帧聚类。
   - 自动生成经过 MuJoCo 实际加载校验的自包含 MJCF 场景（网格随包内嵌）与兼容 Isaac Sim 的 USDA 场景文件，并渲染透视、俯视和实拍检测叠加预览图。
   - 支持原生 Canvas 3D 交互查看器（鼠标拖拽旋转、滚轮缩放）、物体坐标表直接修改/增删、纯自然语言描述布局建模，以及一键下载完整场景 zip。
   - 支持将已下载场景再导入或直接使用建模得到的场景进入物理训练。诚实提示：纯 OpenCV 色块初检在手部入镜或杂物很多的画面上可能有少量误检，可在参数表逐个删改或用 Agent 对话修正。
2. **自进化仿真（MuJoCo 物理 RSI）**
   - 默认基于真实双臂 PiPER MuJoCo 物理模型（16 执行器）做参数化物理技能进化，也支持 MLP 策略权重进化模式；自然语言填写任务目标即可启动。
   - 训练协议严谨：固定训练种子池（默认 10 种子）保证候选同条件比较，冠军在独立训练选择池（900000 段种子）锦标赛产生，heldout（700000 段）绝不参与选模型。
   - 实时画面为后端 MuJoCo 离屏渲染的 MJPEG 流（支持透视/俯视、基线/进化后最佳/左右分屏对比），下方实时绘制训练池与隔离验证集成功率双折线曲线。
3. **Agent 助手（后端工具调用智能体）**
   - 内置 10 个平台工具，优先使用原生 OpenAI function calling，不支持 tools 参数的本地端点自动回退到 JSON 工具协议。
   - 支持外部 API 或本地/服务器 OpenAI 端点（llama.cpp / vLLM / Basalt 等），例如桌面本地 Muse 服务地址 `http://<工作站IP>:18010/v1`。
   - 自然语言即可修改场景、修改模型参数（支持增量如 `grasp_z_delta`）、改默认训练配置、启动训练、切实时画面、生成部署包和回传反馈再进化。
   - 密钥安全：`api_key` 与自定义请求头仅保存在后端进程内存，绝不落盘。若使用 OpenCode Go API，可在界面“自定义请求头”填 `{"x-opencode-session": "..."}`，或通过环境变量提供：`OPENCODE_API_KEY` 和 `OPENCODE_SESSION`（推荐用环境变量方式避免任何手写）。本地局域网端点直连绕过系统代理。
   - 环境变量 `R2S2R_LOCAL_LLM_BASE_URL` 可指定内置“本地 OpenAI 兼容端点”默认地址。
4. **真机部署与反馈再进化**
   - 从训练好的模型生成完整部署 zip（含力安全壳、超时保护、默认 `--dry-run` 的 `controller_runtime.py` 与反馈采集脚本）。
   - 支持真实 SSH 只读预检、未确认门禁拦截（HTTP 400）、强制 Dry-Run 下发与精确进程急停。**真机实际运动必须到现场确认急停/围栏后由人员显式开启 `--execute`，平台默认绝不下发运动指令。**
   - 真机反馈（JSON/JSONL 或手动表单）自动汇总失败模式并映射为下一轮仿真 RSI 训练的参数先验和采样难度调整，完成闭环。

### 源码运行启用完整仿真与建模功能

核心工作台默认轻量运行；要启用本地自动建模、MuJoCo 物理仿真与实时渲染，请额外安装仿真扩展依赖（Release 的离线包与原生包已内嵌相应组件）：

```bash
cd backend
pip install -r requirements.txt -r requirements-sim.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

## 多平台安装包与移动端壳下载（Release v1.1.0）

前往 **https://github.com/tzhazuma/r2s2r-studio/releases/tag/v1.1.0** 下载对应平台的安装包（各包均带 SHA256 校验清单）：

| 目标设备 | 推荐下载包 | 说明 |
| --- | --- | --- |
| Windows x64（不想装 Python） | `r2s2r-studio-1.1.0-windows-x64-native-exe.zip` | PyInstaller 原生可执行版，解压双击 bat 即运行（已内嵌 MuJoCo/GLFW 渲染与建模依赖） |
| Windows x64 / ARM64 | `...-windows-x64-offline.zip` / `...-windows-arm64-offline.zip` | 需 Python 3.12，离线安装依赖；arm64 因上游 `glfw` 无轮子仅附核心包，仿真扩展可联网补装 |
| macOS Intel / Apple Silicon | `...-macos-x64-offline.zip` / `...-macos-arm64-offline.zip` | 解压运行包内 `install.sh` 或双击 `.command` |
| Linux x64（不想装 Python） | `...-linux-x64-native-elf.tar.gz` | 原生 ELF 可执行包（依赖较新 glibc，老系统请选下方离线包） |
| Linux x64 / ARM64 | `...-linux-x64-offline.tar.gz` / `...-linux-arm64-offline.tar.gz` | 离线安装包，含目标架构原生依赖与仿真扩展 wheel |
| Android（全架构通用） | `R2S2R-Studio-Android-universal.apk` | 原生 WebView 壳，`com.r2s2r.studio`，自签名调试证书（v2/v3 验签通过）。允许“安装未知来源应用”后安装，首次启动填后端 `http://<服务器IP>:8765` |
| HarmonyOS NEXT | `R2S2R-Studio-HarmonyOS-signed.hap` 或未签名版 | 已签包仅限调试 profile 白名单 UDID 设备（包名 `com.example.myapplication`）；其它设备请下载壳源码 zip 在 DevEco Studio 自动签名 |
| iOS / iPadOS | `r2s2r-studio-1.1.0-ios-capacitor-xcode.zip` 或 `.mobileconfig` | Apple 要求 macOS+Xcode 才能编译 ipa：工程拷到 Mac 打开可直接 Archive；或将 `.mobileconfig` 改好 URL 后 AirDrop 安装全屏 WebClip；也可直接 Safari 添加主屏（PWA） |

移动端壳源码位于仓库 `mobile-shells/`（含一键构建脚本，不含任何签名私钥与密码）。

## Muse 模型实测结论与默认推理推荐配置

本轮对 Muse-Glimmer-1.5-30B（稠密 29.6B）与 Mistral-5-Nano（NemoChonk-Nano，95B-A7B）做了统一四档难度任务实测（与 Qwen4 同口径的 12 题官方验证器修复评测）：

- **默认首选实时规划配置**：Muse-30B + **Basalt NVFP4（KV int8 或 fp16）+ `reasoning_effort=low`**——简单/中等/跨臂交接三档规划 **100%/100%/100%**，单题平均 **0.19–0.32s**，解码 **273–307 tok/s**，TTFT 0.046s，修复 JSON 100%、单题仅约 0.65s。
- **高精度坐标纠错备选**：Muse-30B GGUF Q4_K_XL + llama.cpp **KV fp16 + effort low**（修复语义最高 **66.7%**，规划三档仍 100%，解码约 91 tok/s）。
- **Nano 使用铁律**：Mistral-5-Nano 在 Basalt 上必须开 `reasoning_effort=none`（关思考）：规划全 100%、修复 **58.3%（7/12）**、单题约 2.6s；开启 low 思考预热超时 >240s 不可用；GGUF 架构为专用 `nemochonk`，标准 llama.cpp 不支持。
- **反面教材**：Muse 默认 `xhigh` 思考档有 **58.3% 回复在思考阶段耗尽 token 上限截断**，JSON 率跌到 41.7%、交接正确率跌到 62.5%，已明确不选作默认。
- App 推理预置（`llamacpp_bench`、`basalt_bench`）已支持 `reasoning_effort` 参数（`none/low/medium/high/xhigh`），可在“推理基准优化”页直接下发复测；内置种子基准库已包含上述 6 条 Muse/Nano 实测记录（共 32 条种子）。

## 快速开始（源码运行）

### Windows

双击根目录 `start_studio.bat`，或在 PowerShell 中执行：

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ..\frontend
npm install
npm run build
cd ..\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8765
```

浏览器打开 `http://127.0.0.1:8765`。前端开发热更新调试可用 `cd frontend && npm run dev`（Vite 已配置代理到 `127.0.0.1:8765`）。

### macOS / Linux

```bash
chmod +x start_studio.sh
./start_studio.sh
```

### Docker（推荐部署到远程服务器）

```bash
docker compose up -d --build
# 浏览器访问 http://<服务器IP>:8765
```

Docker 镜像内部使用 Linux 容器；如果 App 要 SSH 到远端 GPU 服务器，`ssh` 客户端在容器内通过 paramiko 纯 Python 实现，无需在宿主机装额外工具，只需把私钥目录以只读方式挂载到容器 `/root/.ssh`（`docker-compose.yml` 已配置）。

## 手机/平板原生壳打包（可选）

已提供 `capacitor.config.json`（`webDir: frontend/dist`）。需要上架或离线壳时：

```bash
npm install -D @capacitor/cli
npm install @capacitor/core @capacitor/android @capacitor/ios
npx cap init "R2S2R Studio" org.r2s2r.studio --web-dir frontend/dist
npx cap add android   # 或 ios
npx cap sync
npx cap open android
```

原生壳内建议把后端服务部署在局域网服务器或云上，通过 `VITE_API_BASE` / 反向代理指向后端地址（默认同源相对路径 `/api` 在 App 部署同源托管时无需任何额外配置）。

## API 概览

- `GET/POST /api/hosts`、`PUT/DELETE /api/hosts/{id}`、`POST /api/hosts/{id}/test`、`POST /api/hosts/test-all`
- `POST /api/jobs/preview`（生成命令预览与参数安全校验）
- `POST /api/jobs`、`GET /api/jobs`、`GET /api/jobs/{id}`、`POST /api/jobs/{id}/cancel`、`GET /api/jobs/{id}/logs.txt`
- `WS /api/jobs/{id}/ws`（实时日志与状态推送）
- `GET /api/benchmarks`、`POST /api/benchmarks/import`、`GET /api/benchmarks/export.csv`
- `GET /api/planner/scenarios`、`POST /api/planner/run`
- `GET /api/evolution/summary`、`POST /api/latency/simulate`

## 测试与质量验证

后端单元测试（不依赖外部网络，覆盖契约修复、密码不落盘、149→148 回退逻辑 mock、接口参数安全校验）：

```bash
cd backend
.venv/bin/python -m pytest -q tests/    # Windows: .venv\Scripts\python.exe -m pytest -q tests\
```

端到端 UI 自动化测试（Playwright 驱动本机 Edge，验证真实 SSH 连接、149 故障自动回退 148、契约工作台和桌面/平板/手机三端截图与零横向溢出）：

```bash
pip install playwright
python scripts/e2e_ui_test.py --base-url http://127.0.0.1:8765 --key-path /path/to/key --ssh148-host <148_IP>
```

## 安全设计

- 所有远程 Python 基准脚本通过 SFTP 写入固定路径，用参数列表（`subprocess.Popen` list，非 `shell=True`）启动子进程，额外参数经过白名单字符校验（拒绝 `; | & ` $` 等 shell 元字符）。
- 自定义 `remote_command` 必须显式勾选确认（`confirm=true`）才执行；取消任务只对本任务记录的远程 PID 及其直接子进程发信号，并用独立进程组隔离服务子进程，保护多人共享机器上的其他作业。
- 生产环境暴露到非可信网络时，请在前面加反向代理鉴权（如 nginx basic auth / SSO），因为默认本机部署模式未开启用户登录。

> CI 配置说明：仓库内 GitHub Actions 流水线文件位于 `ci/github-actions.yml`（后端 pytest + 前端构建）。如需在 GitHub 自动启用，执行 `mkdir -p .github/workflows && mv ci/github-actions.yml .github/workflows/ci.yml` 后提交即可（放置于此是为了兼容未授予 `workflow` scope 的 gh token 推送）。


## 模型、分层结构与作用域 LLM 可选配置（v1.2）

平台新增统一配置中心 `GET/PUT /api/model-config` 与预设接口 `POST /api/model-config/preset`：

- **建模模型/算法可选（建模工坊页下拉框）**：`cv_color` 经典视觉基线（默认）、`cv_motion` 运动前景融合 + 色块、`llm_scene` LLM 语义增强建模（纯文字或图像均可）、`vlm_assisted` 视觉多模态辅助建模（VLM 支持视觉时发送关键帧识别 bbox；非视觉模型或超时自动降级为 CV + LLM 文本精修，并如实标注 `effective_engine` 与回退原因）；另可选标定方式（ArUco / 固定平面）与几何先验（自动 / 长方体 / 圆柱体，直接写入 MJCF）。
- **自适应训练模型与分层结构可选（自进化仿真页下拉框）**：
  - 策略模型：`skill_fsm` 可解释 8 技能参数状态机（默认）、`mlp_16`（27→16→5，533 权重 ES）、`mlp_32`（27→32→5，1061 权重 ES）。
  - 分层结构：`flat` 单层端到端、`two_level` 两层子目标意图 + 物理/超网络解码（**默认推荐**，中性初值严格等于基线）、`three_level` 三层语言阶段 Token → 子目标原型解码 → 底层控制。
  - 可选开启 `training_llm_enabled`（训练开始时由训练 LLM 生成初始参数先验，超时自动回退基线；实测 148 Qwen3.5-4B 0.54s 返回合法 JSON 先验）。
- **默认配置**：一键预设 `balanced_default`（默认平衡）、`deep_llm`（三层 + LLM 深度参与）、`fast_pure`（极速纯算法零 LLM）。
- **自然语言交互 LLM 分作用域可选**：`copilot`（全局，默认 OpenCode DeepSeek V4.1 Flash）、`modeling`（建模环节，默认桌面 Muse 30B 经 SSH 隧道）、`training`（训练环节，默认 148 Qwen3.5-4B 经 SSH 隧道）。
  - Copilot 页支持作用域切换与三个作用域 LLM 独立下拉，也可临时指定单次对话模型；建模工坊和自进化仿真页各自内嵌了本环节的 Copilot 对话卡片，上方下拉框即改该环节 LLM。
  - 所有下拉配置都能直接用自然语言让 Agent 修改（原生工具调用 `get_model_options` / `update_model_config` / `set_scope_llm` + 中文规则兜底解析），改完页面下拉框实时联动。
- **LLM 接入与密钥安全**：支持 `http` 直连与 `ssh` 隧道通道（在远端 `curl` 本地 `127.0.0.1` 端点，穿透局域网防火墙），内置 Muse 30B（桌面 `18010`）、Qwen3.5-4B（148 `18011`）、LM Studio 35B/27B（未加载时如实报错）与 DeepSeek API。API Key、SSH 密码与额外请求头只保存在后端进程内存，绝不写盘。
