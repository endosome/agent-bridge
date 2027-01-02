#!/bin/sh
# Gear 2 between two containers, beside a bare UDP echo, in turn. Needs Docker, the
# e2e Telegram image (bash e2e/run.sh builds it) and the static program:
#   cd alien && CC_x86_64_unknown_linux_musl=musl-gcc cargo build --release --locked \
#       --target x86_64-unknown-linux-musl
set -eu
here=$(cd -- "$(dirname -- "$0")" && pwd)
bin=$here/../../alien/target/x86_64-unknown-linux-musl/release/alien
work=$(mktemp -d)
image=agent-bridge-e2e-telegram
mkdir "$work/hub" "$work/rem"
cp "$bin" "$work/alien"; cp "$here/udp.py" "$work/hub/"; cp "$here/udp.py" "$work/rem/"
trap 'docker rm -f al-hub al-rem >/dev/null 2>&1; docker network rm al-net >/dev/null 2>&1; rm -rf "$work"' EXIT
hub_key=$(AGENT_BRIDGE_ALIEN_KEY=$work/hub/key "$bin" genkey 2>/dev/null)
rem_key=$(AGENT_BRIDGE_ALIEN_KEY=$work/rem/key "$bin" genkey 2>/dev/null)
docker network create --internal al-net >/dev/null
for side in hub rem; do
    docker run -d --rm --name al-$side --hostname al-$side --network al-net \
        --user "$(id -u):$(id -g)" --entrypoint sh -e HOME=/w -e AGENT_BRIDGE_ALIEN_KEY=/w/key \
        -e AGENT_BRIDGE_ALIEN_DIR=/tmp/run -v "$work/alien:/alien:ro" -v "$work/$side:/w" \
        $image -c 'sleep 900' >/dev/null
done
docker exec -d al-hub python3 /w/udp.py echo
load() { cut -d' ' -f1 /proc/loadavg; }
echo_now() { printf 'load %s  ' "$(load)"; docker exec al-rem python3 /w/udp.py al-hub; }
alien_now() {    # $1: empty or --spin
    docker exec -d al-hub sh -c "exec /alien side --listen $1 --role master --no-stdin \
        --udp 0.0.0.0:7700 --peer-key rem=$rem_key --send-limit=0 >/dev/null 2>/w/side.err"
    sleep 1
    docker exec -d al-rem sh -c "exec /alien side --connect $1 --role worker --master hub --no-stdin \
        --udp al-hub:7700 --hub-key $hub_key --send-limit=0 >/dev/null 2>/w/side.err"
    sleep 3
    docker exec al-rem sh -c 'i=0; while [ $i -lt 1000 ]; do /alien send --as rem "hub ~a x$i" >/dev/null 2>&1 || echo FAIL $i; i=$((i+1)); done'
    printf 'load %s  alien %s ' "$(load)" "${1:-default}"; docker exec al-rem /alien lat --as rem
    docker exec al-rem /alien quit --as rem >/dev/null
    docker exec al-hub /alien quit --as hub >/dev/null
    sleep 2
}
for round in 1 2 3 4; do echo_now; alien_now ""; echo_now; alien_now --spin; done
echo_now
