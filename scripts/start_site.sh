#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$PROJECT_DIR/.venv/bin/local-anime-library"

if [[ -f "$PROJECT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_DIR/.env"
  set +a
fi

if [[ ! -x "$APP" ]]; then
  echo "未找到项目虚拟环境: $APP" >&2
  echo "请先运行: python3 -m venv .venv && source .venv/bin/activate && pip install -e ." >&2
  exit 1
fi

cd "$PROJECT_DIR"
exec "$APP" \
  --root "$PROJECT_DIR/download" \
  --data-dir "$PROJECT_DIR/data/site" \
  --host "${HOST:-127.0.0.1}" \
  --port "${PORT:-8765}" \
  "$@"
