#!/usr/bin/env bash
# Scans built images for known vulnerabilities, and lists what is in them (T063, ADR-044).
# Usage: scripts/scan-images.sh <output directory> <image>...
# Writes <name>.tar (the image itself) and <name>.spdx.json (its contents) for each image.
# Fails on a vulnerability of severity high or critical for which a fix exists.
# Exceptions, each with its reason: .grype.yaml
set -euo pipefail

# Dependabot does not see these: update them by hand.
GRYPE="ghcr.io/anchore/grype:v0.124.0@sha256:4a04a5aa499cf7b31034a7a64adc098d642ab35b76535db878503dfacf8e9a77"
SYFT="ghcr.io/anchore/syft:v1.58.0@sha256:1be4f32a53fdf0e20751603b88a26853044648089a017cc5cad7f5778a9fda03"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ $# -ge 2 ] || { echo "Usage: $0 <output directory> <image>..." >&2; exit 2; }
mkdir -p "$1"
OUT="$(cd "$1" && pwd)"
shift

# The scanners get a file, not the Docker socket, which would give them the whole computer.
scanner() { docker run --rm --cap-drop ALL --security-opt no-new-privileges -v "$OUT:/images:ro" "$@"; }

status=0
for image in "$@"; do
  name="${image##*/}"
  name="${name%%:*}"
  echo "--- $name"
  docker save --output "$OUT/$name.tar" "$image"
  chmod 644 "$OUT/$name.tar"
  scanner "$SYFT" scan "docker-archive:/images/$name.tar" --quiet --output spdx-json > "$OUT/$name.spdx.json"
  scanner -v "$ROOT/.grype.yaml:/.grype.yaml:ro" "$GRYPE" "docker-archive:/images/$name.tar" \
    --config /.grype.yaml --quiet || status=1
done
exit "$status"
