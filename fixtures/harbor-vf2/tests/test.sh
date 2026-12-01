#!/bin/sh
set -eu
mkdir -p /logs/verifier
if test -s /app/fast_networkx.py; then
    echo 1 > /logs/verifier/reward.txt
else
    echo 0 > /logs/verifier/reward.txt
fi
