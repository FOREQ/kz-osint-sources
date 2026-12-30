#!/usr/bin/env bash
# Обновление kz-osint-sources на macOS и Linux двойным кликом или запуском в Терминале.
# Сохраняет .venv и обновляет модули, конфиги и SKILL.md во всех найденных клиентах.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
export KZ_OSINT_DIR="$SCRIPT_DIR"

TMP_SETUP="$(mktemp "${TMPDIR:-/tmp}/kz-osint-update.XXXXXX")"
cp "$SCRIPT_DIR/setup.sh" "$TMP_SETUP"

sh "$TMP_SETUP" "$@"
RC=$?

rm -f "$TMP_SETUP"
echo ""
if [ -t 0 ]; then
  read -r -p "Нажмите Enter, чтобы закрыть окно..." _ || true
fi
exit "$RC"
