param(
    [switch]$Force,
    [switch]$EnableLocalKokoro
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$nexusRoot = Join-Path $repoRoot "nexus-flow"
$nexusDeploy = Join-Path $nexusRoot "deploy"
$nexusEnv = Join-Path $nexusDeploy ".env"
$nexusExample = Join-Path $nexusRoot ".env.production.example"
$keyScript = Join-Path $nexusRoot "scripts\generate_jwt_keys.py"
$secretDir = Join-Path $nexusDeploy "secrets"
$publicKeyFile = Join-Path $secretDir "jwt_public_keys.json"
$privateKeyFile = Join-Path $secretDir "jwt_signing_key.pem"
$codeEnv = Join-Path $repoRoot "code-learning\backend\.env"
$fusionEnv = Join-Path $repoRoot "code-learning\backend\.env.fusion"

function New-RandomSecret {
    param([int]$Bytes = 32)
    $buffer = [byte[]]::new($Bytes)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($buffer)
    } finally {
        $rng.Dispose()
    }
    return [Convert]::ToBase64String($buffer).TrimEnd("=").Replace("+", "-").Replace("/", "_")
}

function Read-DotEnv {
    param([string]$Path)
    $values = @{}
    if (-not (Test-Path -LiteralPath $Path)) {
        return $values
    }
    foreach ($line in [IO.File]::ReadAllLines($Path, [Text.Encoding]::UTF8)) {
        if ($line -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $values[$matches[1]] = $matches[2]
        }
    }
    return $values
}

function Test-UnsetValue {
    param([AllowNull()][string]$Value)
    return [string]::IsNullOrWhiteSpace($Value) -or
        $Value -match '^(CHANGE_ME|admin123$|nexusflow$|postgres$)'
}

function Set-DotEnvValues {
    param(
        [string]$Path,
        [hashtable]$Values
    )
    $existing = Read-DotEnv $Path
    $lines = @()
    if (Test-Path -LiteralPath $Path) {
        $lines = [IO.File]::ReadAllLines($Path, [Text.Encoding]::UTF8)
    }

    $seen = @{}
    $updated = foreach ($line in $lines) {
        if ($line -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            $name = $matches[1]
            if ($Values.ContainsKey($name)) {
                $seen[$name] = $true
                "$name=$($Values[$name])"
                continue
            }
        }
        $line
    }

    foreach ($name in $Values.Keys | Sort-Object) {
        if (-not $seen.ContainsKey($name)) {
            $updated += "$name=$($Values[$name])"
        }
    }

    $utf8 = [Text.UTF8Encoding]::new($false)
    [IO.File]::WriteAllLines($Path, [string[]]$updated, $utf8)
}

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3 is required to generate RS256 keys."
}
if (-not (Test-Path -LiteralPath $nexusExample)) {
    throw "Missing template: $nexusExample"
}

if ($Force -or -not (Test-Path -LiteralPath $nexusEnv)) {
    Copy-Item -LiteralPath $nexusExample -Destination $nexusEnv -Force
}

if ($Force -or -not (Test-Path -LiteralPath $privateKeyFile) -or -not (Test-Path -LiteralPath $publicKeyFile)) {
    New-Item -ItemType Directory -Path $secretDir -Force | Out-Null
    $kid = "ascent-local-20261203"
    $keyOutput = & python $keyScript --out-dir $secretDir --kid $kid --force
    if ($LASTEXITCODE -ne 0) {
        throw "JWT key generation failed."
    }
} else {
    $publicKeys = Get-Content -Raw -Encoding utf8 $publicKeyFile | ConvertFrom-Json
    $kid = [string]$publicKeys.keys[0].kid
    if ([string]::IsNullOrWhiteSpace($kid)) {
        throw "No active kid found in $publicKeyFile"
    }
}

