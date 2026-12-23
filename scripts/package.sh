#!/usr/bin/env bash
# package.sh <dist-dir> - wrap dist/Image into an AnyKernel3 zip for peridot.
# Called by scripts/build.sh after the preflight checks passed.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/common.sh
source "$REPO_ROOT/scripts/lib/common.sh"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

DIST="$(cd "${1:?usage: package.sh <dist-dir>}" && pwd)"
WORK="${WORK:-$REPO_ROOT/work}"; mkdir -p "$WORK"
[ -s "$DIST/Image" ] || die "no Image in $DIST"
[ -s "$DIST/build-info.json" ] || die "no build-info.json in $DIST"
is_full_sha "$AK3_SHA" || die "AK3_SHA is not a full SHA"

field() { python3 -c 'import json,sys; v=json.load(open(sys.argv[1]))[sys.argv[2]]; print(str(v).lower() if isinstance(v,bool) else v)' "$DIST/build-info.json" "$1"; }
BASE="$(field base)"; FLAVOR="$(field flavor)"; REL="$(field kernel_release)"; LTO="$(field lto)"
SUSFS="$(field susfs)"; MISMATCH="$(field base_mismatch)"

fetch_pinned "$AK3_URL" "$AK3_SHA" "$WORK/ak3"
[ -z "$(git -C "$WORK/ak3" status --porcelain)" ] || die "AnyKernel3 checkout is dirty"

STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
cp -r "$WORK/ak3/META-INF" "$WORK/ak3/tools" "$STAGE/"
cp "$WORK/ak3/LICENSE" "$STAGE/LICENSE"
( cd "$STAGE" && find META-INF tools LICENSE -type f | LC_ALL=C sort | xargs sha256sum ) > "$DIST/ak3-manifest.sha256"

TAG="$BASE-$FLAVOR"
[ "$SUSFS" = 1 ] && TAG="$TAG-susfs"
[ "$LTO" = thin ] && TAG="$TAG-thinlto"
[ "$MISMATCH" = true ] && TAG="$TAG-UNPINNED"
KSTRING="peridot-kernel $TAG ($REL)"
sed "s|@KERNEL_STRING@|$KSTRING|g" "$REPO_ROOT/anykernel/anykernel.sh" > "$STAGE/anykernel.sh"
! grep -q '@[A-Z_]*@' "$STAGE/anykernel.sh" || die "unreplaced placeholder in anykernel.sh"
bash -n "$STAGE/anykernel.sh" || die "anykernel.sh has a syntax error"
cp "$DIST/Image" "$STAGE/Image"

ZIP="$DIST/peridot-kernel-$TAG-$REL.zip"
rm -f "$DIST"/*.zip
( cd "$STAGE" && find . -type f | LC_ALL=C sort | sed 's|^\./||' | zip -q -X -9 -@ "$ZIP" )
unzip -tq "$ZIP" >/dev/null || die "zip failed its integrity test"
log "packaged $(basename "$ZIP") ($(stat -c%s "$ZIP") bytes)"
