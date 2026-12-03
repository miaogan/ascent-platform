@echo off
REM 启动 Kokoro-82M 零素材 TTS 服务（独立进程，让 API 主进程无 torch）：
REM 主进程跑系统 Python 3.13（无 torch），本脚本用统一环境 .venv-ml。
REM
REM 编码说明：本文件是 GBK(936) + CRLF，与 Windows cmd 默认一致。
REM           不要存成 UTF-8：cmd 会按当前代码页解析，UTF-8 中文会被拆成乱码执行。
setlocal
set "ROOT=%~dp0.."
REM 统一环境（旧三套 venv 已于 2026-11-21 清理，不再回退 .venv-tts）
set "PY=%ROOT%\.venv-ml\Scripts\python.exe"
if not exist "%PY%" (
  echo [kokoro] 找不到 .venv-ml 的解释器
  echo [kokoro] 先建统一环境：scripts\setup_ml_env.bat
  exit /b 1
)
REM 系统若设了 PYTHONUTF8=1，控制台是 GBK、两者不一致时中文日志会乱码。
REM 只在本脚本作用域内改回 GBK，不动系统设置。
set "PYTHONUTF8="
set "PYTHONIOENCODING=gbk:replace"
REM --warm 预热一句：不预热的话第一句要等模型加载（实测 11 秒）
"%PY%" "%ROOT%\scripts\serve_kokoro.py" --port 9881 --warm %*
