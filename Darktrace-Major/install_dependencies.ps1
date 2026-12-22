$ErrorActionPreference = "Stop"

$ProjectDir = $PSScriptRoot
$BackendDir = Join-Path $ProjectDir "backend"
$FrontendDir = Join-Path $ProjectDir "frontend"
$PythonEnvDir = Join-Path $BackendDir ".venv"
$PythonEnv = Join-Path $PythonEnvDir "Scripts\python.exe"

$PythonCommand = Get-Command python -ErrorAction SilentlyContinue
if (-not $PythonCommand) {
    throw "Python was not found. Install Python 3.11 or newer, then rerun this script."
}

$NpmCommand = Get-Command npm -ErrorAction SilentlyContinue
if (-not $NpmCommand) {
    throw "npm was not found. Install Node.js 22.12 or newer, then rerun this script."
}

Write-Host "Creating the backend Python environment if needed..."
if (-not (Test-Path -LiteralPath $PythonEnv)) {
    & $PythonCommand.Source -m venv $PythonEnvDir
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Python virtual environment." }
}

Write-Host "Installing backend and crawler Python packages..."
& $PythonEnv -m pip install --disable-pip-version-check -r (Join-Path $BackendDir "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { throw "Python package installation failed." }

Write-Host "Installing frontend packages from package-lock.json..."
Push-Location $FrontendDir
try {
    & $NpmCommand.Source ci
    if ($LASTEXITCODE -ne 0) { throw "Frontend package installation failed." }
}
finally {
    Pop-Location
}

Write-Host "All project packages are installed."
