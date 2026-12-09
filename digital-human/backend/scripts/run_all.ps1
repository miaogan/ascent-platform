# Digital Human 一键启动（Windows PowerShell）
#
# 前置条件：
#   1. 已安装 Python 3.10/3.11（RVC 生态对 3.12+ 兼容性差）
#   2. 已安装 OBS 且勾选 "Virtual Camera" —— OBS 必须处于运行状态，
#      虚拟摄像头设备才存在，否则 pyvirtualcam 会报 device not found
#   3. 已安装 VB-Audio Cable，设备名通常为 "CABLE Input (VB-Audio Virtual Cable)"
#   4. nvidia-smi 可用，CUDA 12.x + cuDNN 9 已装好
#
# 用法：
#   .\scripts\run_all.ps1                    # 全量启动
#   .\scripts\run_all.ps1 -DryRun            # 只校验配置
#   .\scripts\run_all.ps1 -Control           # 附带启动控制面

param(
    [string]$Config = "configs/default.yaml",
    [switch]$DryRun,
    [switch]$Control
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root

function Test-Env {
    Write-Host "[check] Python ..." -ForegroundColor Cyan
    python --version

    Write-Host "[check] OBS / 虚拟摄像头 ..." -ForegroundColor Cyan
    if (-not (Get-Process obs64 -ErrorAction SilentlyContinue)) {
        Write-Warning "OBS 未运行，pyvirtualcam 可能找不到虚拟摄像头设备"
    }

    Write-Host "[check] VB-Audio Cable ..." -ForegroundColor Cyan
    python -c "import sounddevice as sd; names=[d['name'] for d in sd.query_devices()]; print('\n'.join(names))"

    Write-Host "[check] GPU ..." -ForegroundColor Cyan
    nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
}

Test-Env

if ($DryRun) {
    python -m services.supervisor --config $Config --dry-run
    Pop-Location
    exit 0
}

try {
    if ($Control) {
        Write-Host "[run] Python diagnostic control -> http://127.0.0.1:8765" -ForegroundColor Green
        Start-Process -NoNewWindow python -ArgumentList "-m", "uvicorn", "services.control.app:app", "--host", "127.0.0.1", "--port", "8765"
    }
    Write-Host "[run] services ..." -ForegroundColor Green
    python -m services.supervisor --config $Config
}
finally {
    Write-Host "[stop] 全部服务已停止" -ForegroundColor Yellow
    Pop-Location
}
