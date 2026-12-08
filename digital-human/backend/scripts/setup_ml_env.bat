@echo off
setlocal EnableDelayedExpansion

REM 编码入口：系统 PYTHONUTF8=1 配上 936 控制台会让 Python 中文输出乱码。
REM 只在脚本内改回 GBK，不动系统设置。本文件是 GBK(936)+CRLF，别改成 UTF-8。
set "PYTHONUTF8="
set "PYTHONIOENCODING=gbk:replace"

REM ============================================================================
REM  Digital Human 统一 ML 环境一键安装（Windows）
REM
REM  装什么：.venv-ml（Python 3.11） + torch/torchaudio/torchvision 2.6.0+cu124
REM          + 合并后的 151 个三方包，一套环境覆盖四条重负载链路：
REM            Wav2Lip(GPU) / Kokoro 零素材 TTS / SoulX-Singer / RVC 唱歌
REM
REM  为什么合并：原来是 .venv-gpu / .venv-tts / .venv-singing 三套，各约 5GB，
REM  合计 15GB。三者都是 py3.11 + torch 2.6.0+cu124，依赖版本只在一处真冲突
REM  （numpy / transformers / tokenizers / huggingface-hub），已实测调和无冲突：
REM  统一后用一套约 5GB，省 10GB，也不用在三套之间来回切。
REM
REM  前置：uv、本地 torch 轮子（outputs\_cache\wheels，缺了会自动下载约 2.4GB）。
REM  用法：在 backend 目录执行  scripts\setup_ml_env.bat
REM  旧脚本 setup_gpu_env.bat / setup_tts_env.bat / setup_singing_env.bat 保留兼容，
REM  但新机器只需跑本脚本。
REM ============================================================================

set "ROOT=%~dp0.."
pushd "%ROOT%" || (echo [ml] 无法进入 %ROOT% & exit /b 1)

set "VENV=%ROOT%\.venv-ml"
set "WHEELS=%ROOT%\outputs\_cache\wheels"
set "TORCH_WHL=torch-2.6.0+cu124-cp311-cp311-win_amd64.whl"
set "TV_WHL=torchvision-0.21.0+cu124-cp311-cp311-win_amd64.whl"
set "TORCH_URL=https://download.pytorch.org/whl/cu124/torch-2.6.0%%2Bcu124-cp311-cp311-win_amd64.whl"
set "TV_URL=https://download.pytorch.org/whl/cu124/torchvision-0.21.0%%2Bcu124-cp311-cp311-win_amd64.whl"

where uv >nul 2>nul
if errorlevel 1 (
    echo [ml] 错误：找不到 uv。装法：pip install uv
    popd & exit /b 1
)

if exist "%VENV%\Scripts\python.exe" (
    echo [ml] 复用已有环境：%VENV%
) else (
    echo [ml] 创建 Python 3.11 环境：%VENV%
    uv venv --python 3.11 "%VENV%"
    if errorlevel 1 (echo [ml] 创建环境失败 & popd & exit /b 1)
)
set "PY=%VENV%\Scripts\python.exe"

if not exist "%WHEELS%" mkdir "%WHEELS%"

REM torch / torchvision 走本地轮子，避免 PyPI 上的 CPU 版或不带 +cu124 的版本。
for %%W in ("%TORCH_WHL%" "%TV_WHL%") do (
    if not exist "%WHEELS%\%%~W" (
        echo [ml] 下载 %%~W（本地缓存没有，约 2.4GB）
        if "%%~W"=="%TORCH_WHL%" (set "U=%TORCH_URL%") else (set "U=%TV_URL%")
        where aria2c >nul 2>nul
        if errorlevel 1 (
            curl -L --max-time 7200 -o "%WHEELS%\%%~W" "!U!"
        ) else (
            aria2c -x16 -s16 -k1M --file-allocation=none --console-log-level=warn ^
                -d "%WHEELS%" -o "%%~W" "!U!"
        )
        if errorlevel 1 (echo [ml] 轮子下载失败 & popd & exit /b 1)
    )
)

REM 完整性：曾从镜像下到 HTML 拦截页，torch.load 时才炸。torch 轮子 >1GB。
for %%F in ("%WHEELS%\%TORCH_WHL%") do set "SZ=%%~zF"
if !SZ! LSS 1000000000 (
    echo [ml] 错误：torch 轮子只有 !SZ! 字节，不是完整文件
    echo       删掉后重跑：del "%WHEELS%\%TORCH_WHL%"
    popd & exit /b 1
)

echo [ml] 安装 151 个三方包（torch/torchvision 本地轮子，其余精确快照）
uv pip install --python "%PY%" -r requirements-ml.runtime.txt --find-links "%WHEELS%"
if errorlevel 1 (echo [ml] 依赖安装失败 & popd & exit /b 1)

REM torchaudio 官方源上有 cu124 版本，PyPI 上的默认 CPU 版不带本地版本号。
echo [ml] 安装 torchaudio 2.6.0+cu124
uv pip install --python "%PY%" "torchaudio==2.6.0+cu124" --index-url https://download.pytorch.org/whl/cu124
if errorlevel 1 (echo [ml] torchaudio 安装失败 & popd & exit /b 1)

echo.
echo ============================================================================
echo 自检（四条链路依赖；模型没下过时会提示首次合成需联网，属正常）
echo ============================================================================
"%PY%" scripts\check_ml_env.py
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo [ml] 完成。统一环境 .venv-ml 就绪，四条链路依赖全通。
    echo       真跑验收：.venv-ml\Scripts\python.exe scripts\check_ml_env.py --synth
    echo       旧三套 venv 已于 2026-11-21 清理，磁盘只剩 .venv-ml。
) else (
    echo [ml] 自检未通过，按上面 [FAIL] 项的修法处理后再跑一次本脚本。
)
popd
exit /b %RC%
