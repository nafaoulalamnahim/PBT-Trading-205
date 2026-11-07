#!/bin/bash

cd "$(dirname "$0")" || exit 1

if [ ! -x .venv/bin/python3 ]; then
    echo "First run: setting up Python environment..."
    python3 -m venv .venv || { echo "Python 3 is required."; read -r; exit 1; }
fi
# quick when everything is installed; picks up new requirements (e.g. waitress)
.venv/bin/pip install -q -r requirements.txt || { echo "pip install failed."; read -r; exit 1; }

.venv/bin/python3 start.py --online
