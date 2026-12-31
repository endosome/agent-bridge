#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
for file in ./*.sh; do
    bash -n "$file"
done
bash agent-bridge.sh --help >/dev/null
bash telegram-bridge.sh --help >/dev/null
python3 -I -B -m unittest discover -b -v
