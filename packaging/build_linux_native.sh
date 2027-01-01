#!/usr/bin/env bash
# Build + smoke-test + package the Linux x64 native ELF (PyInstaller onedir) inside WSL.
#
# Run from Windows Git Bash:
#   MSYS_NO_PATHCONV=1 wsl bash -lc 'bash /mnt/c/path/to/r2s2r-studio/packaging/build_linux_native.sh'
#   (replace /mnt/c/path/to/r2s2r-studio with your checkout path, e.g. via `wsl wslpath -a .`)
# Or directly inside a Linux/WSL environment:
#   ./packaging/build_linux_native.sh
#
# Environment overrides:
#   R2S2R_REPO_ROOT   repository root (auto-detected from this script)
#   R2S2R_BUILD_DIR   WSL-native scratch dir (default /tmp/r2s2r_linux_build)
#   R2S2R_VENV        build venv (default /tmp/r2s2r_linux_build_venv)
#   R2S2R_VERSION     package version (default 1.0.0)
#   R2S2R_PYTHON      base python interpreter (default: python3 then python3.12)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${R2S2R_REPO_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
PKG_VERSION="${R2S2R_VERSION:-1.0.0}"
BUILD_DIR="${R2S2R_BUILD_DIR:-/tmp/r2s2r_linux_build}"
VENV="${R2S2R_VENV:-/tmp/r2s2r_linux_build_venv}"
OUT_DIR="$ROOT/dist-packages"
TEST_PORT="${R2S2R_TEST_PORT:-18766}"

echo "== R2S2R Studio Linux x64 native build =="
echo "repo:  $ROOT"
echo "build: $BUILD_DIR"
echo "out:   $OUT_DIR"
uname -a
. /etc/os-release 2>/dev/null || true
echo "distro: ${PRETTY_NAME:-unknown} glibc=$(ldd --version 2>/dev/null | head -1 || true)"

# --- locate python -----------------------------------------------------------
PYTHON="${R2S2R_PYTHON:-}"
if [ -z "$PYTHON" ]; then
  for cand in python3 python3.12 python3.13 python3.11; do
    if command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 10) else 1)' >/dev/null 2>&1; then
        PYTHON="$cand"; break
      fi
    fi
  done
fi
if [ -z "$PYTHON" ]; then
  echo "[error] no suitable python3 found in WSL" >&2
  exit 1
fi
echo "python: $("$PYTHON" --version 2>&1) ($(command -v "$PYTHON"))"

# --- copy sources into WSL-native filesystem ---------------------------------
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/src/packaging" "$BUILD_DIR/src/backend" "$BUILD_DIR/src/frontend"
cp -a "$ROOT/backend/app" "$BUILD_DIR/src/backend/app"
cp -a "$ROOT/backend/requirements.txt" "$BUILD_DIR/src/backend/requirements.txt"
if [ -f "$ROOT/backend/requirements-sim.txt" ]; then cp -a "$ROOT/backend/requirements-sim.txt" "$BUILD_DIR/src/backend/requirements-sim.txt"; fi
if [ -d "$ROOT/backend/tests" ]; then cp -a "$ROOT/backend/tests" "$BUILD_DIR/src/backend/tests"; fi
cp -a "$ROOT/frontend/dist" "$BUILD_DIR/src/frontend/dist"
cp -a "$ROOT/packaging/desktop_entry.py" "$BUILD_DIR/src/packaging/desktop_entry.py"
find "$BUILD_DIR/src" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$BUILD_DIR/src" -type d -name '.pytest_cache' -prune -exec rm -rf {} + 2>/dev/null || true

# --- build venv ---------------------------------------------------------------
if [ ! -x "$VENV/bin/python" ]; then
  rm -rf "$VENV"
  "$PYTHON" -m venv "$VENV"
fi
VPY="$VENV/bin/python"
"$VPY" -m pip install --disable-pip-version-check -q --upgrade pip >/dev/null 2>&1 || true
echo "[1/5] installing pyinstaller + backend requirements into build venv ..."
"$VPY" -m pip install --disable-pip-version-check -q pyinstaller -r "$BUILD_DIR/src/backend/requirements.txt"
if [ -f "$BUILD_DIR/src/backend/requirements-sim.txt" ]; then "$VPY" -m pip install --disable-pip-version-check -q -r "$BUILD_DIR/src/backend/requirements-sim.txt" pyopengl glfw; fi
"$VPY" -m PyInstaller --version

