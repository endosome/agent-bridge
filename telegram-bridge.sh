#!/usr/bin/env bash
set -eu
export AGENT_BRIDGE_PROG=telegram-bridge.sh
exec bash "$(dirname -- "$0")/agent-bridge.sh" --channel telegram "$@"
