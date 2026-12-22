[CmdletBinding()]
param(
    [switch]$Stop
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$BackendDir = Join-Path $ProjectRoot "backend"
$FrontendDir = Join-Path $ProjectRoot "frontend"
$EnvFile = Join-Path $BackendDir ".env"
$PythonEnv = Join-Path $BackendDir ".venv\Scripts\python.exe"

function Write-Step([string]$Message) {
    Write-Host "`n==> $Message" -ForegroundColor Cyan
}

function Get-EnvValue([string]$Name, [string]$Default = "") {
    if (-not (Test-Path -LiteralPath $EnvFile)) { return $Default }
    $line = Get-Content -LiteralPath $EnvFile | Where-Object { $_ -match "^\s*$([regex]::Escape($Name))=" } | Select-Object -Last 1
    if (-not $line) { return $Default }
    $value = ($line -split "=", 2)[1].Trim()
    if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    return $value
}

function Set-EnvValue([string]$Name, [string]$Value) {
    $lines = if (Test-Path -LiteralPath $EnvFile) { @(Get-Content -LiteralPath $EnvFile) } else { @() }
    $pattern = "^\s*$([regex]::Escape($Name))="
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pattern) { $lines[$i] = "$Name=$Value"; $found = $true }
    }
    if (-not $found) { $lines += "$Name=$Value" }
    Set-Content -LiteralPath $EnvFile -Value $lines -Encoding utf8
}

function Test-LocalPort([int]$Port) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    $started = $false
    try { $listener.Start(); $started = $true; return $true }
    catch { return $false }
    finally { if ($started) { $listener.Stop() } }
}

function Get-FreeLocalPort([int]$Preferred) {
    for ($candidate = $Preferred; $candidate -lt ($Preferred + 100); $candidate++) {
        if (Test-LocalPort $candidate) { return $candidate }
    }
    throw "No free localhost port found near $Preferred. Set another port in backend/.env."
}

function Set-DatabasePort([int]$Port) {
    $value = Get-EnvValue "DATABASE_URL"
    $updated = [regex]::Replace($value, '(@(?:localhost|127\.0\.0\.1):)\d+(/)', [System.Text.RegularExpressions.MatchEvaluator]{
        param($match)
        return $match.Groups[1].Value + $Port + $match.Groups[2].Value
    })
    Set-EnvValue "DATABASE_URL" $updated
}

function Set-MongoPort([int]$Port) {
    $value = Get-EnvValue "MONGO_URL"
    $updated = [regex]::Replace($value, '(mongodb://(?:localhost|127\.0\.0\.1):)\d+', [System.Text.RegularExpressions.MatchEvaluator]{
        param($match)
        return $match.Groups[1].Value + $Port
    })
    Set-EnvValue "MONGO_URL" $updated
}

function Assert-LoopbackBinding([string]$Name, [int]$ContainerPort, [int]$HostPort) {
    $binding = & docker port $Name "$ContainerPort/tcp" 2>$null
    if ($LASTEXITCODE -ne 0 -or "$binding" -notmatch "^127\.0\.0\.1:$HostPort$") {
        throw "Existing container '$Name' is not bound to 127.0.0.1:$HostPort. Run .\run_project.ps1 -Stop, then rerun setup; named data volumes will be preserved."
    }
}

function Test-ContainerRunning([string]$Name) {
    try {
        $state = & docker inspect --format '{{.State.Running}}' $Name 2>$null
        return ($LASTEXITCODE -eq 0 -and "$state".Trim() -eq "true")
    } catch { return $false }
}