# --- PyInstaller build --------------------------------------------------------
echo "[2/5] running PyInstaller (onedir) ..."
mkdir -p "$BUILD_DIR/dist" "$BUILD_DIR/work" "$BUILD_DIR/spec"
cd "$BUILD_DIR/src"
"$VPY" -m PyInstaller \
  --noconfirm --clean --onedir \
  --name r2s2r-studio \
  --distpath "$BUILD_DIR/dist" \
  --workpath "$BUILD_DIR/work" \
  --specpath "$BUILD_DIR/spec" \
  --paths "$BUILD_DIR/src/backend" \
  --add-data "$BUILD_DIR/src/backend/app/data:app/data" \
  --add-data "$BUILD_DIR/src/frontend/dist:frontend/dist" \
  --collect-submodules uvicorn \
  --collect-submodules app \
  --collect-submodules paramiko \
  --collect-all mujoco \
  --collect-all cv2 \
  --collect-all imageio_ffmpeg \
  --collect-all glfw \
  --hidden-import multipart \
  --hidden-import python_multipart \
  "$BUILD_DIR/src/packaging/desktop_entry.py"

EXE_DIR="$BUILD_DIR/dist/r2s2r-studio"
EXE="$EXE_DIR/r2s2r-studio"
[ -x "$EXE" ] || { echo "[error] built ELF missing: $EXE" >&2; exit 1; }
for rel in "frontend/dist/index.html" "app/data/seed_benchmarks.json" "app/data/repair_cases.json"; do
  [ -f "$EXE_DIR/_internal/$rel" ] || { echo "[error] bundled resource missing: _internal/$rel" >&2; exit 1; }
done
file "$EXE" || true
ls -la "$EXE_DIR" | head -20

# --- smoke test ---------------------------------------------------------------
echo "[3/5] smoke testing ELF on port $TEST_PORT ..."
# Make sure localhost health checks never go through an HTTP proxy.
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY 2>/dev/null || true
export NO_PROXY="127.0.0.1,localhost" no_proxy="127.0.0.1,localhost"
RUNTIME_DIR="$(mktemp -d /tmp/r2s2r_linux_native_rt_XXXXXX)"
LOG_FILE="$BUILD_DIR/smoke_test.log"
if python3 -c "import socket,sys; s=socket.socket(); sys.exit(0 if s.connect_ex(('127.0.0.1',$TEST_PORT))!=0 else 1)" 2>/dev/null; then :; else
  echo "[error] port $TEST_PORT already in use" >&2; exit 1
fi
env R2S2R_PORT="$TEST_PORT" R2S2R_HOST=127.0.0.1 R2S2R_NO_BROWSER=1 \
    R2S2R_RUNTIME_DIR="$RUNTIME_DIR" R2S2R_LOG_LEVEL=warning \
    "$EXE" > "$LOG_FILE" 2>&1 &
SERVER_PID=$!
cleanup() {
  if kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    for _ in $(seq 1 30); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.2; done
    if kill -0 "$SERVER_PID" 2>/dev/null; then kill -9 "$SERVER_PID" 2>/dev/null || true; fi
  fi
  wait "$SERVER_PID" 2>/dev/null || true
  rm -rf "$RUNTIME_DIR"
}
trap cleanup EXIT

"$VPY" - "$TEST_PORT" "$LOG_FILE" <<'PY'
import json, re, socket, sys, time, urllib.request, urllib.error

