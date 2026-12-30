#!/usr/bin/env bash
# Быстрая установка kz-osint-sources на macOS и Linux (без PowerShell).
# Использование:
#   ./install.sh                     создать .venv, поставить зависимости, проверить и настроить найденные клиенты
#   ./install.sh --clients all       настроить все клиенты (claude, claude_code, antigravity, codex, grok)
#   ./install.sh --clients claude,codex
#   ./install.sh --no-configure      только .venv и зависимости
#   ./install.sh --offline           без установки из сети и без сетевого selfcheck
#   ./install.sh --skip-venv         использовать системный python3 без создания .venv
#   ./install.sh --dry-run           показать, какие конфиги изменятся, без записи

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OS_NAME="$(uname -s 2>/dev/null || echo Linux)"
ARCH_NAME="$(uname -m 2>/dev/null || echo unknown)"

CLIENTS="auto"
DO_CONFIGURE=1
OFFLINE=0
SKIP_VENV=0
SKIP_CHECK=0
DRY_RUN=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --clients)
      CLIENTS="${2:-auto}"
      shift 2
      ;;
    --clients=*)
      CLIENTS="${1#*=}"
      shift
      ;;
    --no-configure)
      DO_CONFIGURE=0
      shift
      ;;
    --offline)
      OFFLINE=1
      shift
      ;;
    --skip-venv)
      SKIP_VENV=1
      shift
      ;;
    --skip-check)
      SKIP_CHECK=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      sed -n '2,10p' "$0"
      exit 0
      ;;
    *)
      echo "Неизвестный параметр: $1" >&2
      exit 2
      ;;
  esac
done

START_TS="${KZ_OSINT_SETUP_TS:-$(date +%s)}"
step_msg() {
  local tag="$1"
  local msg="$2"
  local num="${tag%%/*}"
  local tot="${tag##*/}"
  local pct=$(( num * 100 / tot ))
  local filled=$(( num * 20 / tot ))
  local empty=$(( 20 - filled ))
  local bar
  bar="$(printf '%*s' "$filled" '' | tr ' ' '#')$(printf '%*s' "$empty" '' | tr ' ' '.')"
  local elapsed=$(( $(date +%s) - START_TS ))
  echo ""
  echo "  [$bar] ${pct}%  |  Шаг $tag: $msg (${elapsed}с)"
}

if [ -z "${KZ_OSINT_SETUP_TS:-}" ]; then
  echo "=== kz-osint-sources: установка ($OS_NAME / $ARCH_NAME) ==="
fi

is_good_python() {
  local cand="$1"
  [ -n "$cand" ] || return 1
  if [ ! -x "$cand" ] && ! command -v "$cand" >/dev/null 2>&1; then
    return 1
  fi
  "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1
}

find_python() {
  local cand
  if [ -n "${KZ_OSINT_PYTHON:-}" ] && is_good_python "$KZ_OSINT_PYTHON"; then
    echo "$KZ_OSINT_PYTHON"
    return 0
  fi
  for cand in \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 \
    python3.14 python3.13 python3.12 python3.11 python3.10 python3 python
  do
    if is_good_python "$cand"; then
      if [ -x "$cand" ]; then
        echo "$cand"
      else
        command -v "$cand"
      fi
      return 0
    fi
  done
  return 1
}

find_uv() {
  local cand
  for cand in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [ -x "$cand" ]; then
      echo "$cand"
      return 0
    fi
  done
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  return 1
}

step_msg "3/6" "Проверка Python 3.10+..."
BASE_PYTHON=""
UV_BIN="$(find_uv || true)"
if BASE_PYTHON="$(find_python)"; then
  PY_VER="$("$BASE_PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")"
  echo "      Python: $BASE_PYTHON ($PY_VER)"
else
  if [ "$OFFLINE" -eq 1 ] || [ "$SKIP_VENV" -eq 1 ]; then
    echo "Ошибка: не найден Python 3.10 или новее." >&2
    if [ "$OS_NAME" = "Darwin" ]; then
      echo "На macOS установите Python: brew install python   или с https://www.python.org/downloads/macos/" >&2
    else
      echo "На Linux установите Python: sudo apt install -y python3 python3-venv python3-pip" >&2
    fi
    exit 1
  fi
  if [ -z "$UV_BIN" ]; then
    echo "      Python 3.10+ не найден. Скачиваю быстрый менеджер uv (без sudo и Homebrew)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    UV_BIN="$(find_uv || true)"
  fi
  if [ -z "$UV_BIN" ]; then
    echo "Ошибка: не удалось установить uv. Установите Python 3.12 с https://www.python.org/downloads/" >&2
    exit 1
  fi
  echo "      Использую uv: $UV_BIN (сам скачает Python 3.12 и пакеты)"