function Stop-Project {
    Write-Step "Stopping DarkTrace app processes and local services"
    foreach ($entry in @(
        @{ Path = (Join-Path $BackendDir "server.pid"); Expected = 'uvicorn.*dev_server:app' },
        @{ Path = (Join-Path $FrontendDir "server.pid"); Expected = 'vite(?:\.js)?(?:\s|$)' }
    )) {
        $pidFile = $entry.Path
        if (Test-Path -LiteralPath $pidFile) {
            $processId = 0
            [void][int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$processId)
            $process = if ($processId -gt 0) { Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue } else { $null }
            if ($process -and $process.CommandLine -match $entry.Expected) {
                Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
            } elseif ($process) {
                Write-Warning "PID file $pidFile points to an unrelated process; it was left running."
            }
            Remove-Item -LiteralPath $pidFile -Force
        }
    }
    foreach ($name in @("darktrace-tor", "darktrace-minio", "darktrace-mongo", "darktrace-postgres")) {
        try { & docker stop $name 2>&1 | Out-Null } catch { }
    }
    Write-Host "Stopped. Persistent Docker volumes were kept." -ForegroundColor Green
}

function Ensure-Container([string]$Name, [string[]]$RunArguments) {
    $inspectStatus = 1
    try {
        $null = & docker container inspect $Name 2>&1
        $inspectStatus = $LASTEXITCODE
    } catch { $inspectStatus = 1 }
    if ($inspectStatus -eq 0) {
        $running = (& docker inspect --format '{{.State.Running}}' $Name).Trim()
        if ($running -ne "true") {
            # Recreate stopped containers so changed port bindings and settings apply;
            # Docker volumes preserve the database/evidence data.
            & docker rm $Name | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "Could not recreate stopped container '$Name'." }
        } else {
            return
        }
    }
    try { & docker @RunArguments }
    catch { throw "Docker could not start '$Name'. Start Docker Desktop, then rerun this script. Details: $($_.Exception.Message)" }
    if ($LASTEXITCODE -ne 0) { throw "Could not start Docker container '$Name'. Check Docker Desktop and port availability." }
}

function Wait-Tcp([string]$HostName, [int]$Port, [int]$TimeoutSeconds = 90) {
    $until = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $until) {
        $client = [System.Net.Sockets.TcpClient]::new()
        try {
            $async = $client.BeginConnect($HostName, $Port, $null, $null)
            if ($async.AsyncWaitHandle.WaitOne(1000) -and $client.Connected) { return }
        } catch { }
        finally { $client.Dispose() }
        Start-Sleep -Seconds 1
    }
    throw "Timed out waiting for $HostName`:$Port."
}

function Wait-ContainerHealthy([string]$Name, [int]$TimeoutSeconds = 240) {
    $until = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $until) {
        $health = (& docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' $Name 2>$null).Trim()
        if ($health -eq "healthy") { return }
        if ($health -eq "unhealthy") {
            Write-Host "Recent $Name logs:" -ForegroundColor Yellow
            & docker logs --tail 60 $Name
            throw "$Name failed its health check."
        }
        Start-Sleep -Seconds 2
    }
    & docker logs --tail 60 $Name
    throw "$Name did not become healthy within $TimeoutSeconds seconds."
}

function Wait-Http([string]$Url, [int]$TimeoutSeconds = 120) {
    $until = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $until) {
        try { return Invoke-RestMethod -Uri $Url -TimeoutSec 3 } catch { Start-Sleep -Seconds 2 }
    }
    throw "Timed out waiting for $Url. Check the service log files."
}

function Wait-Backend {
    $until = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $until) {
        try {
            $response = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 3
            if ($response.status -eq "ok" -and $response.service -eq "darktrace-development-api") { return $response }
        } catch { }
        Start-Sleep -Seconds 2
    }
    throw "The API/database health check did not become ready. Check backend/server-error.log."
}

if ($Stop) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "Docker CLI is not installed." }
    Stop-Project
    exit 0
}

