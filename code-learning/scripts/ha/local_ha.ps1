param(
    [ValidateSet("up", "down", "status", "verify", "capacity", "rolling", "redis-fault")]
    [string]$Action = "up",
    [ValidateSet(1, 2)]
    [int]$Replicas = 2,
    [int]$WebPort = 18080,
    [string[]]$Targets = @()
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$nexusRoot = (Resolve-Path (Join-Path $repoRoot "..\nexus-flow")).Path
$nexusDeploy = Join-Path $nexusRoot "deploy"
$nexusEnvFile = Join-Path $nexusDeploy ".env"
$codeEnvFile = Join-Path $repoRoot "backend\.env"
$nexusProject = "epic-blend-ha"
$appProject = "epic-blend-ha-apps"

if (-not (Test-Path -LiteralPath $nexusEnvFile)) {
    throw "Missing $nexusEnvFile"
}

# Compose and the verifier both need these non-secret-safe runtime values.
Get-Content -LiteralPath $nexusEnvFile | ForEach-Object {
    if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
        [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
    }
}
if (Test-Path -LiteralPath $codeEnvFile) {
    Get-Content -LiteralPath $codeEnvFile | ForEach-Object {
        if ($_ -match '^(NEXUSFLOW_WEBHOOK_SECRET)=(.*)$') {
            [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
        }
    }
}
$env:HA_APP_REPLICAS = [string]$Replicas
$env:HA_WEB_PORT = [string]$WebPort

$nexusCompose = @(
    "compose",
    "-f", "docker-compose.yml",
    "-f", "docker-compose.ha.yml",
    "--profile", "local-models",
    "--project-name", $nexusProject,
    "--env-file", ".env"
)
$appCompose = @(
    "compose",
    "-f", "docker-compose.yml",
    "-f", "docker-compose.fusion.yml",
    "-f", "docker-compose.ha.yml",
    "--project-name", $appProject,
    "--env-file", $nexusEnvFile
)

function Invoke-NexusCompose {
    param([string[]]$Arguments)
    & docker @nexusCompose @Arguments
    if ($LASTEXITCODE -ne 0) { throw "NexusFlow compose failed: $($Arguments -join ' ')" }
}

function Invoke-AppCompose {
    param([string[]]$Arguments)
    & docker @appCompose @Arguments
    if ($LASTEXITCODE -ne 0) { throw "code_learning compose failed: $($Arguments -join ' ')" }
}

function Get-ContainerHealth {
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return "" }
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $health = & docker inspect --format "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}" $Name 2>$null
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0) { return "" }
    return ($health -join "").Trim()
}

function Get-ComposeContainerName {
    param(
        [string]$Project,
        [string]$Service,
        [int]$Index
    )
    $names = @(
        & docker ps -a `
            --filter "label=com.docker.compose.project=$Project" `
            --filter "label=com.docker.compose.service=$Service" `
            --filter "label=com.docker.compose.container-number=$Index" `
            --format "{{.Names}}"
    )
    if ($LASTEXITCODE -ne 0 -or $names.Count -eq 0) { return "" }
    return [string]($names | Select-Object -First 1)
}

function Assert-ReplicaHealth {
    param([int]$Count = $Replicas)
    $required = @(
        "gateway", "auth-service", "user-service", "query-service", "processing-worker"
    )
    $missing = @()
    foreach ($service in $required) {
        for ($index = 1; $index -le $Count; $index++) {
            $name = Get-ComposeContainerName $nexusProject $service $index
            $health = Get-ContainerHealth $name
            if ($health -notin @("healthy", "running")) {
                $missing += "$service-$index=$health"
            }
        }
    }
    $speechName = Get-ComposeContainerName $nexusProject "speech-service" 1
    $speechHealth = Get-ContainerHealth $speechName
    if ($speechHealth -ne "healthy") {
        $missing += "speech-service-1=$speechHealth"
    }
    for ($index = 1; $index -le $Count; $index++) {
        $name = Get-ComposeContainerName $appProject "backend" $index
        $health = Get-ContainerHealth $name
        if ($health -ne "healthy") {
            $missing += "backend-$index=$health"
        }
    }
    if ($missing.Count -gt 0) {
        throw "Unhealthy HA replicas: $($missing -join ', ')"
    }
    $edge = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$WebPort/health" -TimeoutSec 10
    if ($edge.StatusCode -ne 200) {
        throw "HA edge /health returned $($edge.StatusCode)"
    }
}

