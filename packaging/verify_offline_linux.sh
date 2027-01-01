#!/usr/bin/env bash
# End-to-end verification of the Linux x64 offline wheel bundle in WSL/Linux:
# extracts the tar.gz to /tmp, runs install.sh (offline pip install from wheels/)
# with CPython 3.12, checks the HTTP endpoints, runs pytest and stops the server.
#
# Usage (from Windows Git Bash):
#   MSYS_NO_PATHCONV=1 wsl bash -lc 'bash /mnt/c/path/to/r2s2r-studio/packaging/verify_offline_linux.sh'
# Usage (inside Linux):
#   ./packaging/verify_offline_linux.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${R2S2R_REPO_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
VERSION="${R2S2R_VERSION:-1.0.0}"
PORT="${R2S2R_TEST_PORT:-18767}"
WORK="${R2S2R_VERIFY_DIR:-/tmp/r2s2r_offline_test}"
TARBALL="$ROOT/dist-packages/r2s2r-studio-${VERSION}-linux-x64-offline.tar.gz"

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
if ! command -v python3.12 >/dev/null 2>&1; then
  echo "[error] python3.12 not found in PATH; install CPython 3.12 first" >&2
  exit 1
fi
echo "python3.12: $(command -v python3.12) ($(python3.12 --version 2>&1))"
[ -f "$TARBALL" ] || { echo "[error] missing $TARBALL" >&2; exit 1; }

rm -rf "$WORK"
mkdir -p "$WORK"
tar -xzf "$TARBALL" -C "$WORK"
cd "$WORK/r2s2r-studio"
echo "extracted files:"; ls -la

# Sanity: ensure install.sh / command are executable after tar extraction.
[ -x install.sh ] || { echo "[error] install.sh lost exec permission" >&2; exit 1; }
[ -x R2S2R-Studio.command ] || { echo "[error] R2S2R-Studio.command lost exec permission" >&2; exit 1; }

# Block network access for pip by explicitly using --no-index inside install.sh
# (install.sh already runs: pip install --no-index --find-links wheels -r ...).
# We also unset proxy vars so any accidental network access would not be relied on.
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY PIP_INDEX_URL 2>/dev/null || true
export NO_PROXY="127.0.0.1,localhost" no_proxy="127.0.0.1,localhost"

R2S2R_PORT="$PORT" R2S2R_HOST=127.0.0.1 R2S2R_RUNTIME_DIR="$WORK/rt" R2S2R_NO_BROWSER=1 \
  ./install.sh > "$WORK/install.log" 2>&1 &
PID=$!
ready=0
for _ in $(seq 1 200); do
  if curl -fsS --max-time 1 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then ready=1; break; fi
  if ! kill -0 "$PID" 2>/dev/null; then break; fi
  sleep 0.5
done
echo "ready=$ready"
if [ "$ready" != "1" ]; then
  echo "--- install.log ---"; cat "$WORK/install.log"
  kill "$PID" 2>/dev/null || true
  exit 1
fi

echo "--- installed packages (offline pip) ---"
.venv/bin/python -m pip list --format=freeze 2>/dev/null | head -40
echo "--- /api/health ---"; curl -s "http://127.0.0.1:${PORT}/api/health"; echo
echo "--- / ---"; curl -s -o /dev/null -w "root_http=%{http_code} size=%{size_download}\n" "http://127.0.0.1:${PORT}/"
echo "--- CORS ---"; curl -s -H "Origin: http://192.168.1.50:8765" -D - -o /dev/null "http://127.0.0.1:${PORT}/api/health" | grep -i "access-control-allow-origin" || true
echo "--- /api/benchmarks ---"; curl -s "http://127.0.0.1:${PORT}/api/benchmarks" | .venv/bin/python -c "import sys,json; d=json.load(sys.stdin); print('bench_records=', len(d['records'])); assert len(d['records']) >= 5"
echo "--- /api/evolution/summary ---"; curl -s "http://127.0.0.1:${PORT}/api/evolution/summary" | .venv/bin/python -c "import sys,json; d=json.load(sys.stdin); print('summary_keys=', len(d)); assert len(d) > 0"
echo "--- offline pytest ---"
.venv/bin/python -m pytest backend/tests -q 2>&1 | tail -3

kill "$PID" 2>/dev/null || true
for _ in $(seq 1 50); do kill -0 "$PID" 2>/dev/null || break; sleep 0.2; done
kill -9 "$PID" 2>/dev/null || true
wait "$PID" 2>/dev/null || true
python3 - <<PY
import socket, sys, time
for _ in range(50):
    s = socket.socket()
    try:
        if s.connect_ex(("127.0.0.1", $PORT)) != 0:
            print("[ok] offline bundle server stopped; port released")
            sys.exit(0)
    finally:
        s.close()
    time.sleep(0.2)
print("[error] port still open", file=sys.stderr)
sys.exit(1)
PY
echo "--- install.log tail ---"; tail -20 "$WORK/install.log"
echo "[ok] Linux x64 offline bundle verified end-to-end"
