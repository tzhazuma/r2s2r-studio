#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -f backend/.venv/bin/python ]; then
  python3 -m venv backend/.venv
fi
backend/.venv/bin/python -m pip install -q -r backend/requirements.txt
if [ ! -f frontend/dist/index.html ]; then
  (cd frontend && npm install && npm run build)
fi
PORT="${R2S2R_PORT:-8765}"
echo "R2S2R Studio running at http://127.0.0.1:${PORT}"
(cd backend && ../.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}") &
SERVER_PID=$!
sleep 2
if command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true; fi
wait $SERVER_PID
