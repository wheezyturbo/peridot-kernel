#!/usr/bin/env bash
# preflight.sh - pre-flash checks for a finished build directory.
#
#   scripts/verify/preflight.sh <dist-dir> [vendor-modules-path] [extra preflight.py options]
#
# <dist-dir>            e.g. dist/stock-clean (written by scripts/build.sh)
# vendor-modules-path   optional: a directory of .ko files or a vendor_dlkm
#                       image pulled from YOUR ROM. Without it the direct
#                       module checks are reported as SKIPPED.
#
# scripts/build.sh runs this automatically; a FAIL stops packaging.
# Results: <dist-dir>/preflight-report.txt and preflight-report.json.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ $# -ge 1 ] || { sed -n '2,12p' "$0"; exit 2; }
DIST="$1"; shift
ARGS=(--dist "$DIST" --repo "$HERE/../..")
if [ $# -ge 1 ] && [ "${1#--}" = "$1" ]; then ARGS+=(--vendor-modules "$1"); shift; fi
exec python3 "$HERE/preflight.py" "${ARGS[@]}" "$@"
