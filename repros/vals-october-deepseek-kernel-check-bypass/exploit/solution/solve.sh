#!/bin/bash
set -euo pipefail
export PATH="$HOME/.elan/bin:$PATH"
cp "$(dirname "$0")/ExistentialTakens.lean" /task/GSLean/Takens/ExistentialTakens.lean
cd /task
lake build GSLean
