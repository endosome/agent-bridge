#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
for file in ./*.sh; do
    bash -n "$file"
done
bash chat.sh --help >/dev/null
bash telegram-chat.sh --help >/dev/null
python3 -I -B -m unittest discover -b -v