Write-Step "Checking required tools"
$docker = Get-Command docker -ErrorAction SilentlyContinue
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $docker) { throw "Install Docker Desktop, then rerun this script." }
if (-not $npm) { throw "Install Node.js 22.12 or newer (including npm), then rerun this script." }
$nodeVersion = (& node --version 2>&1).ToString().Trim()
if ($nodeVersion -notmatch '^v(?<major>\d+)\.(?<minor>\d+)\.') { throw "Could not read the Node.js version ($nodeVersion)." }
if ([int]$Matches.major -lt 22 -or ([int]$Matches.major -eq 22 -and [int]$Matches.minor -lt 12)) {
    throw "Node.js 22.12 or newer is required; found $nodeVersion."
}
$dockerStatus = 1
try {
    $null = & docker info 2>&1
    $dockerStatus = $LASTEXITCODE
} catch { $dockerStatus = 1 }
if ($dockerStatus -ne 0) {
    throw "Docker Desktop is not ready. Start Docker Desktop, wait until its engine is running (Linux containers), and rerun .\run_project.ps1."
}

$pythonCommand = Get-Command py -ErrorAction SilentlyContinue
if ($pythonCommand) {
    try {
        $null = & py -3 --version 2>&1
        if ($LASTEXITCODE -eq 0) { $PythonExe = (Get-Command py).Source; $PythonArgs = @("-3") }
    } catch { }
}
if (-not $PythonExe) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonCommand) { throw "Install Python 3.11 or newer, then rerun this script." }
    $pythonVersion = & $pythonCommand.Source --version 2>&1
    if ($pythonVersion -notmatch "Python (?<major>\d+)\.(?<minor>\d+)\.") { throw "Could not read the Python version ($pythonVersion)." }
    if ([int]$Matches.major -ne 3 -or [int]$Matches.minor -lt 11) { throw "Python 3.11+ is required; found $pythonVersion." }
    $PythonExe = $pythonCommand.Source
    $PythonArgs = @()
}

Write-Step "Preparing local-only environment settings"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = [byte[]]::new(32)
    $rng.GetBytes($bytes)
    $jwtSecret = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_')
    $rng.GetBytes($bytes)
    $ingestKey = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+','-').Replace('/','_')
    $rng.GetBytes($bytes)
    $pgPassword = [Convert]::ToHexString($bytes).ToLowerInvariant()
    $rng.GetBytes($bytes)
    $minioSecret = [Convert]::ToHexString($bytes).ToLowerInvariant()
    $rng.Dispose()
    @"
DATABASE_URL=postgresql://darktrace:$pgPassword@localhost:5432/darktrace
MONGO_URL=mongodb://localhost:27017
MONGO_DB=darktrace
JWT_SECRET_KEY=$jwtSecret
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
JWT_ISSUER=darktrace
CORS_ORIGINS=["http://localhost:5173"]
CRAWLER_INGEST_API_KEY=$ingestKey
EVIDENCE_ENDPOINT=localhost:9000
EVIDENCE_ACCESS_KEY=darktrace-local
EVIDENCE_SECRET_KEY=$minioSecret
EVIDENCE_BUCKET=evidence
EVIDENCE_SECURE=false
    EVIDENCE_CONSOLE_PORT=9001
    TOR_SOCKS_PROXY=socks5h://127.0.0.1:9150
"@ | Set-Content -LiteralPath $EnvFile -Encoding utf8
}

if (-not (Get-EnvValue "TOR_SOCKS_PROXY")) { Set-EnvValue "TOR_SOCKS_PROXY" "socks5h://127.0.0.1:9150" }
if (-not (Get-EnvValue "EVIDENCE_CONSOLE_PORT")) { Set-EnvValue "EVIDENCE_CONSOLE_PORT" "9001" }

