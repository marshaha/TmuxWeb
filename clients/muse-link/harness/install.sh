#!/bin/bash
# macmini 上一次性安装 muse-harness（不登录、不启动服务）。
set -euo pipefail
cd "$(dirname "$0")"
HOME_DIR="${MUSE_HARNESS_HOME:-$HOME/.muse-harness}"
mkdir -p "$HOME_DIR/profile"
chmod 700 "$HOME_DIR" "$HOME_DIR/profile"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade playwright
# 优先用系统 Chrome（harness channel=chrome）；没有才下载 Chromium。
if [ ! -d "/Applications/Google Chrome.app" ]; then
  .venv/bin/playwright install chromium
fi
echo "installed. next: .venv/bin/python harness.py login"
