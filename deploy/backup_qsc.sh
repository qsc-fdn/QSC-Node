#!/bin/sh
set -eu

QSC_DIR="${QSC_DIR:-/var/lib/qsc}"
QSC_SERVICE="${QSC_SERVICE:-qsc-node}"
OUT_DIR="${1:-/var/backups/qsc}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ARCHIVE="$OUT_DIR/qsc-$STAMP.tar.gz"
RESTART=0

umask 077
mkdir -p "$OUT_DIR"

restart_service() {
    if [ "$RESTART" = 1 ]; then
        systemctl start "$QSC_SERVICE" || true
    fi
}
trap restart_service EXIT INT TERM

if [ "${QSC_BACKUP_STOP:-1}" = 1 ] && command -v systemctl >/dev/null 2>&1; then
    if systemctl is-active --quiet "$QSC_SERVICE"; then
        systemctl stop "$QSC_SERVICE"
        RESTART=1
    fi
fi

if [ ! -d "$QSC_DIR" ]; then
    echo "QSC directory not found: $QSC_DIR" >&2
    exit 1
fi

# Premine keys are not part of the node's data: leaving them out keeps a
# readable archive from also being the ability to move the premine.
tar -C "$QSC_DIR" -czf "$ARCHIVE" \
    --exclude=./genesis_keys.json \
    --exclude=./genesis_keys.json.d \
    --exclude=./testnet_genesis_keys.json \
    --exclude=./testnet_genesis_keys.json.d \
    .

if [ -n "${QSC_BACKUP_GPG_RECIPIENT:-}" ]; then
    if ! command -v gpg >/dev/null 2>&1; then
        echo "gpg is required for QSC_BACKUP_GPG_RECIPIENT" >&2
        exit 1
    fi
    gpg --batch --yes --encrypt --recipient "$QSC_BACKUP_GPG_RECIPIENT" "$ARCHIVE"
    rm -f "$ARCHIVE"
    ARCHIVE="$ARCHIVE.gpg"
fi

if command -v sha256sum >/dev/null 2>&1; then
    (cd "$OUT_DIR" && sha256sum "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256")
else
    (cd "$OUT_DIR" && shasum -a 256 "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256")
fi

echo "backup written: $ARCHIVE"
echo "checksum: $(cat "$ARCHIVE.sha256")"
if [ -n "${QSC_BACKUP_GPG_RECIPIENT:-}" ]; then
    echo "backup is encrypted for: $QSC_BACKUP_GPG_RECIPIENT"
else
    echo "WARNING: backup contains node keys; store it encrypted offline." >&2
fi