port, log_file = int(sys.argv[1]), sys.argv[2]
base = f"http://127.0.0.1:{port}"
# Bypass any http_proxy/https_proxy configured in the environment for localhost.
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def get(path, headers=None, timeout=5):
    req = urllib.request.Request(base + path, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()

def post(path, payload, timeout=5):
    req = urllib.request.Request(base + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

deadline = time.time() + 60
ready = False
while time.time() < deadline:
    try:
        st, _, body = get("/api/health", timeout=2)
        if st == 200:
            ready = True
            break
    except Exception:
        time.sleep(0.5)
if not ready:
    log = open(log_file, "r", errors="replace").read()[-4000:]
    print("[error] ELF did not become ready", file=sys.stderr)
    print(log, file=sys.stderr)
    sys.exit(1)

checks = []
st, _, body = get("/api/health")
data = json.loads(body)
assert st == 200 and data.get("ok") is True and data.get("service") == "r2s2r-studio", data
checks.append(f"/api/health -> 200 {data}")

st, headers, body = get("/", headers={"Origin": "http://192.168.1.50:8765"})
html = body.decode("utf-8", "replace")
assert st == 200 and "R2S2R Studio" in html and "/assets/" in html
assert headers.get("access-control-allow-origin") == "*", headers
checks.append("/ -> 200 HTML (bundled frontend served), CORS ACAO=*")

m = re.search(r'src="(/assets/[^"]+\.js)"', html)
assert m, "JS asset link missing in index.html"
st, _, js = get(m.group(1))
assert st == 200 and len(js) > 50000
checks.append(f"{m.group(1)} -> 200 ({len(js)} bytes)")

st, _, body = get("/api/evolution/summary")
summary = json.loads(body)
assert st == 200 and isinstance(summary, dict) and len(summary) > 0
checks.append(f"/api/evolution/summary -> 200 (keys={len(summary)}, bundled data found)")

st, body = post("/api/latency/simulate", {"delay_s": 0.8, "use_foresight": True, "use_contract": True, "friction_scale": 1.0})
sim = json.loads(body)
assert st == 200 and sim.get("selected") and "F_freeze" in sim["selected"], sim
checks.append("/api/latency/simulate -> 200 (latency_curve.json bundled data found)")

st, _, body = get("/api/benchmarks")
bench = json.loads(body)
assert st == 200 and len(bench.get("records", [])) >= 5, bench
checks.append(f"/api/benchmarks -> 200 ({len(bench['records'])} seed records loaded)")

st, _, body = get("/api/serve-info")
info = json.loads(body)
assert st == 200 and info.get("dist_built") is True, info
checks.append(f"/api/serve-info -> 200 {info}")

for c in checks:
    print("  [PASS]", c)
print(f"[ok] Linux ELF smoke test passed on port {port}")
PY

# terminate and make sure port is released
kill "$SERVER_PID" 2>/dev/null || true
for _ in $(seq 1 50); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.2; done
if kill -0 "$SERVER_PID" 2>/dev/null; then kill -9 "$SERVER_PID" 2>/dev/null || true; fi
wait "$SERVER_PID" 2>/dev/null || true
trap - EXIT
"$VPY" - "$TEST_PORT" <<'PY'
import socket, sys, time
port = int(sys.argv[1])
for _ in range(50):
    s = socket.socket()
    try:
        if s.connect_ex(("127.0.0.1", port)) != 0:
            print(f"[ok] terminated test process; port {port} released")
            sys.exit(0)
    finally:
        s.close()
    time.sleep(0.2)
print(f"[error] port {port} still open", file=sys.stderr)
sys.exit(1)
PY
rm -rf "$RUNTIME_DIR"

# --- stage + package ----------------------------------------------------------
echo "[4/5] staging Linux native bundle ..."
STAGE_PARENT="$BUILD_DIR/stage"
STAGE="$STAGE_PARENT/r2s2r-studio"
rm -rf "$STAGE_PARENT"
mkdir -p "$STAGE"
cp -a "$EXE_DIR/." "$STAGE/"
chmod +x "$STAGE/r2s2r-studio"

cat > "$STAGE/start.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export R2S2R_HOST="${R2S2R_HOST:-127.0.0.1}"
export R2S2R_PORT="${R2S2R_PORT:-8765}"
export R2S2R_RUNTIME_DIR="${R2S2R_RUNTIME_DIR:-$HOME/.r2s2r-studio}"
if [ "${R2S2R_NO_BROWSER:-}" != "1" ]; then
  (
    sleep 2
    URL="http://127.0.0.1:${R2S2R_PORT}/"
    if command -v xdg-open >/dev/null 2>&1; then
      xdg-open "$URL" >/dev/null 2>&1 || true
    elif command -v open >/dev/null 2>&1; then
      open "$URL" >/dev/null 2>&1 || true
    fi
  ) &
fi
exec "./r2s2r-studio"
EOF
chmod 755 "$STAGE/start.sh"

GLIBC_VER="$(ldd --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+$' || echo '2.17+')"
cat > "$STAGE/README-安装说明.md" <<EOF
# R2S2R Studio ${PKG_VERSION} — Linux x64 原生可执行版（免装 Python）

本压缩包是 **R2S2R Studio ${PKG_VERSION}** 的 Linux x86_64 原生可执行版本（使用 PyInstaller 打包，已内置 Python 运行时、全部后端依赖与预编译前端）。

- **无需安装 Python、Node.js 或任何依赖**
- **无需联网**
- 适用系统：Linux x86_64（glibc ${GLIBC_VER}+；ELF 在 glibc ${GLIBC_VER} 环境构建并动态链接系统 glibc，较旧发行版请改用 \`r2s2r-studio-${PKG_VERSION}-linux-x64-offline.tar.gz\` 离线 wheel 包）
- 默认监听：\`127.0.0.1:8765\`；默认运行时数据目录：\`~/.r2s2r-studio\`

## 启动方法

1. 解压压缩包：

   \`\`\`bash
   tar -xzf r2s2r-studio-${PKG_VERSION}-linux-x64-native-elf.tar.gz
   cd r2s2r-studio
   \`\`\`

2. 启动（\`start.sh\` 会设置默认环境变量并在 2 秒后尝试用 \`xdg-open\` 打开浏览器）：

   \`\`\`bash
   chmod +x start.sh r2s2r-studio
   ./start.sh
   \`\`\`

   也可以直接运行 \`./r2s2r-studio\`（此时请自行设置 \`R2S2R_RUNTIME_DIR\` 等环境变量）。

3. 浏览器访问 \`http://127.0.0.1:8765/\`（或等待自动打开）。
4. 按 \`Ctrl+C\` 停止服务。

> 请保持 \`r2s2r-studio\` 与 \`_internal/\` 目录在同一目录下，不要单独拷走二进制文件。

## 自定义端口 / 局域网访问 / 数据目录

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| \`R2S2R_PORT\` | \`8765\` | 服务端口 |
| \`R2S2R_HOST\` | \`127.0.0.1\` | 监听地址；设为 \`0.0.0.0\` 后同一局域网的手机/平板可访问 \`http://<本机局域网IP>:8765/\` |
| \`R2S2R_RUNTIME_DIR\` | \`~/.r2s2r-studio\` | 运行时数据目录（SQLite 数据库与主机配置） |
| \`R2S2R_NO_BROWSER\` | 未设置 | 设为 \`1\` 时启动后不自动打开浏览器 |
| \`R2S2R_CORS_ORIGINS\` | \`*\` | 允许跨源访问 \`/api\` 的来源（默认全部允许，适配 iOS / Android 原生壳） |

示例：

\`\`\`bash
R2S2R_HOST=0.0.0.0 R2S2R_PORT=8765 ./start.sh
\`\`\`

设置 \`R2S2R_HOST=0.0.0.0\` 后，请确认系统防火墙放行 TCP 8765 端口（例如 \`sudo ufw allow 8765/tcp\`）。

## 目录结构

\`\`\`
r2s2r-studio/
├── r2s2r-studio             # 主程序（ELF x86_64 可执行文件）
├── _internal/               # 内置 Python 运行时、依赖库、前端 dist 与后端数据（请勿删除）
├── start.sh                 # 一键启动脚本
└── README-安装说明.md        # 本文件
\`\`\`

## 自检

\`\`\`bash
curl http://127.0.0.1:8765/api/health
# 期望返回 {"ok":true,"service":"r2s2r-studio","version":"1.0.0",...}
\`\`\`

## 其他平台 / 其他选择

- 其他架构（Linux ARM64、Windows x64/ARM64、macOS Intel/Apple Silicon）：请使用对应的 \`r2s2r-studio-${PKG_VERSION}-<平台>-offline\` 离线安装包（需要预装 Python 3.12）。
- 安全说明：SSH 登录密码只保存在后端进程内存中，不会写入磁盘；\`hosts.json\` 仅保存地址、端口、用户名、密钥路径与回退列表等非敏感配置。
EOF

echo "[5/5] creating tar.gz ..."
OUT_FILE="$OUT_DIR/r2s2r-studio-${PKG_VERSION}-linux-x64-native-elf.tar.gz"
mkdir -p "$OUT_DIR"
tar --sort=name --mtime='2026-01-01 00:00:00Z' --owner=0 --group=0 --numeric-owner \
    -C "$STAGE_PARENT" -cf - r2s2r-studio | gzip -n -9 > "$OUT_FILE.tmp"
mv "$OUT_FILE.tmp" "$OUT_FILE"
ls -la "$OUT_FILE"
tar -tzvf "$OUT_FILE" | head -12 || true
echo "[done] $OUT_FILE"
