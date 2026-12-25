#!/bin/sh
set -eu

QSC_DIR="${QSC_DIR:-/data}"
QSC_NETWORK="${QSC_NETWORK:-mainnet}"

# The public API binds 0.0.0.0 in the container config so the published port
# works, which the node's startup security check refuses without TLS. That
# trade-off is acceptable on testnet/devnet only; mainnet operators must set
# QSC_ALLOW_INSECURE_API=1 explicitly (or configure TLS) themselves.
if [ "$QSC_NETWORK" != "mainnet" ]; then
  export QSC_ALLOW_INSECURE_API="${QSC_ALLOW_INSECURE_API:-1}"
fi

# glibc keeps a 64 MB malloc arena per thread by default. Two is plenty for the
# node and stops RSS creeping up with thread count on small hosts.
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

set -- qsc-node \
  --network-type "$QSC_NETWORK" \
  --qscdir "$QSC_DIR"

if [ -n "${QSC_MINING_ADDRESS:-}" ]; then
  set -- "$@" --miningAddress "$QSC_MINING_ADDRESS"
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

# QSC_MEMORY_PROFILE holds the node's memory-hungry defaults down on small hosts.
# The code defaults (64 MB LevelDB cache, 32 MB write buffer per DB, two 200 MB
# transaction pools) assume a multi-GB box; the Oracle validator has 498 MB for
# the node, the explorer and the OS together. The values are written into
# config.yml because that is what the node's own config loader reads; they are
# reapplied on every start, so editing them by hand there does not stick.
if [ -n "${QSC_MEMORY_PROFILE:-}" ]; then
  python3 - "$QSC_DIR/config.yml" "$QSC_MEMORY_PROFILE" <<'PY'
import sys

import yaml

path, profile = sys.argv[1], sys.argv[2]
profiles = {
    'small': {
        'db_cache_size': 16 * 1024 * 1024,
        'db_write_buffer_size': 8 * 1024 * 1024,
        'db_max_open_files': 256,
        'transaction_pool_size_in_bytes': 16 * 1024 * 1024,
        'pending_transaction_pool_size_in_bytes': 16 * 1024 * 1024,
    },
}
if profile not in profiles:
    sys.exit('unknown QSC_MEMORY_PROFILE: %s (use %s)'
             % (profile, ', '.join(sorted(profiles))))

with open(path) as handle:
    settings = yaml.safe_load(handle) or {}
settings.update(profiles[profile])
with open(path, 'w') as handle:
    yaml.safe_dump(settings, handle, sort_keys=True)
PY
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
