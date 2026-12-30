param(
    [string]$Clients = "auto",
    [switch]$NoConfigure,
    [switch]$Offline,
    [switch]$SkipVenv,
    [switch]$SkipCheck,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$StartTime = if ($env:KZ_OSINT_SETUP_T0) {
    try { [datetime]::Parse($env:KZ_OSINT_SETUP_T0) } catch { Get-Date }
} else {
    Get-Date
}

function Show-Bar([int]$Step, [int]$Total, [string]$Text) {
    $pct = [int](($Step * 100) / $Total)
    $filled = [int](($Step * 20) / $Total)
    $bar = ("#" * $filled) + ("." * (20 - $filled))
    $sec = [int]((Get-Date) - $StartTime).TotalSeconds
    Write-Host ""
    Write-Host ("  [{0}] {1,3}%  |  Шаг {2}/{3}: {4} ({5}с)" -f $bar, $pct, $Step, $Total, $Text, $sec) -ForegroundColor Cyan
}

function Ok-Msg([string]$Text) {
    Write-Host "  [OK] $Text" -ForegroundColor Green
}

function Run-WithSpinner([string]$Label, [string]$FilePath, [string[]]$ArgumentList) {
    $frames = @("|", "/", "-", "\")
    $p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -NoNewWindow -PassThru
    $i = 0
    $tStep = Get-Date
    while (-not $p.HasExited) {
        $el = [math]::Round(((Get-Date) - $tStep).TotalSeconds, 1)
        $ch = $frames[$i % $frames.Length]
        Write-Host -NoNewline ("`r  [{0}] {1} ({2:0.0}с)   " -f $ch, $Label, $el) -ForegroundColor Yellow
        Start-Sleep -Milliseconds 150
        $i++
    }
    $p.WaitForExit()
    $el = [math]::Round(((Get-Date) - $tStep).TotalSeconds, 1)
    Write-Host ("`r  [OK] {0} ({1:0.0}с)   " -f $Label, $el) -ForegroundColor Green
    return $p.ExitCode
}

if (-not $env:KZ_OSINT_SETUP_T0) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  KZ OSINT Sources  |  Запуск установки (Windows)" -ForegroundColor Cyan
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

Show-Bar 3 6 "Поиск Python 3.10+"
$BasePython = Find-Python310
$UvExe = Find-Uv

if (-not $BasePython) {
    if ($Offline -or $SkipVenv) {
        Write-Error "Не найден Python 3.10 или новее. Установите: winget install Python.Python.3.12"
        exit 1
    }
    if (-not $UvExe) {
        Write-Host "  [*] Python 3.10+ не найден. Скачиваю быстрый менеджер uv (без прав админа)..." -ForegroundColor Yellow
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
        $UvExe = Find-Uv
    }
    if (-not $UvExe) {
        Write-Error "Не удалось установить uv. Установите Python 3.12 вручную: https://www.python.org/downloads/windows/"
        exit 1
    }
    Ok-Msg "Менеджер uv готов ($UvExe) -> сам поставит Python 3.12"
} else {
    $PyVer = (& $BasePython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()
    Ok-Msg "Python $PyVer найден ($BasePython)"
}

if ($SkipVenv) {
    $VenvPython = $BasePython
} else {
    $VenvDir = Join-Path $RepoRoot ".venv"
    $VenvPython = Join-Path $VenvDir "Scripts\python.exe"
    Show-Bar 4 6 "Изолированная среда .venv"
    if ($UvExe -and -not $BasePython) {
        if (-not (Test-Path $VenvPython)) {
            $rc = Run-WithSpinner "Создаю .venv (Python 3.12 через uv)" $UvExe @("venv", "--python", "3.12", $VenvDir)
            if ($rc -ne 0) { throw "Не удалось создать .venv через uv (код $rc)" }
        } else {
            Ok-Msg ".venv уже готово"
        }
    } else {
        if (-not (Test-Path $VenvPython)) {
            $rc = Run-WithSpinner "Создаю .venv для kz-osint" $BasePython @("-m", "venv", $VenvDir)
            if ($rc -ne 0) { throw "Не удалось создать .venv (код $rc)" }
        } else {
            Ok-Msg ".venv уже готово"
        }
        if (-not (Test-Path $VenvPython)) {
            Write-Error "Не найден интерпретатор $VenvPython"
            exit 1
        }
    }

    if (-not $Offline) {
        $ReqFile = Join-Path $RepoRoot "requirements.txt"
        $StampFile = Join-Path $VenvDir ".requirements.sha256"
        $ReqHash = (Get-FileHash -Algorithm SHA256 -Path $ReqFile).Hash
        $NeedInstall = $true
        if (Test-Path $StampFile) {
            $PrevHash = (Get-Content -Raw -Path $StampFile -ErrorAction SilentlyContinue)
            if ($PrevHash -and ($PrevHash.Trim() -eq $ReqHash)) {
                & $VenvPython -c "import mcp, requests, bs4, openpyxl, pyproj, truststore" 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $NeedInstall = $false
                }
            }
        }
        Show-Bar 5 6 "Проверка 6 библиотек (mcp, законы, БНС, Excel, кадастр ЕГКН, SSL)"
        if (-not $NeedInstall) {
            Ok-Msg "Все 6 библиотек уже актуальны (загрузка из сети не требуется)"
        } else {
            Write-Host "  [*] Подключаем: mcp -> requests/bs4 -> openpyxl -> pyproj -> truststore" -ForegroundColor DarkGray
            if ($UvExe) {
                & $UvExe pip install --python $VenvPython -r $ReqFile
                if ($LASTEXITCODE -ne 0) { throw "Не удалось установить зависимости через uv" }
            } else {
                & $VenvPython -m pip install --disable-pip-version-check --prefer-binary --progress-bar on -r $ReqFile
                if ($LASTEXITCODE -ne 0) { throw "Не удалось установить зависимости через pip" }
            }
            Set-Content -Path $StampFile -Value $ReqHash -Encoding Ascii -NoNewline
            Ok-Msg "Все 6 библиотек установлены!"
        }
    }
}

Show-Bar 6 6 "Проверка MCP-инструментов и подключение к клиентам"
$ListOut = & $VenvPython (Join-Path $RepoRoot "mcp\server.py") --list
$SummaryLine = ($ListOut | Select-Object -Last 1)
Ok-Msg ("MCP-сервер в строю: " + $SummaryLine)

if (-not $Offline -and -not $SkipCheck) {
    Write-Host "  [*] Пингуем живые реестры РК (KASE, Нацбанк, KazNIC)..." -ForegroundColor Yellow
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
Write-Host "  [####################] 100%  |  ГОТОВО за ${TotalSec} сек!" -ForegroundColor Green
Write-Host "  $SummaryLine" -ForegroundColor Green
Write-Host "  Перезапустите ИИ-клиент (Claude / Antigravity / ChatGPT Desktop / Grok)" -ForegroundColor Green
Write-Host "  и задайте любой вопрос по Казахстану!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