Push-Location $nexusDeploy
try {
    switch ($Action) {
        "up" {
            # Build one image at a time. Parallel Go builds can exhaust Docker
            # Desktop on a 2-vCPU developer machine before the stack starts.
            foreach ($service in @(
                "gateway", "auth-service", "user-service", "query-service",
                "processing-worker", "ingestion", "llm-gateway", "workflow-engine",
                "sandbox-execution", "speech-service", "llamaindex", "agent-hub", "web"
            )) {
                Invoke-NexusCompose @("build", $service)
            }
            Invoke-NexusCompose @("up", "-d", "--no-build")
            Push-Location $repoRoot
            try {
                foreach ($service in @("backend", "frontend")) {
                    Invoke-AppCompose @("build", $service)
                }
                Invoke-AppCompose @("up", "-d", "--no-build")
            } finally {
                Pop-Location
            }
            Assert-ReplicaHealth
            Write-Output "HA ready at http://127.0.0.1:$WebPort with $Replicas replica(s) per required service."
        }
        "down" {
            Push-Location $repoRoot
            try {
                Invoke-AppCompose @("down", "--remove-orphans")
            } finally {
                Pop-Location
            }
            Invoke-NexusCompose @("down", "--remove-orphans")
            Write-Output "HA projects stopped; named volumes were preserved."
        }
        "status" {
            & docker ps --filter "name=$nexusProject" --format "{{.Names}}\t{{.Status}}"
            & docker ps --filter "name=$appProject" --format "{{.Names}}\t{{.Status}}"
            Assert-ReplicaHealth
        }
        "verify" {
            Assert-ReplicaHealth
            & python (Join-Path $PSScriptRoot "verify_local_ha.py") --url "http://127.0.0.1:$WebPort"
            if ($LASTEXITCODE -ne 0) { throw "HA functional verification failed" }
        }
        "capacity" {
            $reports = @()
            foreach ($count in @(1, 2)) {
                $env:HA_APP_REPLICAS = [string]$count
                Invoke-NexusCompose @("up", "-d", "--no-build")
                Push-Location $repoRoot
                try {
                    Invoke-AppCompose @("up", "-d", "--no-build")
                } finally {
                    Pop-Location
                }
                Assert-ReplicaHealth -Count $count
                $raw = & python (Join-Path $PSScriptRoot "capacity_local_ha.py") `
                    --url "http://127.0.0.1:$WebPort" --replicas $count --concurrency 4 --seconds 10
                if ($LASTEXITCODE -ne 0) { throw "Capacity run failed at $count replica(s)" }
                $reports += ($raw | ConvertFrom-Json)
            }
            $containers = @()
            $containers += & docker ps --filter "name=$nexusProject" --format "{{.Names}}"
            $containers += & docker ps --filter "name=$appProject" --format "{{.Names}}"
            $stats = @(& docker stats --no-stream --format "{{json .}}" $containers | ForEach-Object { $_ | ConvertFrom-Json })
            $pgConnections = (& docker exec "$nexusProject-postgres-1" psql -U nexusflow -d nexusflow -Atc "SELECT count(*) FROM pg_stat_activity") -join ""
            $redisClients = (& docker exec "$nexusProject-redis-1" redis-cli INFO clients | Select-String "connected_clients") -join ""
            [pscustomobject]@{
                generated_at = (Get-Date).ToUniversalTime().ToString("o")
                capacity = $reports
                container_stats = $stats
                postgres_connections = $pgConnections.Trim()
                redis_clients = $redisClients.Trim()
            } | ConvertTo-Json -Depth 8
        }
        "rolling" {
            $drillArgs = @(
                (Join-Path $PSScriptRoot "ha_fault_drill.py"),
                "--url", "http://127.0.0.1:$WebPort",
                "--action", "rolling"
            )
            if ($Targets.Count -gt 0) {
                $drillArgs += "--targets"
                $drillArgs += $Targets
            }
            & python @drillArgs
            if ($LASTEXITCODE -ne 0) { throw "Rolling replacement drill failed" }
        }
        "redis-fault" {
            & python (Join-Path $PSScriptRoot "ha_fault_drill.py") `
                --url "http://127.0.0.1:$WebPort" --action redis
            if ($LASTEXITCODE -ne 0) { throw "Redis fault drill failed" }
        }
    }
} finally {
    Pop-Location
}
