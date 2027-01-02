#!/usr/bin/env bash
# End-to-end tests: real processes started through agent-bridge.sh.
#
#   e2e/run.sh [level1] [filter...]   offline: fake Telegram and fake tailcat
#   e2e/run.sh tailcat-live           real tailcat between two containers
#   e2e/run.sh telegram-live          real Telegram bots; see e2e/README.md
#   e2e/run.sh alien-xdp              alien past the kernel, between containers
set -eu
cd -- "$(dirname -- "$0")/.."

mode=level1
case ${1:-} in
    level1|tailcat-live|telegram-live|alien-xdp) mode=$1; shift ;;
esac

have_docker() {
    command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1
}

status=0
matched=
# 3 means the filter matched nothing in that driver.
level() {
    code=0
    "$@" || code=$?
    case $code in
        0) matched=yes ;;
        3) ;;
        *) matched=yes; status=1 ;;
    esac
}

case $mode in
    level1)
        echo "== tailcat (fake binary)"
        level python3 -I -B e2e/level1_tailcat.py "$@"
        echo "== Telegram (fake server, container without network)"
        if have_docker; then
            image=agent-bridge-e2e-telegram
            docker build -q -t "$image" - < e2e/Dockerfile.telegram >/dev/null
            level docker run --rm --init --network none \
                --add-host api.telegram.org:127.0.0.1 \
                -v "$PWD:/src:ro" -w /src "$image" \
                python3 -I -B e2e/level1_telegram.py "$@"
        else
            echo "SKIPPED: every Telegram scenario. Docker is not available." >&2
            [ -z "${CI:-}" ] || status=1
            matched=yes
        fi
        echo "== alien (the native program)"
        if command -v cargo >/dev/null 2>&1; then
            cargo build --release --locked --manifest-path alien/Cargo.toml
        fi
        level python3 -I -B e2e/level1_alien.py "$@"
        [ -n "$matched" ] || { echo "No scenario matches: $*" >&2; status=1; }
        ;;
    tailcat-live)
        have_docker || { echo "SKIPPED: live tailcat needs Docker." >&2; exit 1; }
        python3 -I -B e2e/live_tailcat.py "$@" || status=1
        ;;
    alien-xdp)
        have_docker || { echo "SKIPPED: alien-xdp needs Docker." >&2; exit 1; }
        docker build -q -t agent-bridge-e2e-telegram - < e2e/Dockerfile.telegram >/dev/null
        CC_x86_64_unknown_linux_musl=musl-gcc cargo build --release --locked \
            --manifest-path alien/Cargo.toml --target x86_64-unknown-linux-musl
        python3 -I -B e2e/alien_xdp.py "$@" || status=1
        ;;
    telegram-live)
        python3 -I -B e2e/live_telegram.py "$@" || status=1
        ;;
esac
exit "$status"
