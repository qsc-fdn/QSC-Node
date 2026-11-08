#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: $0 /path/to/qsc-backup.tar.gz[.gpg]" >&2
    exit 2
fi

QSC_DIR="${QSC_DIR:-/var/lib/qsc}"
QSC_SERVICE="${QSC_SERVICE:-qsc-node}"
ARCHIVE="$1"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TMP_ARCHIVE=""

cleanup() {
    [ -z "$TMP_ARCHIVE" ] || rm -f "$TMP_ARCHIVE"
}
trap cleanup EXIT INT TERM

if [ ! -f "$ARCHIVE" ]; then
    echo "backup not found: $ARCHIVE" >&2
    exit 1
fi

if [ -f "$ARCHIVE.sha256" ]; then
    (cd "$(dirname "$ARCHIVE")" && \
        if command -v sha256sum >/dev/null 2>&1; then
            sha256sum -c "$(basename "$ARCHIVE").sha256"
        else
            shasum -a 256 -c "$(basename "$ARCHIVE").sha256"
        fi)
fi

if [ "${ARCHIVE%.gpg}" != "$ARCHIVE" ]; then
    if ! command -v gpg >/dev/null 2>&1; then
        echo "gpg is required to restore an encrypted backup" >&2
        exit 1
    fi
    TMP_ARCHIVE="$(mktemp)"
    gpg --batch --yes --decrypt --output "$TMP_ARCHIVE" "$ARCHIVE"
    ARCHIVE="$TMP_ARCHIVE"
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
tar -C "$QSC_DIR" -xzf "$ARCHIVE"

if [ "$(id -u)" = 0 ] && id qsc >/dev/null 2>&1; then
    chown -R qsc:qsc "$QSC_DIR"
    chmod 0750 "$QSC_DIR"
    for name in p2p_identity.json genesis_keys.json wallet.json; do
        [ ! -f "$QSC_DIR/$name" ] || chmod 0600 "$QSC_DIR/$name"
    done
fi

echo "restored into: $QSC_DIR"
if command -v systemctl >/dev/null 2>&1; then
    systemctl start "$QSC_SERVICE"
    echo "started: $QSC_SERVICE"
else
    echo "start the node manually; systemctl is unavailable"
fi
