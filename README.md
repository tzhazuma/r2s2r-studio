# R2S2R Studio — Real2Sim2Real 远程实验与推理优化工作台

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
     - **Basalt**：Blackwell NVFP4 MoE 引擎的 `--kv`（fp16/int8/nvfp4）、`--ple-io`（PLE n-gram 表放磁盘还是内存）、多卡 `--gpu` / `--gpu-mode` 等。
   - 基准脚本由后端生成并通过 **SFTP 上传**到远程 `/tmp`，以独立进程组启动与清理（绝不触碰其他用户进程），缓存目录可指向内存盘；内置**修复测试时间预算护栏**，防止慢速 CPU 卸载模型长时间拖住任务。
   - 实时日志通过 **WebSocket 流式推送**（断线自动降级为轮询），结果自动写入 **SQLite 对比库**，支持柱状图对比与 CSV 导出。
   - 另支持直接下发只读巡检（`gpu_survey`）、带确认勾选的自定义远程命令、自定义 Python 脚本远程执行。
4. **原子 DSL 与物理规则契约工作台**
   - 无需 SSH 即可本地使用：内置交接臂错误、左侧物体默认臂错误、超包络坐标截断、原本正确零损伤等场景。
   - 展示修复前后 DSL、文法 AST 合法性、持物手链一致性、坐标包络检查，以及可选 GT 语义判分（容差 `tol=0.5`，GT 绝不参与契约修复）。
   - 可配置任意 OpenAI 兼容端点（`base_url`、`model`、`api_key`）直接调用远程 Basalt / vLLM / llama.cpp 服务生成规划并验证契约效果。
5. **RSI 自进化看板与延迟/摩擦交互模拟**
   - 预置项目真实实验摘要：5 个模型基座 R1 对照、跨家族规则契约零重搜迁移（45 格非退化矩阵累计 2,449 胜 0 负）、反事实最小对因果敏感度。
   - 延迟前推模拟器基于真实 128 种子 MuJoCo 曲线插值与 StressBench 摩擦趋势，滑块实时预览四种执行策略 SR 变化。

## 多平台适配方案

| 平台 | 运行方式 |
|---|---|
| Windows / macOS / Linux 桌面 | 方式一：浏览器直接访问（推荐）；方式二：`./start_studio.sh` 或 `start_studio.bat` 一键启动本地服务并自动开浏览器；方式三：Docker 单容器 |
| Android / iOS 手机与平板 | 响应式 Web（≤720px 切换底部标签栏、触控按钮 ≥44px、无横向滚动）+ PWA 添加到主屏幕（standalone 全屏）；原生壳可用根目录 `capacitor.config.json` 打包 |
| 任意服务器 / NAS / 云端 | `docker compose up -d --build`，映射 8765 端口和 `~/.ssh`（只读挂载私钥） |

PWA 已内置 `manifest.webmanifest`、`sw.js`、SVG 与 192/512 PNG 图标，生产构建下自动注册 Service Worker，静态外壳支持离线缓存（API 与实时任务仍走在线请求）。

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
