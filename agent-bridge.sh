#!/usr/bin/env bash
# Works both from a checkout and as `curl -fsSL .../agent-bridge.sh | bash`.
set -eu

# Pin the package to the same commit the launcher came from:
#   curl -fsSL .../<sha>/agent-bridge.sh | AGENT_BRIDGE_REF=<sha> bash
BASE=${AGENT_BRIDGE_BASE:-https://raw.githubusercontent.com/endosome/agent-bridge}
REF=${AGENT_BRIDGE_REF:-main}
RAW=${AGENT_BRIDGE_RAW:-$BASE/$REF}
MODULES="__init__.py api.py alien.py cli.py core.py tailcat.py telegram.py"

# bash leaves BASH_SOURCE unset exactly when it is reading this script from fd 0
# (`curl ... | bash`). Two things follow: fd 0 is the script, not input, and
# "the directory the script is in" is really just the current directory, whose
# contents nobody vouched for. Set AGENT_BRIDGE_STDIN=ok to assert that fd 0 is
# input after all, as with `bash -c "$(curl ...)"`.
if [ -n "${BASH_SOURCE[0]+set}" ]; then
    script_on_stdin=
else
    script_on_stdin=yes
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd) || here=
# A piped run always fetches: running ./agent_bridge/cli.py from whatever directory the
# caller happened to be in would hand the token to code that came from there.
# A launcher of yours, saved where others can write (/tmp), must not run a
# package somebody else put beside it.
if [ -z "$script_on_stdin" ] && [ -n "$here" ] && [ -f "$here/agent_bridge/cli.py" ] &&
        [ -O "${BASH_SOURCE[0]:-$0}" ] && [ ! -O "$here/agent_bridge/cli.py" ]; then
    echo "Refusing to run: $here/agent_bridge belongs to another user." >&2
    exit 1
fi
if [ -z "$script_on_stdin" ] && [ -n "$here" ] && [ -f "$here/agent_bridge/cli.py" ]; then
    root=$here
    tmp=
else
    # Piped from curl: only this file exists, so fetch the package next to it.
    command -v curl >/dev/null 2>&1 || { echo "curl is required to bootstrap." >&2; exit 1; }
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/agent-bridge.XXXXXX")
    # Clean up on Ctrl+C and on a dropped terminal too, not only on a clean exit.
    trap 'rm -rf -- "$tmp"' EXIT INT
    # A trap that does not exit would carry on downloading after being told to stop.
    trap 'exit 129' HUP
    trap 'exit 143' TERM
    root=$tmp
    mkdir -p -- "$root/agent_bridge"
    # An https download must not be redirected to anything weaker.
    case $RAW in
        https://*) proto='--proto =https' ;;
        *) proto= ;;
    esac
    for module in $MODULES; do
        curl $proto -fsSL -o "$root/agent_bridge/$module" "$RAW/agent_bridge/$module" ||
            { echo "Download failed: agent_bridge/$module" >&2; exit 1; }
    done
fi

# The alien channel takes paths: relative ones are the caller's.
BRIDGE_CALLER_DIR=$PWD
export BRIDGE_CALLER_DIR
cd -- "$root"
if [ "${AGENT_BRIDGE_STDIN:-}" = ok ]; then
    script_on_stdin=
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
    bash <(curl --proto '=https' -fsSL URL/agent-bridge.sh) --role worker --peer-id 42 < your-input
or download it first:
    dir=$(mktemp -d) && curl --proto '=https' -fsSL -o "$dir/agent-bridge.sh" URL/agent-bridge.sh &&
        bash "$dir/agent-bridge.sh" --role worker --peer-id 42
NOTE
    exec 3</dev/null
fi

status=0
python3 -I -B -c 'import sys; sys.path.insert(0, "."); from agent_bridge.cli import main; sys.exit(main())' "$@" <&3 || status=$?
exit "$status"
