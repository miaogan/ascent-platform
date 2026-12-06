param(
  [Parameter(Mandatory = $true)]
  [switch]$AcceptLicense,
  [string]$CoreUrl = "https://cubism.live2d.com/sdk-web/cubismcore/live2dcubismcore.min.js"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ModelRoot = Join-Path $ProjectRoot "public/models/live2d/hiyori"
$CorePath = Join-Path $ProjectRoot "public/vendor/live2dcubismcore.min.js"
$RawRoot = "https://raw.githubusercontent.com/Live2D/CubismWebSamples/develop/Samples/Resources/Hiyori"

if (-not $AcceptLicense) {
  throw @"
This downloads the Live2D Hiyori sample model and Cubism Core for local technical validation.
Read and accept both:
  https://www.live2d.com/eula/live2d-sample-model-terms_en.html
  https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html
Then rerun with -AcceptLicense.
"@
}

$Files = @(
  "Hiyori.model3.json",
  "Hiyori.moc3",
  "Hiyori.cdi3.json",
  "Hiyori.physics3.json",
  "Hiyori.pose3.json",
  "Hiyori.userdata3.json",
  "Hiyori.2048/texture_00.png",
  "Hiyori.2048/texture_01.png",
  "motions/Hiyori_m01.motion3.json",
  "motions/Hiyori_m02.motion3.json",
  "motions/Hiyori_m03.motion3.json",
  "motions/Hiyori_m04.motion3.json",
  "motions/Hiyori_m05.motion3.json",
  "motions/Hiyori_m06.motion3.json",
  "motions/Hiyori_m07.motion3.json",
  "motions/Hiyori_m08.motion3.json",
  "motions/Hiyori_m09.motion3.json",
  "motions/Hiyori_m10.motion3.json"
)

New-Item -ItemType Directory -Force -Path $ModelRoot | Out-Null
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $CorePath) | Out-Null

function Fetch-File([string]$Url, [string]$Destination) {
  $temp = "$Destination.download"
  if (Test-Path -LiteralPath $temp) {
    Remove-Item -LiteralPath $temp -Force
  }
  & curl.exe -fL --retry 20 --retry-all-errors --retry-delay 1 `
    --connect-timeout 20 --max-time 240 -C - -o $temp $Url
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $temp)) {
    if (Test-Path -LiteralPath $temp) {
      Remove-Item -LiteralPath $temp -Force
    }
    throw "download failed: $Url"
  }
  Move-Item -LiteralPath $temp -Destination $Destination -Force
}

foreach ($relative in $Files) {
  $destination = Join-Path $ModelRoot $relative
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
  if ((Test-Path -LiteralPath $destination) -and
      (Get-Item -LiteralPath $destination).Length -gt 0) {
    Write-Host "keep  $relative"
    continue
  }
  $url = "$RawRoot/$relative"
  Write-Host "fetch $relative"
  Fetch-File -Url $url -Destination $destination
}

if (-not (Test-Path -LiteralPath $CorePath) -or
    (Get-Item -LiteralPath $CorePath).Length -eq 0) {
  Write-Host "fetch Live2D Cubism Core"
  Fetch-File -Url $CoreUrl -Destination $CorePath
}

$Notice = @"
Hiyori Momose sample data is owned and copyrighted by Live2D Inc.
This content uses sample data owned and copyrighted by Live2D Inc.
The sample data are utilized in accordance with terms and conditions set by Live2D Inc.
This content itself is created at the author's sole discretion.

Model terms: https://www.live2d.com/eula/live2d-sample-model-terms_en.html
Core terms: https://www.live2d.com/eula/live2d-proprietary-software-license-agreement_en.html
Source: $RawRoot
"@
$Notice | Set-Content -LiteralPath (Join-Path $ModelRoot "LOCAL-LICENSE-NOTICE.txt") -Encoding utf8

Write-Host ""
Write-Host "Live2D assets are ready in ignored local directories."
Write-Host "Model: $ModelRoot"
Write-Host "Core:  $CorePath"
