@echo off
REM 启动 Kokoro-82M 零素材 TTS 服务（独立进程，让 API 主进程无 torch）：
REM 主进程跑系统 Python 3.13（无 torch），本脚本用统一环境 .venv-ml。
REM
REM UTF-8 source is safe here because all executable lines are ASCII.
setlocal
set "ROOT=%~dp0.."
REM 统一环境（旧三套 venv 已于 2026-11-21 清理，不再回退 .venv-tts）
if defined LDT_TTS_PYTHON (
  set "PY=%LDT_TTS_PYTHON%"
) else if exist "%ROOT%\.venv-tts\Scripts\python.exe" (
  set "PY=%ROOT%\.venv-tts\Scripts\python.exe"
) else (
  set "PY=%ROOT%\.venv-ml\Scripts\python.exe"
)
if not exist "%PY%" (
  echo [kokoro] Python environment not found.
  echo [kokoro] CPU: scripts\setup_tts_cpu.bat
  echo [kokoro] CUDA: scripts\setup_ml_env.bat
  exit /b 1
)
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8:replace"
REM --warm 预热一句：不预热的话第一句要等模型加载（实测 11 秒）
"%PY%" "%ROOT%\scripts\serve_kokoro.py" --port 9881 --warm %*
