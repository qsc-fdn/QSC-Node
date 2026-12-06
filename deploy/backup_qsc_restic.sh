#!/bin/sh
set -eu

QSC_DIR="${QSC_DIR:-/var/lib/qsc}"
QSC_SERVICE="${QSC_SERVICE:-qsc-node}"
RESTIC_HOST="${RESTIC_HOST:-$(hostname)}"
RESTART=0

: "${RESTIC_REPOSITORY:?set RESTIC_REPOSITORY (local path, sftp:, s3:, etc.)}"
if [ -z "${RESTIC_PASSWORD_FILE:-}" ] && [ -z "${RESTIC_PASSWORD:-}" ] && \
   [ -z "${RESTIC_PASSWORD_COMMAND:-}" ]; then
    echo "set RESTIC_PASSWORD_FILE, RESTIC_PASSWORD or RESTIC_PASSWORD_COMMAND" >&2
    exit 2
fi

if [ ! -d "$QSC_DIR" ]; then
    echo "QSC directory not found: $QSC_DIR" >&2
    exit 1
fi
QSC_DIR="$(cd "$QSC_DIR" && pwd)"

restart_service() {
    if [ "$RESTART" = 1 ]; then
        systemctl start "$QSC_SERVICE" || true
    fi
}
trap restart_service EXIT INT TERM

if [ "${QSC_RESTIC_INIT:-0}" = 1 ]; then
    if ! restic snapshots >/dev/null 2>&1; then
        restic init
    fi
fi

if [ "${QSC_BACKUP_STOP:-1}" = 1 ] && command -v systemctl >/dev/null 2>&1; then
    if systemctl is-active --quiet "$QSC_SERVICE"; then
        systemctl stop "$QSC_SERVICE"
        RESTART=1
    fi
fi

# genesis_keys.json holds the premine keys (the founders' and the treasury's).
# It is only read when the chain is created, never by a running node, so it does
# not belong in a snapshot of the data directory: a backup that carries it hands
# whoever can read the repository the ability to move the whole premine. Keep it
# offline instead (one file per key) and restore it by hand if genesis is ever
# rebuilt.
restic backup "$QSC_DIR" \
    --tag qsc \
    --host "$RESTIC_HOST" \
    --exclude-caches \
    --exclude 'genesis_keys.json' \
    --exclude 'genesis_keys.json.d' \
    --exclude 'testnet_genesis_keys.json' \
    --exclude 'testnet_genesis_keys.json.d'

if [ "${QSC_RESTIC_PRUNE:-1}" = 1 ]; then
    restic forget \
        --tag qsc \
        --host "$RESTIC_HOST" \
        --keep-daily "${QSC_KEEP_DAILY:-7}" \
        --keep-weekly "${QSC_KEEP_WEEKLY:-4}" \
        --keep-monthly "${QSC_KEEP_MONTHLY:-12}" \
        --prune
fi

echo "restic snapshot created in $RESTIC_REPOSITORY"
if [ "${QSC_BACKUP_STOP:-1}" = 1 ]; then
    echo "node service stopped during backup: $QSC_SERVICE"
fi
