#!/bin/sh
set -eu

IMAGE="${1:-qsc-node:production-test}"
OUT_DIR="${QSC_SECURITY_OUT:-./security-reports}"
SEVERITY="${QSC_TRIVY_SEVERITY:-HIGH,CRITICAL}"
EXIT_CODE="${QSC_TRIVY_EXIT_CODE:-1}"
IGNORE_FILE="${QSC_TRIVY_IGNORE_FILE:-.trivyignore}"

command -v trivy >/dev/null 2>&1 || { echo "trivy is required" >&2; exit 2; }
command -v syft >/dev/null 2>&1 || { echo "syft is required" >&2; exit 2; }

mkdir -p "$OUT_DIR"
trivy image \
    --scanners vuln \
    --ignore-unfixed \
    --severity "$SEVERITY" \
    --exit-code "$EXIT_CODE" \
    --ignorefile "$IGNORE_FILE" \
    --format json \
    --output "$OUT_DIR/trivy.json" \
    "$IMAGE"
syft "$IMAGE" \
    --quiet \
    --output "cyclonedx-json=$OUT_DIR/image.sbom.cdx.json"

echo "reports written to $OUT_DIR"
