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
# Decide what python reads from. bash leaves BASH_SOURCE unset exactly when it is
# reading this script from fd 0 (`curl ... | bash`), and then fd 0 is the script
# itself: handing it over would make python read the rest of this file and send it
# to the group as chat. Set AGENT_BRIDGE_STDIN=ok if you know fd 0 is really input,
# as with `bash -c "$(curl ...)"`.
if [ -n "${BASH_SOURCE[0]+set}" ] || [ "${AGENT_BRIDGE_STDIN:-}" = ok ]; then
    script_on_stdin=
else
    script_on_stdin=yes
fi

# When fd 0 is the caller's own stdin, hand it straight over, terminal or not: a
# redirect from a file or a fifo is how an unattended session is fed, and must
# not be overridden by a terminal that happens to be attached.
if [ -z "$script_on_stdin" ]; then
    exec 3<&0
elif { exec 3</dev/tty; } 2>/dev/null; then
    :
else
    # No terminal and no usable stdin. Run anyway so --help and argument errors
    # still work, but say why nothing can be typed or piped in.
    cat >&2 <<'NOTE'
Note: piping this script into bash leaves no stdin for messages. To send any,
either run it from a file descriptor:
    bash <(curl -fsSL URL/chat.sh) --role worker --peer-id 42 < your-input
or download it first:
    curl -fsSL URL/chat.sh -o chat.sh && bash chat.sh --role worker --peer-id 42
NOTE
    exec 3</dev/null
fi

status=0
python3 -I -B -c 'import sys; sys.path.insert(0, "."); from chat.cli import main; sys.exit(main())' "$@" <&3 || status=$?
exit "$status"
