@echo off
REM LDT 数字人 · 一键启动前后端（Windows）
REM
REM   用法：双击本文件，或在命令行执行 start-dev.bat
REM   停止：分别关闭两个窗口，或在窗口内按 Ctrl+C
REM
REM 服务（端口被占用时自动顺延，以窗口打印的地址为准）：
REM   后端 API      默认 http://127.0.0.1:8766
REM   前端 dev      默认 http://localhost:5173   （/api 与 /ws 代理到后端实际端口）

setlocal EnableDelayedExpansion

set "ROOT=%~dp0"
set "BACKEND_DIR=%ROOT%ldt-mvp"
set "FRONTEND_DIR=%ROOT%ldt-mvp-desktop"

echo [start-dev] 仓库根：%ROOT%

if not exist "%BACKEND_DIR%" (
    echo [start-dev] 错误：找不到后端目录 %BACKEND_DIR%
    exit /b 1
)
if not exist "%FRONTEND_DIR%" (
    echo [start-dev] 错误：找不到前端目录 %FRONTEND_DIR%
    exit /b 1
)

REM ---- 0) 配置兜底：default.yaml 不入库，干净 clone 只有 example ----
if not exist "%BACKEND_DIR%\configs\default.yaml" (
    if exist "%BACKEND_DIR%\configs\default.example.yaml" (
        copy "%BACKEND_DIR%\configs\default.example.yaml" "%BACKEND_DIR%\configs\default.yaml" >nul
        echo [start-dev] 未找到 configs\default.yaml，已由 default.example.yaml 生成（按需自行改）
    ) else (
        echo [start-dev] 错误：缺少 configs\default.yaml 且无 example 可复制
        exit /b 1
    )
)

REM ---- 1) 选 Python 解释器：需要一个同时具备 uvicorn + psycopg2 的环境 ----
REM 不写死单一路径（换机器/换环境就找不到）：按候选顺序试，第一个依赖齐全的胜出。
set "PY="
for %%c in (
    "%ProgramData%\miniconda3\envs\cosyvoice\python.exe"
    "%ProgramData%\anaconda3\envs\cosyvoice\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
) do (
    if not defined PY if exist %%c (
        "%%~c" -c "import uvicorn, psycopg2, yaml, numpy" >nul 2>&1
        if not errorlevel 1 set "PY=%%~c"
    )
)
REM PATH 上的 python 也过一遍依赖检查（下游 --version 打头的 shim 会直接失败跳过）
if not defined PY (
    for /f "delims=" %%i in ('where python 2^>nul') do (
        if not defined PY (
            "%%i" -c "import uvicorn, psycopg2, yaml, numpy" >nul 2>&1
            if not errorlevel 1 set "PY=%%i"
        )
    )
)
REM 都不合格就退回 PATH 上第一个，至少给出警告后照常启动
if not defined PY (
    for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
)
if not defined PY (
    echo [start-dev] 错误：找不到 Python 解释器
    exit /b 1
)

"%PY%" -c "import uvicorn, psycopg2, yaml, numpy" >nul 2>&1
if errorlevel 1 (
    echo [start-dev] 警告：当前解释器缺少运行时依赖（需 uvicorn + psycopg2 + yaml + numpy）
)

echo [start-dev] 使用解释器：%PY%

REM ---- 1b) GPU 能力提示：没有 torch 不会报错，只会静默退到 EdgeTTS（显卡不参与）----
set "TORCH_DEV="
"%PY%" -c "import torch,sys;sys.stdout.write('cuda' if torch.cuda.is_available() else 'cpu')" >"%TEMP%\ldt_torch_dev.txt" 2>nul
if exist "%TEMP%\ldt_torch_dev.txt" (
    set /p TORCH_DEV=<"%TEMP%\ldt_torch_dev.txt"
    del "%TEMP%\ldt_torch_dev.txt" >nul 2>&1
)
if "!TORCH_DEV!"=="cuda" (
    echo [start-dev] torch 就绪：CUDA 可用，TTS 走 CosyVoice
) else if "!TORCH_DEV!"=="cpu" (
    echo [start-dev] 警告：torch 在但 CUDA 不可用 —— TTS 会退回 EdgeTTS，显卡不参与
) else (
    echo [start-dev] 警告：该解释器没有 torch —— TTS 会退回 EdgeTTS，显卡不参与
    echo [start-dev]       自检：python scripts\check_torch_env.py
)

