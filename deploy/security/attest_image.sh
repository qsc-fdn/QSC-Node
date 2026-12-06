#!/bin/sh
set -eu

IMAGE="${1:?usage: $0 registry/image:tag [sbom-file]}"
SBOM="${2:-security-reports/image.sbom.cdx.json}"

command -v cosign >/dev/null 2>&1 || { echo "cosign is required" >&2; exit 2; }
[ -f "$SBOM" ] || { echo "SBOM not found: $SBOM" >&2; exit 2; }

cosign attest --yes --type cyclonedx --predicate "$SBOM" "$IMAGE"
cosign sign --yes "$IMAGE"
echo "attached CycloneDX attestation and signature to $IMAGE"
