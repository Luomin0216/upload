#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  secret="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
  sed -i "s/replace-with-random-32-char-secret/$secret/" .env
fi
mkdir -p data
chmod 700 data
if [[ "${1:-}" == "--with-agent" ]]; then
  docker build -f deploy/runner.Dockerfile -t gitcode-issue-agent-runner:local .
fi
echo "Ready. Start: ./start.sh"
