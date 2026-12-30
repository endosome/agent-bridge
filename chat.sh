#!/usr/bin/env bash
set -eu
cd -- "$(dirname -- "$0")"
exec python3 -I -B -c 'import sys; sys.path.insert(0, "."); from chat.cli import main; sys.exit(main())' "$@"
