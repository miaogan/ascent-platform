@echo off
setlocal

REM CPU-only Kokoro runtime. For CUDA, install the matching torch wheel first.
set "ROOT=%~dp0.."
pushd "%ROOT%" || exit /b 1

where uv >nul 2>nul
if errorlevel 1 (
  echo [tts-cpu] uv not found. Install uv first: python -m pip install uv
  popd
  exit /b 1
)

if not exist ".venv-tts\Scripts\python.exe" (
  uv venv --python 3.11 .venv-tts
  if errorlevel 1 (popd & exit /b 1)
)

uv pip install --python .venv-tts\Scripts\python.exe -r requirements-tts.txt
if errorlevel 1 (popd & exit /b 1)

.venv-tts\Scripts\python.exe scripts\check_tts_env.py
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
