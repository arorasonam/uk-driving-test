#!/bin/zsh
cd "$(dirname "$0")" || exit 1
if [[ ! -x .venv/bin/python ]]; then
  echo 'Project virtual environment not found. Set up the project first.'
  read -r '?Press Enter to close.'
  exit 1
fi
exec .venv/bin/python demo_launcher.py --show-more-demo