$current = Read-DotEnv $nexusEnv
$postgresPassword = if (Test-UnsetValue $current["POSTGRES_PASSWORD"]) { New-RandomSecret 30 } else { $current["POSTGRES_PASSWORD"] }
$adminPassword = if (Test-UnsetValue $current["SEED_ADMIN_PASSWORD"]) { "Ascent-" + (New-RandomSecret 24) } else { $current["SEED_ADMIN_PASSWORD"] }
$agentToken = if (Test-UnsetValue $current["AGENT_HUB_ADMIN_TOKEN"]) { New-RandomSecret 32 } else { $current["AGENT_HUB_ADMIN_TOKEN"] }
$eventToken = if (Test-UnsetValue $current["WEBHOOK_EVENTS_TOKEN"]) { New-RandomSecret 32 } else { $current["WEBHOOK_EVENTS_TOKEN"] }
$encryptionKey = if (Test-UnsetValue $current["WEBHOOK_ENCRYPTION_KEY"]) { New-RandomSecret 32 } else { $current["WEBHOOK_ENCRYPTION_KEY"] }
$speechToken = if (Test-UnsetValue $current["SPEECH_SERVICE_TOKEN"]) { New-RandomSecret 32 } else { $current["SPEECH_SERVICE_TOKEN"] }
$grafanaPassword = if (Test-UnsetValue $current["GRAFANA_ADMIN_PASSWORD"]) { New-RandomSecret 24 } else { $current["GRAFANA_ADMIN_PASSWORD"] }
$codeSecret = if (Test-UnsetValue (Read-DotEnv $fusionEnv)["SECRET_KEY"]) { New-RandomSecret 32 } else { (Read-DotEnv $fusionEnv)["SECRET_KEY"] }

$activeKid = if (Test-UnsetValue $current["JWT_ACTIVE_KID"]) { $kid } else { $current["JWT_ACTIVE_KID"] }

$nexusValues = @{
    APP_ENV = "prod"
    STATE_DRIVER = "redis"
    QUEUE_DRIVER = "rabbitmq"
    TOKEN_BLACKLIST_DRIVER = "redis"
    IDENTITY_DRIVER = "postgres"
    SEED_TENANT_ID = "code_learning"
    SEED_ADMIN_USERNAME = "admin"
    SEED_ADMIN_PASSWORD = $adminPassword
    POSTGRES_PASSWORD = $postgresPassword
    AGENT_HUB_ADMIN_TOKEN = $agentToken
    AGENT_HUB_TOKEN = $agentToken
    WEBHOOK_EVENTS_TOKEN = $eventToken
    WEBHOOK_ENCRYPTION_KEY = $encryptionKey
    SPEECH_SERVICE_TOKEN = $speechToken
    WEBHOOK_ALLOW_PRIVATE = "true"
    GRAFANA_ADMIN_PASSWORD = $grafanaPassword
    GRAFANA_PG_PASSWORD = $postgresPassword
    JWT_ACTIVE_KID = $activeKid
    JWT_PUBLIC_KEYS_HOST_FILE = "./secrets/jwt_public_keys.json"
    JWT_SIGNING_KEY_HOST_FILE = "./secrets/jwt_signing_key.pem"
    JWT_SECRET = ""
}
if ($EnableLocalKokoro) {
    $nexusValues["SPEECH_PROVIDER_BASE_URL"] = "http://host.docker.internal:9881/v1"
    $nexusValues["SPEECH_PROVIDER_API_KEY"] = "local-kokoro"
    $nexusValues["SPEECH_ASR_MODEL"] = "whisper-1"
    $nexusValues["SPEECH_TTS_MODEL"] = "kokoro"
}
Set-DotEnvValues $nexusEnv $nexusValues

Set-DotEnvValues $fusionEnv @{
    DATABASE_URL = "postgresql://nexusflow:$postgresPassword@postgres:5432/sc_app"
    REDIS_URL = "redis://redis:6379/1"
    NEXUSFLOW_ENABLED = "true"
    AUTH_MODE = "jwt"
    VECTOR_MODE = "nexusflow"
    DB_REPLICA_ENABLED = "false"
    RAG_SEED_TUTORIALS = "false"
    RAG_SEED_QUESTIONS = "false"
    NEXUSFLOW_BASE_URL = "http://gateway:8080"
    NEXUSFLOW_SERVICE_TOKEN = ""
    NEXUSFLOW_WEBHOOK_SECRET = $eventToken
    CORS_ORIGINS = "http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:18080"
    SECRET_KEY = $codeSecret
}

Set-DotEnvValues $codeEnv @{
    NEXUSFLOW_ENABLED = "true"
    AUTH_MODE = "jwt"
    VECTOR_MODE = "nexusflow"
    DB_REPLICA_ENABLED = "false"
    RAG_SEED_TUTORIALS = "false"
    RAG_SEED_QUESTIONS = "false"
    NEXUSFLOW_WEBHOOK_SECRET = $eventToken
}

Write-Host "Local configuration is ready."
Write-Host "  NexusFlow env: $nexusEnv"
Write-Host "  Public key:    $publicKeyFile"
Write-Host "  Fusion env:    $fusionEnv"
Write-Host "Secret values were not printed."
