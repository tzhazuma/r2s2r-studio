#!/usr/bin/env bash
# One-shot reproducible build for all R2S2R Studio desktop + iOS deliverables.
#
# Prerequisites:
#   - Node.js + npm (frontend build, Capacitor iOS project)
#   - Python 3.10+ with pip and network access (PyPI) for wheel downloads / build venvs
#   - Windows: PyInstaller build runs in an isolated venv under %TEMP%
#   - Linux native ELF: run on Linux, or on Windows via WSL (set R2S2R_WSL=1 or auto-detected)
#
# Usage:
#   bash packaging/build_all.sh                 # full build
#   bash packaging/build_all.sh --skip-ios-cap  # skip npx cap add ios (slower npm step)
#   PYTHON="/c/Program Files/Python314/python.exe" bash packaging/build_all.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
"$PYTHON" --version

SKIP_IOS_CAP=0
SKIP_LINUX=0
SKIP_WINDOWS=0
SKIP_OFFLINE=0
SKIP_FRONTEND=0
for arg in "$@"; do
  case "$arg" in
    --skip-ios-cap) SKIP_IOS_CAP=1 ;;
    --skip-linux) SKIP_LINUX=1 ;;
    --skip-windows) SKIP_WINDOWS=1 ;;
    --skip-offline) SKIP_OFFLINE=1 ;;
    --skip-frontend) SKIP_FRONTEND=1 ;;
    *) echo "[warn] unknown option: $arg" ;;
  esac
done

if [ "$SKIP_FRONTEND" != "1" ] && [ -d frontend ] && command -v npm >/dev/null 2>&1 && [ -d frontend/node_modules ]; then
  echo "== rebuilding frontend (tsc --noEmit && vite build) =="
  (cd frontend && npm run build)
fi

echo "== backend tests =="
if [ -x backend/.venv/Scripts/python.exe ]; then
  (cd backend && .venv/Scripts/python.exe -m pytest tests -q)
elif [ -x backend/.venv/bin/python ]; then
  (cd backend && .venv/bin/python -m pytest tests -q)
else
  echo "[skip] backend/.venv not found; run pytest manually with backend dependencies installed"
fi

if [ "$SKIP_OFFLINE" != "1" ]; then
  echo "== building 6 offline desktop bundles =="
  "$PYTHON" packaging/build_offline_packages.py
fi

echo "== generating iOS WebClip profile =="
"$PYTHON" packaging/build_ios_webclip.py

if [ "$SKIP_IOS_CAP" != "1" ]; then
  echo "== generating iOS Capacitor Xcode project =="
  "$PYTHON" packaging/build_ios_capacitor.py
fi

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    if [ "$SKIP_WINDOWS" != "1" ]; then
      echo "== building Windows x64 native exe =="
      "$PYTHON" packaging/build_windows_native.py
    fi
    if [ "$SKIP_LINUX" != "1" ] && command -v wsl >/dev/null 2>&1; then
      echo "== building Linux x64 native ELF via WSL =="
      WIN_ROOT="$(cygpath -w "$ROOT")"
WSL_SCRIPT="$(cygpath -m "$ROOT" | sed 's#^\([A-Za-z]\):#/mnt/\L\1#')/packaging/build_linux_native.sh"
      MSYS_NO_PATHCONV=1 wsl bash "$WSL_SCRIPT"
    fi
    ;;
  Linux*)
    if [ "$SKIP_LINUX" != "1" ]; then
      echo "== building Linux x64 native ELF =="
      bash packaging/build_linux_native.sh
    fi
    ;;
  Darwin*)
    echo "[info] macOS: run build_offline_packages.py for desktop bundles; native macOS PyInstaller build is not implemented in this script."
    ;;
esac

echo "== writing manifest =="
"$PYTHON" packaging/build_manifest.py

echo "All done. Deliverables are in $ROOT/dist-packages/"
