#!/bin/sh
set -eu
NICE_LEVEL="${QSC_NICE:-10}"
if command -v nice >/dev/null 2>&1; then
    exec nice -n "$NICE_LEVEL" qsc-node \
      --network-type "${QSC_NETWORK:-mainnet}" \
      --qscdir "${QSC_DIR:-$HOME/.qsc}" \
      "$@"
fi
exec qsc-node \
  --network-type "${QSC_NETWORK:-mainnet}" \
  --qscdir "${QSC_DIR:-$HOME/.qsc}" \
  "$@"
