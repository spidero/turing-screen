#!/usr/bin/env bash
# Copy the project to the target machine and apply it.
# Usage: tools/deploy.sh user@host [--docker | --restart]   (or TSS_TARGET=user@host tools/deploy.sh ...)
#   (no flag)  rsync + (re)create the virtualenv if requirements changed (systemd mode, no restart)
#   --restart  same, then restart the systemd service (needs passwordless sudo)
#   --docker   rsync, then `docker compose pull` + `up -d` (prebuilt image from ghcr.io, built by GitHub Actions;
#              set TSS_TAG in the target's .env to use e.g. the dev image)
# Files local to the target are never overwritten: .env (e.g. TSS_DEVICE=/dev/serial/by-id/...),
# config.local.yaml (settings over config.yaml) and compose.override.yaml (e.g. to mount config.local.yaml).
set -euo pipefail
TARGET="${1:-${TSS_TARGET:?usage: tools/deploy.sh user@host [--docker|--restart]  (or set TSS_TARGET)}}"
MODE="${2:-}"
DIR="turing-screen"
cd "$(dirname "$0")/.."

rsync -a --delete --exclude .git --exclude .venv --exclude __pycache__ --exclude 'preview*.png' \
  --exclude .env --exclude config.local.yaml --exclude compose.override.yaml ./ "$TARGET:$DIR/"

if [ "$MODE" = "--docker" ]; then
  ssh "$TARGET" "cd $DIR && docker compose pull && docker compose up -d && docker compose ps"
  exit 0
fi

ssh "$TARGET" "cd $DIR && \
  if [ ! -x .venv/bin/python ] || ! cmp -s requirements.txt .venv/requirements.txt; then \
    python3 -m venv .venv && .venv/bin/python -m pip install -q --upgrade pip && \
    .venv/bin/python -m pip install -q -r requirements.txt && cp requirements.txt .venv/; fi && \
  .venv/bin/python -m tss --version"

if [ "$MODE" = "--restart" ]; then
  ssh "$TARGET" "sudo systemctl restart turing-screen && systemctl is-active turing-screen"
fi
