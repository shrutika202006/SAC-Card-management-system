# SAC Management System - one-click setup and run (Windows PowerShell 5.1+)
# Usage: double-click start.bat (or run: powershell -ExecutionPolicy Bypass -File start.ps1)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Join-Path $repoRoot "SAC_Management_System"

function Write-Step($number, $text) {
    Write-Host ""
    Write-Host "[$number/5] $text" -ForegroundColor Cyan
}

Write-Host "=============================================" -ForegroundColor DarkBlue
Write-Host "   SAC Management System - Setup and Run" -ForegroundColor White
Write-Host "=============================================" -ForegroundColor DarkBlue

# 1. Latest code
Write-Step 1 "Getting the latest code from GitHub (git pull)..."
Set-Location $repoRoot
if (Get-Command git -ErrorAction SilentlyContinue) {
    git pull
    if ($LASTEXITCODE -ne 0) {
        Write-Host "git pull failed (maybe local changes or a conflict). Continuing with the current code." -ForegroundColor Yellow
    }
} else {
    Write-Host "Git is not installed; skipping update." -ForegroundColor Yellow
}

# 2. Python
Write-Step 2 "Checking Python..."
$python = $null
foreach ($candidate in @("python", "py")) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) { $python = $candidate; break }
}
if (-not $python) {
    Write-Host "Python is not installed. Install Python 3.10 or newer from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run start.bat again." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}
& $python --version

# 3. Virtual environment + packages
Write-Step 3 "Installing required packages (first time takes a few minutes)..."
Set-Location $appDir
$venvPython = Join-Path $appDir ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $python -m venv .venv
}
& $venvPython -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "Package installation failed. Check the internet connection and run start.bat again." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}
Write-Host "Packages are ready." -ForegroundColor Green

# 4. Email (.env) settings for Forgot Password OTP
Write-Step 4 "Checking email settings for Forgot Password (.env)..."
$envFile = Join-Path $appDir ".env"
if (-not (Test-Path $envFile)) { New-Item -ItemType File -Path $envFile | Out-Null }
$envText = Get-Content $envFile -Raw -ErrorAction SilentlyContinue
if ($null -eq $envText) { $envText = "" }
if ($envText -notmatch "(?m)^SMTP_PASSWORD=\S+") {
    Write-Host "Forgot Password OTP emails are sent from sac.by.shrutika20@gmail.com." -ForegroundColor White
    Write-Host "Paste its 16-letter Gmail App Password (spaces are fine), or just press Enter to skip." -ForegroundColor White
    $secure = Read-Host "Gmail App Password" -AsSecureString
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
    $plain = ($plain -replace "\s", "")
    if ($plain.Length -gt 0) {
        $lines = @(
            "SMTP_HOST=smtp.gmail.com",
            "SMTP_PORT=587",
            "SMTP_USERNAME=sac.by.shrutika20@gmail.com",
            "SMTP_PASSWORD=$plain",
            "MAIL_FROM=SAC Portal <sac.by.shrutika20@gmail.com>"
        )
        $kept = ($envText -split "`r?`n") | Where-Object { $_ -and ($_ -notmatch "^(SMTP_HOST|SMTP_PORT|SMTP_USERNAME|SMTP_PASSWORD|MAIL_FROM)=") }
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::WriteAllText($envFile, ((@($kept) + $lines) -join "`n") + "`n", $utf8NoBom)
        Write-Host "Email settings saved in .env (this file is never uploaded to GitHub)." -ForegroundColor Green
    } else {
        Write-Host "Skipped. Forgot Password will use teacher/admin reset until email is set." -ForegroundColor Yellow
    }
} else {
    Write-Host "Email settings found." -ForegroundColor Green
}

# 5. Run
Write-Step 5 "Starting the app..."
Write-Host ""
Write-Host "  Open in browser :  http://127.0.0.1:5000" -ForegroundColor Green
Write-Host "  Admin login     :  admin   / admin@123     (http://127.0.0.1:5000/admin/login)" -ForegroundColor Green
Write-Host "  Teacher login   :  teacher / teacher@123   (http://127.0.0.1:5000/teacher/login)" -ForegroundColor Green
Write-Host "  Stop the app    :  press Ctrl + C in this window" -ForegroundColor Green
Write-Host ""
# Open the browser a few seconds after the server starts.
Start-Process powershell -WindowStyle Hidden -ArgumentList "-NoProfile", "-Command", "Start-Sleep -Seconds 5; Start-Process 'http://127.0.0.1:5000'"
& $venvPython app.py