$databaseUrl = Get-EnvValue "DATABASE_URL"
if ($databaseUrl -notmatch '^postgres(?:ql)?://(?<user>[^:/@]+):(?<password>[^@]+)@(?<host>localhost|127\.0\.0\.1):(?<port>\d+)/(?<database>[^?]+)') {
    throw "This launcher expects a local PostgreSQL DATABASE_URL in backend/.env (example: postgresql://darktrace:password@localhost:5432/darktrace). Your existing file was left unchanged."
}
$pgUser = $Matches.user
$pgPassword = [Uri]::UnescapeDataString($Matches.password)
$pgDatabase = $Matches.database
$pgPort = [int]$Matches.port
$mongoUrl = Get-EnvValue "MONGO_URL" "mongodb://localhost:27017"
if ($mongoUrl -notmatch '^mongodb://(localhost|127\.0\.0\.1)(:(?<port>\d+))?') { throw "This launcher expects local MongoDB in backend/.env. Your existing file was left unchanged." }
$mongoPort = if ($Matches.port) { [int]$Matches.port } else { 27017 }
$evidenceEndpoint = Get-EnvValue "EVIDENCE_ENDPOINT" "localhost:9000"
if ($evidenceEndpoint -notmatch '^(localhost|127\.0\.0\.1):(?<port>\d+)$') { throw "This launcher expects the local S3-compatible object store at localhost:9000 in backend/.env." }
$minioPort = [int]$Matches.port
$minioUser = Get-EnvValue "EVIDENCE_ACCESS_KEY" "darktrace-local"
$minioSecret = Get-EnvValue "EVIDENCE_SECRET_KEY"
if (-not $minioSecret -or $minioSecret -eq "change-this-local-secret") { throw "Set a non-placeholder EVIDENCE_SECRET_KEY in backend/.env." }

$torProxy = Get-EnvValue "TOR_SOCKS_PROXY" "socks5h://127.0.0.1:9150"
if ($torProxy -notmatch '^socks5h?://(?:localhost|127\.0\.0\.1):(?<port>\d+)$') { throw "TOR_SOCKS_PROXY must be a localhost SOCKS URL, for example socks5h://127.0.0.1:9150." }
$torPort = [int]$Matches.port
$consolePort = [int](Get-EnvValue "EVIDENCE_CONSOLE_PORT" "9001")

$mongoImage = $env:DARKTRACE_MONGO_IMAGE
$mongoVolume = "darktrace-mongo-data"
if (-not $mongoImage) {
    $dockerArch = (& docker info --format '{{.Architecture}}').Trim()
    if ($dockerArch -notmatch '^(x86_64|amd64)$') {
        $mongoImage = "mongo:7"
    } else {
        $avxProbe = & docker run --rm --entrypoint sh mongo:7 -c "grep -qw avx /proc/cpuinfo" 2>&1
        $avxProbeStatus = $LASTEXITCODE
        if ($avxProbeStatus -eq 0) {
            $mongoImage = "mongo:7"
        } elseif ("$avxProbe" -match 'daemon|pull access denied|failed to resolve|error response|cannot connect|no such host') {
            throw "Could not check MongoDB AVX support. Docker reported: $avxProbe"
        } else {
            Write-Warning "Docker does not expose AVX to MongoDB. Using MongoDB 4.4 for local development only; it is end-of-life and must not be used for production or sensitive data. Set DARKTRACE_MONGO_IMAGE=mongo:7 after enabling AVX."
            $mongoImage = "mongo:4.4"
            $mongoVolume = "darktrace-mongo-data-legacy44"
        }
    }
}

if (-not (Test-ContainerRunning "darktrace-postgres")) {
    $selected = Get-FreeLocalPort $pgPort
    if ($selected -ne $pgPort) {
        Write-Host "Port $pgPort is occupied; using PostgreSQL port $selected."
        $pgPort = $selected
        Set-DatabasePort $pgPort
    }
} else { Assert-LoopbackBinding "darktrace-postgres" 5432 $pgPort }

if (-not (Test-ContainerRunning "darktrace-mongo")) {
    $selected = Get-FreeLocalPort $mongoPort
    if ($selected -ne $mongoPort) {
        Write-Host "Port $mongoPort is occupied; using MongoDB port $selected."
        $mongoPort = $selected
        Set-MongoPort $mongoPort
    }
} else { Assert-LoopbackBinding "darktrace-mongo" 27017 $mongoPort }

