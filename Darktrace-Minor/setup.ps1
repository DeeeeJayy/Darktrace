$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPath = Join-Path $ProjectRoot '.venv'
$PythonExe = Join-Path $VenvPath 'Scripts\python.exe'
$Requirements = Join-Path $ProjectRoot 'requirements.txt'
$AppFile = Join-Path $ProjectRoot 'app.py'
$TorBundleDirectory = Join-Path $ProjectRoot 'tor_bundle'

Set-Location -LiteralPath $ProjectRoot

function Test-Socks5Listener([int]$Port) {
    $Client = New-Object System.Net.Sockets.TcpClient
    try {
        $Connect = $Client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $Connect.AsyncWaitHandle.WaitOne(800)) { return $false }
        $Client.EndConnect($Connect)
        $Client.ReceiveTimeout = 800
        $Client.SendTimeout = 800
        $Stream = $Client.GetStream()
        $Stream.Write([byte[]](5, 1, 0), 0, 3)
        $Reply = New-Object byte[] 2
        $Read = $Stream.Read($Reply, 0, 2)
        return ($Read -eq 2 -and $Reply[0] -eq 5 -and $Reply[1] -eq 0)
    } catch { return $false }
    finally { $Client.Close() }
}

try {
    if (-not (Test-Path -LiteralPath $PythonExe)) {
        $PyLauncher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
        if ($PyLauncher) {
            Write-Host 'Creating the DarkTrace Python environment...'
            & $PyLauncher.Source -3 -m venv $VenvPath
        } else {
            $PythonCommand = Get-Command 'python.exe' -ErrorAction SilentlyContinue
            if (-not $PythonCommand) {
                throw 'Python 3 was not found. Install Python 3.10 or newer, then run this file again.'
            }
            Write-Host 'Creating the DarkTrace Python environment...'
            & $PythonCommand.Source -m venv $VenvPath
        }
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
    }

    if (-not (Test-Path -LiteralPath $Requirements)) { throw 'requirements.txt is missing from the DarkTrace folder.' }
    if (-not (Test-Path -LiteralPath $AppFile)) { throw 'app.py is missing from the DarkTrace folder.' }

    Write-Host 'Installing DarkTrace dependencies...'
    & $PythonExe -m pip install --disable-pip-version-check -r $Requirements
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check your internet connection and try again.' }

    $TorReady = $false
    $TorPort = 0
    foreach ($CandidatePort in @(9050, 9150)) {
        if (Test-Socks5Listener -Port $CandidatePort) {
            $TorReady = $true
            $TorPort = $CandidatePort
            break
        }
    }

    $BundledTorExe = Get-ChildItem -LiteralPath $TorBundleDirectory -Filter 'tor.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    $ConfiguredTorExe = $env:DARKTRACE_TOR_EXE
    $ConfiguredTorExists = $false
    if (-not [string]::IsNullOrWhiteSpace($ConfiguredTorExe)) { $ConfiguredTorExists = Test-Path -LiteralPath $ConfiguredTorExe }
    if (-not $TorReady -and -not $BundledTorExe -and -not $ConfiguredTorExists) {
        Write-Host 'Tor is not installed locally. Downloading the latest stable Tor Expert Bundle from the official Tor Project site...'
        $DownloadPage = Invoke-WebRequest -Uri 'https://download.torproject.org/tor/' -TimeoutSec 45 -UseBasicParsing
        $BundlePattern = 'https://dist\.torproject\.org/torbrowser/(?<version>\d+(?:\.\d+){1,3})/tor-expert-bundle-windows-x86_64-\k<version>\.tar\.gz'
        $BundleMatch = [regex]::Match($DownloadPage.Content, $BundlePattern)
        if (-not $BundleMatch.Success) { throw 'Could not find the current stable Windows Tor Expert Bundle on the official Tor download page.' }
        $TorArchive = Join-Path $env:TEMP ('darktrace-tor-expert-' + [guid]::NewGuid().ToString() + '.tar.gz')
        try {
            Invoke-WebRequest -Uri $BundleMatch.Value -OutFile $TorArchive -TimeoutSec 180
            New-Item -ItemType Directory -Path $TorBundleDirectory -Force | Out-Null
            $Tar = Get-Command 'tar.exe' -ErrorAction SilentlyContinue
            if (-not $Tar) { throw 'The Windows tar utility was not found. Install a recent Windows release or install Tor Browser yourself.' }
            & $Tar.Source -xzf $TorArchive -C $TorBundleDirectory
            if ($LASTEXITCODE -ne 0) { throw 'Could not extract the Tor Expert Bundle.' }
        } finally {
            if (Test-Path -LiteralPath $TorArchive) { Remove-Item -LiteralPath $TorArchive -Force }
        }
        $BundledTorExe = Get-ChildItem -LiteralPath $TorBundleDirectory -Filter 'tor.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $BundledTorExe) { throw 'The Tor Expert Bundle downloaded, but tor.exe was not found after extraction.' }
        Write-Host "Tor Expert Bundle installed under $TorBundleDirectory." -ForegroundColor Green
    }

    if ($TorReady) {
        Write-Host "Tor SOCKS listener found at 127.0.0.1:$TorPort." -ForegroundColor Green
    } elseif ($BundledTorExe -or $ConfiguredTorExists) {
        Write-Host 'DarkTrace will start its local Tor process when the app launches.' -ForegroundColor Green
    } else {
        Write-Warning 'Tor is not configured. Onion crawling will be unavailable until Tor Browser or a Tor service is running.'
    }

    Write-Host ''
    Write-Host 'Starting DarkTrace at http://127.0.0.1:5000' -ForegroundColor Cyan
    Write-Host 'First run: open http://127.0.0.1:5000/setup to create the administrator account.'
    Write-Host 'Keep this window open. Press Ctrl+C to stop DarkTrace.'
    Write-Host ''
    & $PythonExe $AppFile
    if ($LASTEXITCODE -ne 0) { throw 'DarkTrace stopped with an error. Review the message above.' }
} catch {
    Write-Host "`nSetup could not continue: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Fix the message above, then run setup.ps1 again.'
    exit 1
}
