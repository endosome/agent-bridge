#!/usr/bin/env bash
# Works both from a checkout and as `curl -fsSL .../chat.sh | bash`.
set -eu

# Pin the package to the same commit the launcher came from:
#   curl -fsSL .../<sha>/chat.sh | AGENT_BRIDGE_REF=<sha> bash
BASE=${AGENT_BRIDGE_BASE:-https://raw.githubusercontent.com/endosome/agent-bridge}
REF=${AGENT_BRIDGE_REF:-main}
RAW=${AGENT_BRIDGE_RAW:-$BASE/$REF}
MODULES="__init__.py api.py cli.py core.py telegram.py"

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd) || here=
if [ -n "$here" ] && [ -f "$here/chat/cli.py" ]; then
    root=$here
    tmp=
else
    # Piped from curl: only this file exists, so fetch the package next to it.
    command -v curl >/dev/null 2>&1 || { echo "curl is required to bootstrap." >&2; exit 1; }
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/agent-bridge.XXXXXX")
    # Clean up on Ctrl+C and on a dropped terminal too, not only on a clean exit.
    trap 'rm -rf -- "'"$tmp"'"' EXIT HUP INT TERM
    root=$tmp
    mkdir -p -- "$root/chat"
    for module in $MODULES; do
        curl -fsSL -o "$root/chat/$module" "$RAW/chat/$module" ||
            { echo "Download failed: chat/$module" >&2; exit 1; }
    done
fi

cd -- "$root"
# A piped script leaves stdin on the pipe, and the wizard needs a terminal. Give the
# terminal to python only: bash is still reading this script from fd 0.
if [ -t 0 ]; then
    exec 3<&0
elif ! { exec 3</dev/tty; } 2>/dev/null; then
    exec 3<&0
fi

status=0
python3 -I -B -c 'import sys; sys.path.insert(0, "."); from chat.cli import main; sys.exit(main())' "$@" <&3 || status=$?
exit "$status"
