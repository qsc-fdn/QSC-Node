#!/bin/sh
set -eu

if [ "$#" -gt 1 ]; then
    echo "usage: $0 [snapshot-id|latest]" >&2
    exit 2
fi

SNAPSHOT="${1:-latest}"
QSC_DIR="${QSC_DIR:-/var/lib/qsc}"
QSC_SERVICE="${QSC_SERVICE:-qsc-node}"
RESTIC_PATH="${RESTIC_PATH:-$QSC_DIR}"
RESTIC_HOST="${RESTIC_HOST:-$(hostname)}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TMP_DIR="$(mktemp -d)"

: "${RESTIC_REPOSITORY:?set RESTIC_REPOSITORY (local path, sftp:, s3:, etc.)}"
if [ -z "${RESTIC_PASSWORD_FILE:-}" ] && [ -z "${RESTIC_PASSWORD:-}" ] && \
   [ -z "${RESTIC_PASSWORD_COMMAND:-}" ]; then
    echo "set RESTIC_PASSWORD_FILE, RESTIC_PASSWORD or RESTIC_PASSWORD_COMMAND" >&2
    exit 2
fi

cleanup() {
    rm -rf "$TMP_DIR"
}
trap cleanup EXIT INT TERM

restic restore "$SNAPSHOT" \
    --tag qsc \
    --host "$RESTIC_HOST" \
    --path "$RESTIC_PATH" \
    --target "$TMP_DIR" \
    --verify

SOURCE="$TMP_DIR$RESTIC_PATH"
if [ ! -d "$SOURCE" ]; then
    echo "restored data not found at $SOURCE" >&2
    exit 1
fi

if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$QSC_SERVICE"; then
    systemctl stop "$QSC_SERVICE"
fi

if [ -e "$QSC_DIR" ] && [ -n "$(ls -A "$QSC_DIR" 2>/dev/null)" ]; then
    if [ "${QSC_RESTORE_REPLACE:-0}" != 1 ]; then
        echo "refusing to replace non-empty $QSC_DIR" >&2
        echo "set QSC_RESTORE_REPLACE=1 to move the existing directory aside" >&2
        exit 1
    fi
    mv "$QSC_DIR" "$QSC_DIR.pre-restore-$STAMP"
fi

mkdir -p "$QSC_DIR"
cp -a "$SOURCE/." "$QSC_DIR/"

if [ "$(id -u)" = 0 ] && id qsc >/dev/null 2>&1; then
    chown -R qsc:qsc "$QSC_DIR"
    chmod 0750 "$QSC_DIR"
    for name in p2p_identity.json genesis_keys.json wallet.json; do
        [ ! -f "$QSC_DIR/$name" ] || chmod 0600 "$QSC_DIR/$name"
    done
fi

echo "restored snapshot $SNAPSHOT into $QSC_DIR"
if command -v systemctl >/dev/null 2>&1; then
    systemctl start "$QSC_SERVICE"
    echo "started: $QSC_SERVICE"
else
    echo "start the node manually; systemctl is unavailable"
fi
