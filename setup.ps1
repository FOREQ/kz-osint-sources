# Быстрая установка kz-osint-sources на чистой Windows (без Git и без Python).
# Запуск одной строкой в PowerShell:
#   irm https://raw.githubusercontent.com/FOREQ/kz-osint-sources/main/setup.ps1 | iex

$ErrorActionPreference = "Stop"

$InstallDir = if ($env:KZ_OSINT_DIR) { $env:KZ_OSINT_DIR } else { Join-Path $HOME "kz-osint-sources" }
$ZipUrl = "https://github.com/FOREQ/kz-osint-sources/archive/refs/heads/main.zip"
$TmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("kz-osint-setup-" + [guid]::NewGuid().ToString("N"))
$ZipPath = Join-Path $TmpRoot "main.zip"

Write-Host "=== kz-osint-sources: быстрая установка (Windows) ==="
Write-Host "Папка установки: $InstallDir"

New-Item -ItemType Directory -Force -Path $TmpRoot | Out-Null
try {
    Write-Host "Скачиваю последнюю версию с GitHub..."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing

    Write-Host "Распаковываю архив..."
    Expand-Archive -Path $ZipPath -DestinationPath $TmpRoot -Force
    $Extracted = Join-Path $TmpRoot "kz-osint-sources-main"
    if (-not (Test-Path $Extracted)) {
        throw "Не найдена распакованная папка kz-osint-sources-main"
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
} finally {
    if (Test-Path $TmpRoot) {
        Remove-Item -Recurse -Force $TmpRoot -ErrorAction SilentlyContinue
    }
}

$Installer = Join-Path $InstallDir "install.ps1"
& powershell -NoProfile -ExecutionPolicy Bypass -File $Installer
exit $LASTEXITCODE
