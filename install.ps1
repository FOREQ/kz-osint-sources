param(
    [string]$Clients = "auto",
    [switch]$NoConfigure,
    [switch]$Offline,
    [switch]$SkipVenv,
    [switch]$SkipCheck,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== kz-osint-sources: установка (Windows) ==="

function Find-Python310 {
    $candidates = @()
    if ($env:KZ_OSINT_PYTHON) { $candidates += $env:KZ_OSINT_PYTHON }
    foreach ($cmd in @("python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -notlike "*WindowsApps*") {
            $candidates += $found.Source
        }
    }
    $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $exe = & py -3 -c "import sys; print(sys.executable)" 2>$null
            if ($exe) { $candidates += $exe.Trim() }
        } catch {}
    }
    foreach ($cand in ($candidates | Select-Object -Unique)) {
        try {
            & $cand -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $cand }
        } catch {}
    }
    return $null
}

$BasePython = Find-Python310
if (-not $BasePython) {
    Write-Error "Не найден Python 3.10 или новее. Установите: winget install Python.Python.3.12"
    exit 1
}

$PyVer = (& $BasePython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
Write-Host "Python: $BasePython ($PyVer)"

if ($SkipVenv) {
    $VenvPython = $BasePython
} else {
    $VenvDir = Join-Path $RepoRoot ".venv"
    if (-not (Test-Path $VenvDir)) {
        Write-Host "Создаю виртуальное окружение .venv..."
        & $BasePython -m venv $VenvDir
    }
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        Write-Error "Не найден интерпретатор $VenvPython"
        exit 1
    }
    if (-not $Offline) {
        Write-Host "Устанавливаю зависимости из requirements.txt..."
        & $VenvPython -m pip install --disable-pip-version-check -q -r (Join-Path $RepoRoot "requirements.txt")
    }
}

Write-Host "Проверяю список MCP-инструментов..."
$ListOut = & $VenvPython (Join-Path $RepoRoot "mcp\server.py") --list
Write-Host ($ListOut | Select-Object -Last 1)

if (-not $Offline -and -not $SkipCheck) {
    Write-Host "Быстрая проверка сети (kase, nbk, nic)..."
    & $VenvPython (Join-Path $RepoRoot "mcp\selfcheck.py") kase nbk nic
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Часть источников не ответила (возможно, нет сети или вы вне Казахстана)."
    }
}

if (-not $NoConfigure) {
    Write-Host "Настраиваю MCP-клиенты (--clients $Clients)..."
    $CfgArgs = @(
        (Join-Path $RepoRoot "scripts\configure_clients.py"),
        "--repo", $RepoRoot,
        "--python", $VenvPython,
        "--clients", $Clients
    )
    if ($DryRun) { $CfgArgs += "--dry-run" }
    & $VenvPython @CfgArgs
}

Write-Host "Готово. Перезапустите Claude Desktop / Antigravity / ChatGPT Desktop / Grok, чтобы подхватить kz-osint."
