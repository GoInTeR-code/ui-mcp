#!/bin/sh
# macOS: ставит зависимости и показывает конфиг для OpenCode.
set -eu
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 не найден. Установите Python 3.10+ (brew install python@3.12)." >&2
  exit 1
fi

echo "Создаём venv в $DIR/.venv"
python3 -m venv "$DIR/.venv"
. "$DIR/.venv/bin/activate"
python -m pip install --upgrade pip
python -m pip install -r "$DIR/requirements-macos.txt"

echo
echo "Проверка окружения:"
python "$DIR/run.py" --diagnostics || true

cat <<EOF

Добавьте в ~/.config/opencode/opencode.jsonc:

  "mcp": {
    "servers": {
      "screen": {
        "type": "local",
        "command": ["$DIR/.venv/bin/python", "$DIR/run.py"]
      }
    }
  }

ВАЖНО: откройте Системные настройки → Конфиденциальность и безопасность →
Доступность и разрешите доступ для приложения, из которого запущен OpenCode
(Terminal / iTerm / VS Code и т.д.), иначе Accessibility API вернёт ok:false.
EOF
