$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = "C:\Program Files\Python314\python.exe"
$ServerScript = Join-Path $ProjectDir "nav_app\server.py"
$Url = "http://127.0.0.1:8765/"
$Port = 8765

if (-not (Test-Path -LiteralPath $PythonExe)) {
    Write-Host "Python not found:" $PythonExe -ForegroundColor Red
    Write-Host "Please update PythonExe in start_nav.ps1."
    pause
    exit 1
}

if (-not (Test-Path -LiteralPath $ServerScript)) {
    Write-Host "Server script not found:" $ServerScript -ForegroundColor Red
    pause
    exit 1
}

$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    Write-Host "Bookmark nav is already running. Opening page:" $Url -ForegroundColor Green
    Start-Process $Url
    exit 0
}

$env:BOOKMARKS_DB_HOST = "192.168.1.111"
$env:BOOKMARKS_DB_PORT = "3306"
$env:BOOKMARKS_DB_USER = "root"
$env:BOOKMARKS_DB_NAME = "bookmarks"
if (-not $env:BOOKMARKS_DB_PASSWORD) {
    $securePassword = Read-Host "MySQL password" -AsSecureString
    $env:BOOKMARKS_DB_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
    )
}

Write-Host "Starting bookmark navigation server..." -ForegroundColor Cyan
Start-Process -FilePath $PythonExe -ArgumentList @($ServerScript) -WorkingDirectory $ProjectDir -WindowStyle Hidden

$ready = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        Invoke-WebRequest -UseBasicParsing "$Url/api/stats" | Out-Null
        $ready = $true
        break
    } catch {
        $ready = $false
    }
}

if ($ready) {
    Write-Host "Started:" $Url -ForegroundColor Green
    Start-Process $Url
} else {
    Write-Host "Startup timed out. Please check database connection or Python packages." -ForegroundColor Yellow
    Write-Host "Manual command:"
    Write-Host "`"$PythonExe`" `"$ServerScript`""
    pause
    exit 1
}
