#!/bin/zsh
set -e
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python run.py --dashboard --input-source google --open-dashboard
fi
exec python3 run.py --dashboard --input-source google --open-dashboard
