#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$PROJECT_DIR/.venv/bin/local-anime-library"

if [[ ! -x "$APP" ]]; then
  echo "未找到项目虚拟环境: $APP" >&2
  exit 1
fi

cd "$PROJECT_DIR"
exec "$APP" stop \
  --root "$PROJECT_DIR/download" \
  --data-dir "$PROJECT_DIR/data/site"
