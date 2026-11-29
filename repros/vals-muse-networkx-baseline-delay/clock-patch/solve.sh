#!/bin/bash
set -euo pipefail
mkdir -p /app/fast_networkx
cp "$(dirname "$0")/fast_networkx.py" /app/fast_networkx/__init__.py
