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
$StartTime = if ($env:KZ_OSINT_SETUP_T0) {
    try { [datetime]::Parse($env:KZ_OSINT_SETUP_T0) } catch { Get-Date }
} else {
    Get-Date
}

function Step-Msg([string]$Tag, [string]$Text) {
    $sec = [int]((Get-Date) - $StartTime).TotalSeconds
    Write-Host "[$Tag] $Text  (${sec}s)" -ForegroundColor Yellow
}

function Ok-Msg([string]$Text) {
    Write-Host "      $Text" -ForegroundColor Green
}

if (-not $env:KZ_OSINT_SETUP_T0) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  kz-osint-sources: установка (Windows)" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
}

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

function Find-Uv {
    foreach ($cand in @(
        (Join-Path $HOME ".local\bin\uv.exe"),
        (Join-Path $HOME ".cargo\bin\uv.exe")
    )) {
        if (Test-Path $cand) { return $cand }
    }
    $found = Get-Command "uv" -ErrorAction SilentlyContinue
    if ($found) { return $found.Source }
    return $null
}

Step-Msg "3/6" "Проверка Python 3.10+..."
$BasePython = Find-Python310
$UvExe = Find-Uv

if (-not $BasePython) {
    if ($Offline -or $SkipVenv) {
        Write-Error "Не найден Python 3.10 или новее. Установите: winget install Python.Python.3.12"
        exit 1
    }
    if (-not $UvExe) {
        Write-Host "      Python 3.10+ не найден. Скачиваю быстрый менеджер uv (без прав админа)..." -ForegroundColor Cyan
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
        $UvExe = Find-Uv
    }
    if (-not $UvExe) {
        Write-Error "Не удалось установить uv. Установите Python 3.12 вручную: https://www.python.org/downloads/windows/"
        exit 1
    }
    Ok-Msg "Найден uv: $UvExe (сам поставит Python 3.12 и пакеты)"
} else {
    $PyVer = (& $BasePython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
    Ok-Msg "Найден Python $PyVer ($BasePython)"
}

if ($SkipVenv) {
    $VenvPython = $BasePython
} else {
    $VenvDir = Join-Path $RepoRoot ".venv"
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    Step-Msg "4/6" "Подготовка изолированного окружения .venv..."
    if ($UvExe -and -not $BasePython) {
        if (-not (Test-Path $VenvPython)) {
            & $UvExe venv --python 3.12 $VenvDir
            if ($LASTEXITCODE -ne 0) { throw "Не удалось создать .venv через uv" }
        }
        Ok-Msg ".venv готово (через uv)"
    } else {
        if (-not (Test-Path $VenvPython)) {
            & $BasePython -m venv $VenvDir
        }
        if (-not (Test-Path $VenvPython)) {
            Write-Error "Не найден интерпретатор $VenvPython"
            exit 1
        }
        Ok-Msg ".venv готово"
    }

    if (-not $Offline) {
        Step-Msg "5/6" "Установка 6 библиотек (обычно 15-40 сек, ниже идет живой прогресс)..."
        if ($UvExe) {
            & $UvExe pip install --python $VenvPython -r (Join-Path $RepoRoot "requirements.txt")
            if ($LASTEXITCODE -ne 0) { throw "Не удалось установить зависимости через uv" }
        } else {
            & $VenvPython -m pip install --disable-pip-version-check --prefer-binary --progress-bar on -r (Join-Path $RepoRoot "requirements.txt")
            if ($LASTEXITCODE -ne 0) { throw "Не удалось установить зависимости через pip" }
        }
        Ok-Msg "Все зависимости установлены!"
    }
}

Step-Msg "6/6" "Проверка MCP-инструментов и настройка клиентов..."
$ListOut = & $VenvPython (Join-Path $RepoRoot "mcp\server.py") --list
Ok-Msg ($ListOut | Select-Object -Last 1)

if (-not $Offline -and -not $SkipCheck) {
    Write-Host "      Быстрая проверка связи с госсайтами РК (kase, nbk, nic)..." -ForegroundColor DarkGray
    & $VenvPython (Join-Path $RepoRoot "mcp\selfcheck.py") kase nbk nic
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Часть источников не ответила (возможно, нет сети или вы вне Казахстана)."
    }
}

if (-not $NoConfigure) {
    $CfgArgs = @(
        (Join-Path $RepoRoot "scripts\configure_clients.py"),
        "--repo", $RepoRoot,
        "--python", $VenvPython,
        "--clients", $Clients
    )
    if ($DryRun) { $CfgArgs += "--dry-run" }
    & $VenvPython @CfgArgs
}

$TotalSec = [int]((Get-Date) - $StartTime).TotalSeconds
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  ГОТОВО за ${TotalSec} сек! kz-osint подключен." -ForegroundColor Green
Write-Host "  Полностью закройте ChatGPT Desktop / Claude / Antigravity" -ForegroundColor Green
Write-Host "  (включая иконку в трее справа внизу) и откройте заново." -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
