#!/usr/bin/env bash
# Copy the project to the Orange Pi and (re)create its virtualenv if requirements changed.
# Usage: tools/deploy.sh [user@host] [--restart]
set -euo pipefail
TARGET="${1:-spider@192.168.0.102}"
DIR="turing-smart-screen-py"
cd "$(dirname "$0")/.."

rsync -a --delete --exclude .git --exclude .venv --exclude __pycache__ --exclude 'preview*.png' \
  ./ "$TARGET:$DIR/"

ssh "$TARGET" "cd $DIR && \
  if [ ! -x .venv/bin/python ] || ! cmp -s requirements.txt .venv/requirements.txt; then \
    python3 -m venv .venv && .venv/bin/pip install -q --upgrade pip && \
    .venv/bin/pip install -q -r requirements.txt && cp requirements.txt .venv/; fi && \
  .venv/bin/python -m tss --version"

if [ "${2:-}" = "--restart" ]; then
  ssh "$TARGET" "sudo systemctl restart turing-smart-screen-py && systemctl is-active turing-smart-screen-py"
fi
