<#
  Starts the whole platform on Windows:
    1. MT5 bridge   (mt5bridge, needs the MT5 terminal open and logged in)
    2. Backend API  (http://127.0.0.1:8000)
    3. Worker       (hourly scans, signal monitor, news)
    4. Dashboard    (http://localhost:3000)

  Each runs in its own Windows Terminal tab, or its own PowerShell window if Windows Terminal
  is not installed. Close a tab (or press Ctrl+C in it) to stop that part.

  Tokens are read from mt5bridge\.env and backend\.env; nothing secret is stored in this script.
  First run: missing virtual environments and node_modules are installed automatically.

  Usage:  double-click start-all.cmd, or run  powershell -ExecutionPolicy Bypass -File start-all.ps1
          add -SkipInstall to skip the dependency check, -NoBrowser to not open the dashboard.
#>
param([switch]$SkipInstall, [switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$Root     = $PSScriptRoot
$Bridge   = Join-Path $Root 'mt5bridge'
$Backend  = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'

function Say($msg, $color = 'Gray') { Write-Host $msg -ForegroundColor $color }
function Fail($msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; Read-Host 'Press Enter to close'; exit 1 }

function Read-EnvFile($path) {
    $vars = @{}
    if (-not (Test-Path $path)) { return $vars }
    foreach ($line in Get-Content $path) {
        $t = $line.Trim()
        if ($t -eq '' -or $t.StartsWith('#') -or -not $t.Contains('=')) { continue }
        $k, $v = $t.Split('=', 2)
        $v = ($v -split '\s+#', 2)[0].Trim().Trim('"').Trim("'")
        if ($v -ne '') { $vars[$k.Trim()] = $v }
    }
    return $vars
}

function Ensure-Venv($dir) {
    $py = Join-Path $dir '.venv\Scripts\python.exe'
    $req = Join-Path $dir 'requirements.txt'
    $marker = Join-Path $dir '.venv\.installed'
    if (-not (Test-Path $py)) {
        Say "Creating virtual environment in $dir (first run only) ..." 'Cyan'
        # Send tool output to the screen, not into this function's return value.
        & py -m venv (Join-Path $dir '.venv') | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail "could not create a virtual environment in $dir (is Python installed?)" }
    }
    # (Re)install when requirements.txt is newer than the last successful install, e.g. after a git pull.
    if ((-not (Test-Path $marker)) -or ((Get-Item $req).LastWriteTime -gt (Get-Item -Force $marker).LastWriteTime)) {
        Say "Installing Python packages for $dir ..." 'Cyan'
        & $py -m pip install -r $req | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail "pip install failed in $dir" }
        Set-Content -Path $marker -Value (Get-Date -Format o)
    }
    return $py
}

# ------------------------------------------------------------------ checks
Say "Trading Intelligence: starting from $Root" 'Cyan'

if (-not (Test-Path (Join-Path $Bridge '.env')))  { Fail "mt5bridge\.env is missing. Copy mt5bridge\.env.example to mt5bridge\.env and set BRIDGE_TOKEN." }
if (-not (Test-Path (Join-Path $Backend '.env'))) { Fail "backend\.env is missing. Copy backend\.env.example to backend\.env and fill it in." }

$bridgeEnv  = Read-EnvFile (Join-Path $Bridge '.env')
$backendEnv = Read-EnvFile (Join-Path $Backend '.env')
if (-not $bridgeEnv['BRIDGE_TOKEN']) { Fail 'BRIDGE_TOKEN is empty in mt5bridge\.env.' }
if ($backendEnv['MT5_BRIDGE_TOKEN'] -ne $bridgeEnv['BRIDGE_TOKEN']) {
    Fail 'MT5_BRIDGE_TOKEN in backend\.env does not match BRIDGE_TOKEN in mt5bridge\.env.'
}
if (-not $backendEnv['MT5_BRIDGE_URL']) { Say 'Warning: MT5_BRIDGE_URL is empty in backend\.env, so the backend will not use MT5.' 'Yellow' }
if (-not $backendEnv['API_TOKEN'])      { Say 'Warning: API_TOKEN is empty in backend\.env; dashboard actions will be refused.' 'Yellow' }

if (-not (Get-Process -Name terminal64 -ErrorAction SilentlyContinue)) {
    Say 'Warning: the MT5 terminal (terminal64.exe) is not running. Open it and log in, or the bridge will fail.' 'Yellow'
}

if ($SkipInstall) {
    $bridgePy  = Join-Path $Bridge '.venv\Scripts\python.exe'
    $backendPy = Join-Path $Backend '.venv\Scripts\python.exe'
} else {
    $bridgePy  = Ensure-Venv $Bridge
    $backendPy = Ensure-Venv $Backend
    if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { Fail 'Node.js (npm) is not installed. Get the LTS version from nodejs.org.' }
    if (-not (Test-Path (Join-Path $Frontend 'node_modules'))) {
        Say 'Installing dashboard dependencies (npm install) ...' 'Cyan'
        Push-Location $Frontend; & npm install; $code = $LASTEXITCODE; Pop-Location
        if ($code -ne 0) { Fail 'npm install failed.' }
    }
}

# ------------------------------------------------------------------ launch
# The dashboard runs as a production build (faster, and free of dev-server quirks). Rebuild only
# when the source changed since the last build, e.g. after a git pull.
$buildId = Join-Path $Frontend '.next\BUILD_ID'
$needBuild = -not (Test-Path $buildId)
if (-not $needBuild) {
    $built = (Get-Item $buildId).LastWriteTime
    $newer = Get-ChildItem -Recurse -File (Join-Path $Frontend 'src'), (Join-Path $Frontend 'package-lock.json'), (Join-Path $Frontend 'next.config.ts') |
             Where-Object { $_.LastWriteTime -gt $built } | Select-Object -First 1
    $needBuild = [bool]$newer
}
$dashCmd = if ($needBuild) { "Write-Host 'Building the dashboard (about a minute)...'`nnpm run build`nif (`$LASTEXITCODE -eq 0) { npm start }" } else { 'npm start' }

$services = @(
    @{ Title = 'MT5 bridge';  Dir = $Bridge;   Cmd = "& '$bridgePy' bridge.py" },
    @{ Title = 'Backend API'; Dir = $Backend;  Cmd = "& '$backendPy' -m uvicorn app.api.main:app --port 8000" },
    @{ Title = 'Worker';      Dir = $Backend;  Cmd = "& '$backendPy' -m app.worker" },
    @{ Title = 'Dashboard';   Dir = $Frontend; Cmd = $dashCmd }
)

function Start-One($svc) {
    # Encode the command so quotes and semicolons survive Windows Terminal's own parsing.
    $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("`$Host.UI.RawUI.WindowTitle = '$($svc.Title)'`n$($svc.Cmd)"))
    if ($script:UseWT) {
        # A named window: the first call creates it, later calls add tabs to the same window.
        Start-Process wt -ArgumentList @('-w', 'trading-intel', 'new-tab', '--title', "`"$($svc.Title)`"", '-d', "`"$($svc.Dir)`"",
                                         'powershell', '-NoExit', '-EncodedCommand', $enc)
    } else {
        Start-Process powershell -WorkingDirectory $svc.Dir -ArgumentList @('-NoExit', '-EncodedCommand', $enc)
    }
}

$script:UseWT = [bool](Get-Command wt -ErrorAction SilentlyContinue)
Say ("Opening services in " + $(if ($script:UseWT) { 'Windows Terminal tabs' } else { 'separate PowerShell windows' })) 'Cyan'

# Bridge first, and wait until it answers before starting the backend.
Start-One $services[0]
$port = if ($bridgeEnv['BRIDGE_PORT']) { $bridgeEnv['BRIDGE_PORT'] } else { '8765' }
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 2
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri "http://127.0.0.1:$port/health" -Headers @{ 'X-Bridge-Token' = $bridgeEnv['BRIDGE_TOKEN'] }
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if ($ok) { Say 'MT5 bridge is up.' 'Green' } else { Say 'Warning: the MT5 bridge did not answer within 60 s. Check its tab; starting the rest anyway.' 'Yellow' }

foreach ($svc in $services[1..3]) { Start-One $svc; Start-Sleep -Seconds 2 }

# Wait for the API, then open the dashboard.
for ($i = 0; $i -lt 30; $i++) {
    try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri 'http://127.0.0.1:8000/health').StatusCode -eq 200) { Say 'Backend API is up.' 'Green'; break } } catch { }
    Start-Sleep -Seconds 2
}
if (-not $NoBrowser) {
    # Wait for the dashboard (a first build takes a while), then open it.
    for ($i = 0; $i -lt 90; $i++) {
        try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Uri 'http://localhost:3000').StatusCode -eq 200) { break } } catch { }
        Start-Sleep -Seconds 2
    }
    Start-Process 'http://localhost:3000'
}

Say 'All started. Close a tab or press Ctrl+C in it to stop that part. Keep this PC awake during trading hours.' 'Green'
