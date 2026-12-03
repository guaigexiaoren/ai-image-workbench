#!/bin/zsh
# 启动流水线（扫描 + 出图 + 审核台）。关闭终端即停止。
set -e
cd "$(dirname "$0")/.."

if [ -f "$HOME/.config/ai-image-pipeline/env" ]; then
  source "$HOME/.config/ai-image-pipeline/env"
fi

PYTHON="${PYTHON:-/opt/homebrew/bin/python3.11}"
exec "$PYTHON" -m app serve "$@"
