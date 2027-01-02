#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
for file in ./*.sh; do
    bash -n "$file"
done
bash agent-bridge.sh --help >/dev/null
bash telegram-bridge.sh --help >/dev/null
python3 -I -B -m unittest discover -b -v
# The alien program is Rust. CI must test it; a machine without cargo can still
# work on the rest.
if command -v cargo >/dev/null 2>&1; then
    cargo test --release --locked --manifest-path alien/Cargo.toml
elif [ -n "${CI:-}" ]; then
    echo "cargo is missing: the alien program was not tested." >&2
    exit 1
else
    echo "SKIPPED: the alien program's tests. cargo is not installed." >&2
fi
