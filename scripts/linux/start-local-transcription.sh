#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
COMMON_DIR="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)"
export WHISPER_SHORTCUT_ENV_FILE="${WHISPER_SHORTCUT_ENV_FILE:-$(dirname -- "$COMMON_DIR")/env/.env}"
LOCAL_TRANSCRIPTION_MODEL="$(TRANSCRIPTION_PROVIDER=local PYTHONPATH="$ROOT/apps/linux/prototype" /usr/bin/python3 -c 'from transcription_config import load_config; print(load_config().model)')"
export LOCAL_TRANSCRIPTION_MODEL
exec docker compose -f "$ROOT/compose.local.yaml" up -d --build --wait --wait-timeout 180
