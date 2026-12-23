#!/usr/bin/env sh
# Быстрая установка kz-osint-sources на чистых macOS и Linux (без Git, без Python и без Homebrew).
# Запуск одной строкой в Терминале:
#   curl -fsSL https://raw.githubusercontent.com/FOREQ/kz-osint-sources/main/setup.sh | sh

set -eu

INSTALL_DIR="${KZ_OSINT_DIR:-$HOME/kz-osint-sources}"
TAR_URL="https://github.com/FOREQ/kz-osint-sources/archive/refs/heads/main.tar.gz"
TMP_ROOT="$(mktemp -d 2>/dev/null || mktemp -d -t kz-osint)"
cleanup() {
  rm -rf "$TMP_ROOT"
}
trap cleanup EXIT

echo "=== kz-osint-sources: быстрая установка ==="
echo "Папка установки: $INSTALL_DIR"
echo "Скачиваю последнюю версию с GitHub..."
curl -fsSL "$TAR_URL" -o "$TMP_ROOT/main.tar.gz"

echo "Распаковываю архив..."
tar -xzf "$TMP_ROOT/main.tar.gz" -C "$TMP_ROOT"
EXTRACTED="$TMP_ROOT/kz-osint-sources-main"
if [ ! -d "$EXTRACTED" ]; then
  echo "Ошибка: не найдена распакованная папка kz-osint-sources-main" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
# Обновляем файлы репозитория, сохраняя существующее .venv
for item in "$EXTRACTED"/* "$EXTRACTED"/.[!.]*; do
  [ -e "$item" ] || continue
  base="$(basename "$item")"
  [ "$base" = ".venv" ] && continue
  rm -rf "$INSTALL_DIR/$base"
  mv "$item" "$INSTALL_DIR/$base"
done

exec bash "$INSTALL_DIR/install.sh" "$@"