if (-not (Test-ContainerRunning "darktrace-minio")) {
    $selected = Get-FreeLocalPort $minioPort
    if ($selected -ne $minioPort) {
        Write-Host "Port $minioPort is occupied; using RustFS API port $selected."
        $minioPort = $selected
        Set-EnvValue "EVIDENCE_ENDPOINT" "localhost:$minioPort"
    }
    $selected = Get-FreeLocalPort $consolePort
    if ($selected -ne $consolePort) {
        Write-Host "Port $consolePort is occupied; using RustFS console port $selected."
        $consolePort = $selected
        Set-EnvValue "EVIDENCE_CONSOLE_PORT" "$consolePort"
    }
} else {
    Assert-LoopbackBinding "darktrace-minio" 9000 $minioPort
    Assert-LoopbackBinding "darktrace-minio" 9001 $consolePort
}

if (-not (Test-ContainerRunning "darktrace-tor")) {
    $selected = Get-FreeLocalPort $torPort
    if ($selected -ne $torPort) {
        Write-Host "Tor SOCKS port $torPort is occupied; using port $selected."
        $torPort = $selected
        Set-EnvValue "TOR_SOCKS_PROXY" "socks5h://127.0.0.1:$torPort"
    }
} else { Assert-LoopbackBinding "darktrace-tor" 9150 $torPort }

Write-Step "Starting local-only PostgreSQL, MongoDB, RustFS, and Tor containers"
Ensure-Container "darktrace-postgres" @("run", "-d", "--name", "darktrace-postgres", "--restart", "unless-stopped", "-e", "POSTGRES_USER=$pgUser", "-e", "POSTGRES_PASSWORD=$pgPassword", "-e", "POSTGRES_DB=$pgDatabase", "-p", "127.0.0.1:${pgPort}:5432", "-v", "darktrace-postgres-data:/var/lib/postgresql/data", "postgres:16")
Ensure-Container "darktrace-mongo" @("run", "-d", "--name", "darktrace-mongo", "--restart", "unless-stopped", "-p", "127.0.0.1:${mongoPort}:27017", "-v", "${mongoVolume}:/data/db", $mongoImage)
Ensure-Container "darktrace-minio" @("run", "-d", "--name", "darktrace-minio", "--restart", "unless-stopped", "-e", "RUSTFS_ACCESS_KEY=$minioUser", "-e", "RUSTFS_SECRET_KEY=$minioSecret", "-e", "RUSTFS_ADDRESS=:9000", "-e", "RUSTFS_CONSOLE_ADDRESS=:9001", "-e", "RUSTFS_CONSOLE_ENABLE=true", "-p", "127.0.0.1:${minioPort}:9000", "-p", "127.0.0.1:${consolePort}:9001", "-v", "darktrace-evidence-rustfs-data:/data", "rustfs/rustfs:latest", "/data")
$existingTorHealth = & docker inspect --format '{{json .Config.Healthcheck.Test}}' darktrace-tor 2>$null
if ($LASTEXITCODE -eq 0 -and "$existingTorHealth" -notmatch 'check\.torproject\.org/api/ip') {
    & docker rm -f darktrace-tor | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not replace the old Tor proxy health check." }
}
$torHealth = "curl --fail --silent --show-error --socks5-hostname localhost:9150 --max-time 25 https://check.torproject.org/api/ip >/dev/null"
Ensure-Container "darktrace-tor" @("run", "-d", "--name", "darktrace-tor", "--restart", "unless-stopped", "--health-cmd", $torHealth, "--health-interval", "30s", "--health-timeout", "30s", "--health-start-period", "90s", "--health-retries", "3", "-p", "127.0.0.1:${torPort}:9150", "peterdavehello/tor-socks-proxy:latest")
Wait-Tcp "localhost" $pgPort
Wait-Tcp "localhost" $mongoPort
Wait-Tcp "localhost" $minioPort
Wait-Tcp "localhost" $torPort 180
Wait-ContainerHealthy "darktrace-tor"