REM ---- 2) PostgreSQL 容器 ----
docker info >nul 2>&1
if errorlevel 1 (
    echo [start-dev] Docker 不可用 —— 记忆将回退到 SQLite
) else (
    docker ps -q -f name=ldt-postgres | findstr . >nul
    if errorlevel 1 (
        echo [start-dev] 启动 PostgreSQL 容器…
        docker compose -f "%ROOT%docker-compose.yml" up -d
    ) else (
        echo [start-dev] PostgreSQL 容器已在运行
    )
    echo [start-dev] 等待 PostgreSQL 健康检查…
    for /l %%i in (1,1,30) do (
        for /f "delims=" %%h in ('docker inspect -f "{{.State.Health.Status}}" ldt-postgres 2^>nul') do (
            if "%%h"=="healthy" goto pg_ready
        )
        timeout /t 1 >nul
    )
)
:pg_ready
echo [start-dev] PostgreSQL 就绪

REM ---- 3) 端口自检：被占用则顺延，避免打印的地址与实际不一致 ----
set "BACKEND_PORT=8766"
:pick_backend
set "BUSY="
for /f "tokens=*" %%l in ('netstat -ano -p tcp ^| findstr /c:":!BACKEND_PORT!" ^| findstr /c:"LISTENING"') do set "BUSY=1"
if defined BUSY (
    set /a BACKEND_PORT+=1
    if !BACKEND_PORT! GTR 8785 (
        echo [start-dev] 错误：8766-8785 端口都被占用
        exit /b 1
    )
    goto pick_backend
)

set "WEB_PORT=5173"
:pick_web
set "BUSY="
for /f "tokens=*" %%l in ('netstat -ano -p tcp ^| findstr /c:":!WEB_PORT!" ^| findstr /c:"LISTENING"') do set "BUSY=1"
if defined BUSY (
    set /a WEB_PORT+=1
    if !WEB_PORT! GTR 5185 (
        echo [start-dev] 错误：5173-5185 端口都被占用
        exit /b 1
    )
    goto pick_web
)
echo [start-dev] 端口：后端 !BACKEND_PORT! / 前端 !WEB_PORT!

REM ---- 4) 启动后端 API（新窗口）----
echo [start-dev] 启动后端 API...
start "LDT-Backend :!BACKEND_PORT!" cmd /k "cd /d "%ROOT%ldt-mvp" && "%PY%" -m uvicorn services.api.main:app --host 127.0.0.1 --port !BACKEND_PORT! --log-level info"

REM ---- 5) 启动前端 dev（新窗口，代理目标跟随后端实际端口）----
set "LDT_API_TARGET=http://127.0.0.1:!BACKEND_PORT!"
set "LDT_WEB_PORT=!WEB_PORT!"
echo [start-dev] 启动前端 dev...
start "LDT-Frontend :!WEB_PORT!" cmd /k "cd /d "%ROOT%ldt-mvp-desktop" && npm run dev"

echo.
echo ==============================================
echo   后端 API  http://127.0.0.1:!BACKEND_PORT!
echo   前端页面  http://localhost:!WEB_PORT!
echo   两个窗口可直接 Ctrl+C 停止
echo ==============================================
echo.
echo 提示：首次启动后，用浏览器打开前端地址，
echo       在左侧栏底部「切换身份」可在 管理员/用户/访客 间切换。
echo.

endlocal