fi

if [ "$SKIP_VENV" -eq 1 ]; then
  VENV_PYTHON="$BASE_PYTHON"
else
  VENV_DIR="$SCRIPT_DIR/.venv"
  step_msg "4/6" "Подготовка изолированного окружения .venv..."
  if [ -n "$UV_BIN" ] && [ -z "$BASE_PYTHON" ]; then
    if [ ! -x "$VENV_DIR/bin/python" ] && [ ! -x "$VENV_DIR/Scripts/python.exe" ]; then
      "$UV_BIN" venv --python 3.12 "$VENV_DIR"
    fi
  elif [ ! -d "$VENV_DIR" ]; then
    "$BASE_PYTHON" -m venv "$VENV_DIR"
  fi
  if [ -x "$VENV_DIR/bin/python" ]; then
    VENV_PYTHON="$VENV_DIR/bin/python"
  elif [ -x "$VENV_DIR/Scripts/python.exe" ]; then
    VENV_PYTHON="$VENV_DIR/Scripts/python.exe"
  else
    echo "Ошибка: не найден интерпретатор внутри $VENV_DIR" >&2
    exit 1
  fi
  echo "      .venv готово."
  if [ "$OFFLINE" -eq 0 ]; then
    REQ_FILE="$SCRIPT_DIR/requirements.txt"
    STAMP_FILE="$VENV_DIR/.requirements.sha256"
    REQ_HASH="$("$VENV_PYTHON" -c "import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())" "$REQ_FILE")"
    NEED_INSTALL=1
    if [ -f "$STAMP_FILE" ] && [ "$(cat "$STAMP_FILE" 2>/dev/null || true)" = "$REQ_HASH" ]; then
      if "$VENV_PYTHON" -c "import mcp, requests, bs4, openpyxl, pyproj, truststore" >/dev/null 2>&1; then
        NEED_INSTALL=0
      fi
    fi
    step_msg "5/6" "Проверка 6 библиотек (при обновлении пропускается, если зависимости не менялись)..."
    if [ "$NEED_INSTALL" -eq 0 ]; then
      echo "      Все зависимости уже актуальны (загрузка из сети не требуется)."
    else
      if [ -n "$UV_BIN" ]; then
        "$UV_BIN" pip install --python "$VENV_PYTHON" -r "$REQ_FILE"
      else
        "$VENV_PYTHON" -m pip install --disable-pip-version-check --prefer-binary --progress-bar on -r "$REQ_FILE"
      fi
      printf '%s' "$REQ_HASH" > "$STAMP_FILE"
      echo "      Все зависимости установлены."
    fi
  fi
fi

step_msg "6/6" "Проверка MCP-инструментов и настройка клиентов..."
TOOL_SUMMARY="$("$VENV_PYTHON" "$SCRIPT_DIR/mcp/server.py" --list | tail -n 1)"
echo "      $TOOL_SUMMARY"

if [ "$OFFLINE" -eq 0 ] && [ "$SKIP_CHECK" -eq 0 ]; then
  echo "      Быстрая проверка сети (kase, nbk, nic)..."
  "$VENV_PYTHON" "$SCRIPT_DIR/mcp/selfcheck.py" kase nbk nic || echo "Предупреждение: часть источников не ответила (возможно, вы вне Казахстана или нет сети)."
fi

if [ "$DO_CONFIGURE" -eq 1 ]; then
  CFG_ARGS=(--repo "$SCRIPT_DIR" --python "$VENV_PYTHON" --clients "$CLIENTS")
  if [ "$DRY_RUN" -eq 1 ]; then
    CFG_ARGS+=(--dry-run)
  fi
  KZ_OSINT_OS="$OS_NAME" "$VENV_PYTHON" "$SCRIPT_DIR/scripts/configure_clients.py" "${CFG_ARGS[@]}"
fi

TOTAL_SEC=$(( $(date +%s) - START_TS ))
echo ""
echo "============================================================"
echo "  [####################] 100%  |  ГОТОВО за ${TOTAL_SEC} сек!"
echo "  $TOOL_SUMMARY"
echo "  Перезапустите Claude Desktop / Claude Code / Antigravity / ChatGPT Desktop / Grok."
echo "============================================================"
