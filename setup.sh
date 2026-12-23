#!/usr/bin/env sh
# Быстрая установка kz-osint-sources на чистых macOS и Linux (без Git, без Python и без Homebrew).
# Запуск одной строкой в Терминале:
#   curl -fsSL https://raw.githubusercontent.com/FOREQ/kz-osint-sources/main/setup.sh | sh

set -eu

START_TS="$(date +%s)"
export KZ_OSINT_SETUP_TS="$START_TS"

INSTALL_DIR="${KZ_OSINT_DIR:-$HOME/kz-osint-sources}"
TAR_URL="https://github.com/FOREQ/kz-osint-sources/archive/refs/heads/main.tar.gz"
TMP_ROOT="$(mktemp -d 2>/dev/null || mktemp -d -t kz-osint)"
cleanup() {
  rm -rf "$TMP_ROOT"
}
trap cleanup EXIT

echo ""
echo "============================================================"
echo "  kz-osint-sources: быстрая установка"
echo "============================================================"
echo "Папка установки: $INSTALL_DIR"
echo ""

echo "[1/6] Скачиваю последнюю версию с GitHub..."
curl -fL --progress-bar "$TAR_URL" -o "$TMP_ROOT/main.tar.gz"
echo "      Архив загружен."

echo "[2/6] Распаковываю архив..."
tar -xzf "$TMP_ROOT/main.tar.gz" -C "$TMP_ROOT"
EXTRACTED="$TMP_ROOT/kz-osint-sources-main"
if [ ! -d "$EXTRACTED" ]; then
  echo "Ошибка: не найдена распакованная папка kz-osint-sources-main" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
for item in "$EXTRACTED"/* "$EXTRACTED"/.[!.]*; do
  [ -e "$item" ] || continue
  base="$(basename "$item")"
  [ "$base" = ".venv" ] && continue
  rm -rf "$INSTALL_DIR/$base"
  mv "$item" "$INSTALL_DIR/$base"
done
echo "      Распаковано."

exec bash "$INSTALL_DIR/install.sh" "$@"
