# Fast zero-Git zero-Python installer for kz-osint-sources (Windows PowerShell 5.1+).
# Pure ASCII so "irm ... | iex" never hits PowerShell 5.1 UTF-8 decoding issues.
# Never calls "exit" so the user's PowerShell window stays open to read the result.
# Usage:
#   irm https://raw.githubusercontent.com/FOREQ/kz-osint-sources/main/setup.ps1 | iex

$ErrorActionPreference = "Stop"
$t0 = Get-Date

$InstallDir = if ($env:KZ_OSINT_DIR) { $env:KZ_OSINT_DIR.TrimEnd('\', '/') } else { Join-Path $HOME "kz-osint-sources" }
$ZipUrl = "https://github.com/FOREQ/kz-osint-sources/archive/refs/heads/main.zip"
$TmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("kz-osint-setup-" + [guid]::NewGuid().ToString("N"))
$ZipPath = Join-Path $TmpRoot "main.zip"

try {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  KZ OSINT Sources - Quick Setup (Windows)" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "Target folder: $InstallDir" -ForegroundColor DarkGray
    Write-Host ""

    New-Item -ItemType Directory -Force -Path $TmpRoot | Out-Null
    try {
        Write-Host "[1/6] Downloading latest version from GitHub..." -ForegroundColor Yellow
        $curlExe = Get-Command "curl.exe" -ErrorAction SilentlyContinue
        if ($curlExe) {
            & $curlExe.Source -fL --progress-bar $ZipUrl -o $ZipPath
            if ($LASTEXITCODE -ne 0) { throw "Download failed (curl exit $LASTEXITCODE)" }
        } else {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $ProgressPreference = "SilentlyContinue"
            Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing
        }
        $zipMb = [math]::Round((Get-Item $ZipPath).Length / 1MB, 2)
        Write-Host "      Downloaded $zipMb MB OK." -ForegroundColor Green

        Write-Host "[2/6] Extracting archive..." -ForegroundColor Yellow
        $ProgressPreference = "SilentlyContinue"
        Expand-Archive -Path $ZipPath -DestinationPath $TmpRoot -Force
        $Extracted = Join-Path $TmpRoot "kz-osint-sources-main"
        if (-not (Test-Path $Extracted)) {
            throw "Extracted folder kz-osint-sources-main not found"
        }

        if (-not (Test-Path $InstallDir)) {
            New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
        }
        Get-ChildItem -Path $Extracted -Force | ForEach-Object {
            $dest = Join-Path $InstallDir $_.Name
            if ($_.Name -eq ".venv") { return }
            if (Test-Path $dest) {
                Remove-Item -Recurse -Force $dest
            }
            Move-Item -Path $_.FullName -Destination $dest
        }
        Write-Host "      Extracted OK." -ForegroundColor Green
    } finally {
        if (Test-Path $TmpRoot) {
            Remove-Item -Recurse -Force $TmpRoot -ErrorAction SilentlyContinue
        }
    }

    $Installer = Join-Path $InstallDir "install.ps1"
    $env:KZ_OSINT_SETUP_T0 = $t0.ToString("o")
    & powershell -NoProfile -ExecutionPolicy Bypass -File $Installer
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "Setup finished with error code $LASTEXITCODE. See messages above." -ForegroundColor Red
    }
} catch {
    Write-Host ""
    Write-Host "Setup failed: $_" -ForegroundColor Red
}
