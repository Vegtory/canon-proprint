#!/bin/zsh
# Start ProPrint (opens in your browser at http://127.0.0.1:8765)
cd "${0:A:h}"
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q pillow numpy tifffile flask; }
exec .venv/bin/python -m proprint.app "$@"
