#!/usr/bin/env bash
set -eu
export AGENT_BRIDGE_PROG=telegram-chat.sh
exec bash "$(dirname -- "$0")/chat.sh" --channel telegram "$@"