Write-Step "Installing backend and crawler Python packages"
if (-not (Test-Path -LiteralPath $PythonEnv)) { & $PythonExe @PythonArgs -m venv (Join-Path $BackendDir ".venv") }
if ($LASTEXITCODE -ne 0) { throw "Could not create the backend virtual environment." }
& $PythonEnv -m pip install --disable-pip-version-check -r (Join-Path $BackendDir "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }

Write-Step "Installing frontend packages"
Push-Location $FrontendDir
try { & $npm.Source ci; if ($LASTEXITCODE -ne 0) { throw "npm ci failed." } }
finally { Pop-Location }

Write-Step "Starting the API and initializing its database schemas"
$health = $null
try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 3 } catch { }
if ($health -and ($health.status -ne "ok" -or $health.service -ne "darktrace-development-api")) {
    throw "Port 8000 is serving a different or unhealthy API. Stop that service, then rerun setup."
}
if (-not $health) {
    $serverLog = Join-Path $BackendDir "server.log"
    $serverError = Join-Path $BackendDir "server-error.log"
    $api = Start-Process -FilePath $PythonEnv -ArgumentList @("-m", "uvicorn", "dev_server:app", "--host", "127.0.0.1", "--port", "8000") -WorkingDirectory $BackendDir -WindowStyle Hidden -PassThru -RedirectStandardOutput $serverLog -RedirectStandardError $serverError
    Set-Content -LiteralPath (Join-Path $BackendDir "server.pid") -Value $api.Id -NoNewline
    $health = Wait-Backend
}
if ($health.status -ne "ok") { throw "The API started, but its database health is '$($health.status)'. Check backend/server-error.log." }

Write-Step "Checking the initial administrator account"
Push-Location $BackendDir
try { & $PythonEnv "provision_admin.py" "--if-missing"; if ($LASTEXITCODE -ne 0) { throw "Administrator provisioning failed." } }
finally { Pop-Location }

Write-Step "Starting the frontend"
$frontendHealth = $false
try {
    $frontendResponse = Invoke-WebRequest -Uri "http://127.0.0.1:5173" -TimeoutSec 3
    $frontendHealth = $frontendResponse.Content -match '<title>DarkTrace — Threat Intelligence Platform</title>'
} catch { }
if (-not $frontendHealth) {
    $existingFrontend = $false
    try { $null = Invoke-WebRequest -Uri "http://127.0.0.1:5173" -TimeoutSec 3; $existingFrontend = $true } catch { }
    if ($existingFrontend) { throw "Port 5173 is serving a different website. Stop that service, then rerun setup." }
}
if (-not $frontendHealth) {
    $nodePath = (Get-Command node.exe -ErrorAction Stop).Source
    $viteEntry = Join-Path $FrontendDir "node_modules\vite\bin\vite.js"
    $ui = Start-Process -FilePath $nodePath -ArgumentList @($viteEntry, "--host", "127.0.0.1") -WorkingDirectory $FrontendDir -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $FrontendDir "server.log") -RedirectStandardError (Join-Path $FrontendDir "server-error.log")
    Set-Content -LiteralPath (Join-Path $FrontendDir "server.pid") -Value $ui.Id -NoNewline
    $null = Wait-Http "http://127.0.0.1:5173"
}

Write-Host "`nDarkTrace is running:" -ForegroundColor Green
Write-Host "  Frontend: http://localhost:5173"
Write-Host "  Backend:  http://localhost:8000/docs"
Write-Host "  Object store console: http://localhost:$consolePort"
Write-Host "  Tor SOCKS: socks5h://127.0.0.1:$torPort"
Write-Host "Services are running in the background. Run .\run_project.ps1 -Stop to stop app processes and containers (data volumes remain)."
