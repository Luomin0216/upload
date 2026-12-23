#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
exec .venv/bin/uvicorn app:app --host 127.0.0.1 --port "${PORT:-8005}" --workers 1
