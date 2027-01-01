@echo off
setlocal
cd /d "%~dp0"
if not exist backend\.venv\Scripts\python.exe (
  py -3 -m venv backend\.venv
)
backend\.venv\Scripts\python.exe -m pip install -q -r backend\requirements.txt
if not exist frontend\dist\index.html (
  pushd frontend
  call npm install
  call npm run build
  popd
)
echo Starting R2S2R Studio at http://127.0.0.1:8765 ...
start "" http://127.0.0.1:8765
backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8765
