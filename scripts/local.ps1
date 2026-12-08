param(
    [ValidateSet("up", "down", "status", "config", "clean")]
    [string]$Action = "up"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$nexusDir = Join-Path $repoRoot "nexus-flow\deploy"
$codeDir = Join-Path $repoRoot "code-learning"
$envFile = Join-Path $nexusDir ".env"
$localOverlay = Join-Path $repoRoot "deploy\compose.local.yml"
$projectName = "ascent-single"

# The fused local profile exercises the supported human-approval DAG node and
# audit query. Production deployments can still opt out through their own env.
$env:HITL_ENABLED = "true"
$env:AGENT_HUB_HITL_ENABLED = "true"

if (-not (Test-Path -LiteralPath $envFile)) {
    throw "Missing $envFile. Run scripts/setup-local.ps1 first."
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker is not available on PATH."
}

$nexusCompose = @(
    "compose", "-f", (Join-Path $nexusDir "docker-compose.yml"),
    "--profile", "local-models",
    "--env-file", $envFile
)
$codeCompose = @(
    "compose",
    "-f", (Join-Path $codeDir "docker-compose.yml"),
    "-f", (Join-Path $codeDir "docker-compose.fusion.yml"),
    "-f", $localOverlay,
    "--project-name", $projectName,
    "--env-file", $envFile
)

function Invoke-Compose {
    param(
        [string[]]$Compose,
        [string[]]$Arguments
    )
    & docker @Compose @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Compose command failed: docker $($Compose -join ' ') $($Arguments -join ' ')"
    }
}

switch ($Action) {
    "up" {
        Push-Location $nexusDir
        try {
            Invoke-Compose $nexusCompose @("up", "-d", "--build")
        } finally {
            Pop-Location
        }
        Push-Location $codeDir
        try {
            Invoke-Compose $codeCompose @("up", "-d", "--build")
        } finally {
            Pop-Location
        }
        Write-Host "Ascent is starting at http://127.0.0.1:8080"
        Write-Host "Run: powershell -NoProfile -File ./scripts/local.ps1 -Action status"
    }
    "down" {
        Push-Location $codeDir
        try {
            Invoke-Compose $codeCompose @("down", "--remove-orphans")
        } finally {
            Pop-Location
        }
        Push-Location $nexusDir
        try {
            Invoke-Compose $nexusCompose @("down", "--remove-orphans")
        } finally {
            Pop-Location
        }
    }
    "clean" {
        Push-Location $codeDir
        try {
            Invoke-Compose $codeCompose @("down", "-v", "--remove-orphans")
        } finally {
            Pop-Location
        }
        Push-Location $nexusDir
        try {
            Invoke-Compose $nexusCompose @("down", "-v", "--remove-orphans")
        } finally {
            Pop-Location
        }
        Write-Host "Local Ascent containers and named volumes were removed."
    }
    "status" {
        & docker @nexusCompose ps
        & docker @codeCompose ps
        try {
            $health = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8080/health" -TimeoutSec 10
            Write-Host "Health: $($health.StatusCode)"
            Write-Host $health.Content
        } catch {
            Write-Warning "Health endpoint is not ready: $($_.Exception.Message)"
        }
    }
    "config" {
        Push-Location $nexusDir
        try {
            Invoke-Compose $nexusCompose @("config", "--quiet")
        } finally {
            Pop-Location
        }
        Push-Location $codeDir
        try {
            Invoke-Compose $codeCompose @("config", "--quiet")
        } finally {
            Pop-Location
        }

        $env:HA_APP_REPLICAS = "2"
        $nexusHa = @(
            "compose",
            "-f", (Join-Path $nexusDir "docker-compose.yml"),
            "-f", (Join-Path $nexusDir "docker-compose.ha.yml"),
            "--project-name", "epic-blend-ha",
            "--env-file", $envFile
        )
        $codeHa = @(
            "compose",
            "-f", (Join-Path $codeDir "docker-compose.yml"),
            "-f", (Join-Path $codeDir "docker-compose.fusion.yml"),
            "-f", (Join-Path $codeDir "docker-compose.ha.yml"),
            "--project-name", "epic-blend-ha-apps",
            "--env-file", $envFile
        )
        Push-Location $nexusDir
        try {
            Invoke-Compose $nexusHa @("config", "--quiet")
        } finally {
            Pop-Location
        }
        Push-Location $codeDir
        try {
            Invoke-Compose $codeHa @("config", "--quiet")
        } finally {
            Pop-Location
        }
        Write-Host "Single-node and HA Compose configurations rendered successfully."
    }
}
