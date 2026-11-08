#!/bin/sh
set -eu

QSC_DIR="${QSC_DIR:-/data}"
QSC_NETWORK="${QSC_NETWORK:-mainnet}"

set -- qsc-node \
  --network-type "$QSC_NETWORK" \
  --qrldir "$QSC_DIR"

if [ -n "${QSC_MINING_ADDRESS:-}" ]; then
  set -- "$@" --miningAddress "$QSC_MINING_ADDRESS"
fi

if [ -n "${QSC_MINING_THREADS:-}" ]; then
  set -- "$@" --mining_thread_count "$QSC_MINING_THREADS"
fi

if [ -n "${QSC_METRICS_PORT:-}" ]; then
  set -- "$@" --metrics-port "$QSC_METRICS_PORT" --metrics-bind "${QSC_METRICS_BIND:-0.0.0.0}"
fi

if [ -n "${QSC_MANIFEST:-}" ]; then
  set -- "$@" --manifest "$QSC_MANIFEST"
fi

if [ -n "${QSC_MANIFEST_KEYRING:-}" ]; then
  set -- "$@" --manifest-keyring "$QSC_MANIFEST_KEYRING"
fi

if [ -n "${QSC_MANIFEST_THRESHOLD:-}" ]; then
  set -- "$@" --manifest-threshold "$QSC_MANIFEST_THRESHOLD"
fi

if [ -n "${QSC_FINALITY_KEY:-}" ]; then
  set -- "$@" --finality-key "$QSC_FINALITY_KEY"
fi

if [ -n "${QSC_EXTRA_ARGS:-}" ]; then
  # shellcheck disable=SC2086
  set -- "$@" $QSC_EXTRA_ARGS
fi

mkdir -p "$QSC_DIR"
if [ ! -f "$QSC_DIR/config.yml" ]; then
  printf 'public_api_host: 0.0.0.0\npublic_api_port: %s\n' \
    "${QSC_PUBLIC_API_PORT:-19009}" > "$QSC_DIR/config.yml"
fi

if [ -n "${QSC_P2P_PQ_REQUIRED:-}" ] && ! grep -q '^p2p_pq_required:' "$QSC_DIR/config.yml"; then
  printf 'p2p_pq_required: %s\n' "$QSC_P2P_PQ_REQUIRED" >> "$QSC_DIR/config.yml"
fi

if [ -n "${QSC_PEER_LIST:-}" ] && ! grep -q '^peer_list:' "$QSC_DIR/config.yml"; then
  printf 'peer_list:\n' >> "$QSC_DIR/config.yml"
  printf '%s\n' "$QSC_PEER_LIST" | tr ',' '\n' | while IFS= read -r peer; do
    [ -z "$peer" ] || printf '  - "%s"\n' "$peer" >> "$QSC_DIR/config.yml"
  done
fi

exec "$@"
