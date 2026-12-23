#!/usr/bin/env bash
# build.sh - build one base/flavor of the peridot kernel, verify it, package it.
# The GitHub workflow runs exactly this script; so do you, locally.
#
#   scripts/build.sh [base] [flavor]        base: stock|lts   flavor: clean|ksun
#
# Environment (all optional):
#   LTO=none|thin        default none (matches stock GKI 6.1). thin = ThinLTO.
#   SUSFS=1              ksun only: add SUSFS (pinned, fail-hard).
#   EXTRA_FRAGMENTS      space-separated extra config fragment files.
#   KERNEL_RELEASE       force `uname -r` (default: pin for stock, tree's own for lts).
#   REF_CONFIG           your ROM kernel's own config (/proc/config.gz, unpacked) to
#                        use as the stock reference instead of the tree's defconfig.
#   KMI_BASELINE         stg|self|file  (default: per base, see pins.env)
#   KMI_BASELINE_FILE    symvers file for KMI_BASELINE=file.
#   VENDOR_MODULES       directory of .ko files or a vendor_dlkm image from YOUR
#                        ROM; preflight then checks every imported CRC + vermagic.
#   WORK, DIST           work tree / output dir (default ./work, ./dist/<base>-<flavor>).
#   JOBS                 make -j (default nproc).
#   USE_CCACHE=0         do not use ccache.
#   BASE_SRC_DIR         use an existing kernel checkout instead of fetching.
#   ALLOW_BASE_MISMATCH=1  DEVELOPMENT ONLY: accept a base whose HEAD is not the
#                        pinned SHA. The mismatch is recorded in every report and
#                        the zip is named UNPINNED.
#   ALLOW_OTHER_CLANG=1  accept a clang major other than the pinned one.
#   SKIP_QEMU=1          skip the QEMU stage (reported as SKIPPED, never PASS).
#   STOP_AFTER=config|build   stop early (no preflight, no package).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/common.sh
source "$REPO_ROOT/scripts/lib/common.sh"
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"

BASE="${1:-$DEFAULT_BASE}"
FLAVOR="${2:-$DEFAULT_FLAVOR}"
case "$FLAVOR" in clean|ksun) ;; *) die "unknown flavor '$FLAVOR' (clean|ksun)" ;; esac
load_pins "$BASE"

LTO="${LTO:-none}"
case "$LTO" in none|thin) ;; *) die "LTO must be none or thin" ;; esac
SUSFS="${SUSFS:-0}"
[ "$SUSFS" = 0 ] || [ "$FLAVOR" = ksun ] || die "SUSFS=1 is only valid with flavor ksun"

WORK="${WORK:-$REPO_ROOT/work}"
DIST="${DIST:-$REPO_ROOT/dist/$BASE-$FLAVOR}"
JOBS="${JOBS:-$(nproc)}"
KMI_BASELINE="${KMI_BASELINE:-$BASE_KMI_BASELINE}"
mkdir -p "$WORK" "$DIST"
DIST="$(cd "$DIST" && pwd)"; WORK="$(cd "$WORK" && pwd)"
rm -f "$DIST"/*.zip "$DIST"/SHA256SUMS "$DIST"/preflight-report.* "$DIST"/Image "$DIST"/build-info.json "$DIST"/qemu-console.log

# ------------------------------------------------------------------ toolchain
if have "clang-$CLANG_MAJOR" && have "ld.lld-$CLANG_MAJOR"; then
  LLVM_ARG="-$CLANG_MAJOR"; CLANG="clang-$CLANG_MAJOR"
else
  LLVM_ARG=1; CLANG=clang
fi
have "$CLANG" || die "clang not found. Ubuntu 24.04: sudo apt install clang-$CLANG_MAJOR lld-$CLANG_MAJOR llvm-$CLANG_MAJOR"
CLANG_VERSION="$("$CLANG" --version | head -n1)"
CLANG_FOUND_MAJOR="$("$CLANG" -dumpversion | cut -d. -f1)"
if [ "$CLANG_FOUND_MAJOR" != "$CLANG_MAJOR" ]; then
  [ "${ALLOW_OTHER_CLANG:-0}" = 1 ] || die "clang major is $CLANG_FOUND_MAJOR, pins.env wants $CLANG_MAJOR (ALLOW_OTHER_CLANG=1 to override)"
  warn "using unpinned clang $CLANG_FOUND_MAJOR"
fi
for t in make bc bison flex openssl python3 git zip unzip; do have "$t" || die "missing host tool: $t"; done
CCW="$CLANG"
if [ "${USE_CCACHE:-1}" = 1 ] && have ccache; then CCW="ccache $CLANG"; fi
log "base=$BASE flavor=$FLAVOR lto=$LTO susfs=$SUSFS  $CLANG_VERSION"

# --------------------------------------------------------------------- source
BASE_MISMATCH=0
if [ -n "${BASE_SRC_DIR:-}" ]; then
  SRC="$(cd "$BASE_SRC_DIR" && pwd)"
  ACTUAL_SHA="$(git -C "$SRC" rev-parse HEAD)"
  if [ "$ACTUAL_SHA" != "$BASE_SHA" ]; then
    [ "${ALLOW_BASE_MISMATCH:-0}" = 1 ] || die "$SRC is at $ACTUAL_SHA, pinned base is $BASE_SHA"
    BASE_MISMATCH=1
    warn "BASE MISMATCH: building $ACTUAL_SHA instead of pinned $BASE_SHA (development override)"
  fi
else
  SRC="$WORK/src-$BASE"
  fetch_pinned "$BASE_URL" "$BASE_SHA" "$SRC" "$BASE_BRANCH_HINT"
  ACTUAL_SHA="$BASE_SHA"
fi
OUT="$SRC/out"

# back to the untouched tree (keeps out/ so rebuilds are incremental)
rm -f "$SRC/drivers/kernelsu"
git -C "$SRC" reset -q --hard "$ACTUAL_SHA"
git -C "$SRC" clean -q -ffdx -e out
[ -z "$(git -C "$SRC" status --porcelain --untracked-files=no)" ] || die "base tree is not clean after reset"
grep -q "^SUBLEVEL = $BASE_SUBLEVEL\$" "$SRC/Makefile" || die "base Makefile is not SUBLEVEL $BASE_SUBLEVEL"

export KBUILD_BUILD_USER KBUILD_BUILD_HOST
KBUILD_BUILD_TIMESTAMP="$(git -C "$SRC" log -1 --format=%cd --date=format:'%a %b %e %H:%M:%S UTC %Y' "$ACTUAL_SHA")"
export KBUILD_BUILD_TIMESTAMP
unset BUILD_NUMBER LOCALVERSION || true

mk() { make -C "$SRC" O=out ARCH=arm64 LLVM="$LLVM_ARG" LLVM_IAS=1 CC="$CCW" "$@"; }
run_make() {  # run_make <logfile> <targets...>   quiet on screen, full log on disk
  local logf="$1"; shift
  set +e
  mk -j"$JOBS" "$@" >"$logf" 2>&1
  local rc=$?
  set -e
  if [ $rc -ne 0 ]; then
    grep -nE 'error:|Error [0-9]|undefined symbol|FAILED' "$logf" | head -n 40 >&2 || true
    tail -n 15 "$logf" >&2
    die "make $* failed (rc=$rc), full log: $logf"
  fi
}

# ----------------------------------------------------- 1. reference (stock) config
log "reference config: ${REF_CONFIG:-$BASE_DEFCONFIG}"
mkdir -p "$OUT"
if [ -n "${REF_CONFIG:-}" ]; then
  [ -s "$REF_CONFIG" ] || die "REF_CONFIG not found: $REF_CONFIG"
  cp "$REF_CONFIG" "$OUT/.config"
  mk -s olddefconfig >/dev/null
else
  # shellcheck disable=SC2086
  mk -s $BASE_DEFCONFIG >/dev/null
fi
cp "$OUT/.config" "$OUT/ref.config"
REF_RELEASE="$(mk -s kernelrelease 2>/dev/null | tail -n1)"

# "prep" patches: fixes to HOST build tools only, needed to build the base at
# all outside its original build environment. They are applied before the
# reference/baseline pass, so they must never touch code that ends up in the
# kernel (checked: only the paths listed in PREP_ALLOWED may be modified).
PREP_ALLOWED='^(certs/extract-cert\.c|scripts/|tools/)'
PREP_PATCHES=()
for p in "$REPO_ROOT"/patches/"$BASE"/prep/*.patch; do
  [ -e "$p" ] || continue
  bad="$(git -C "$SRC" apply --numstat "$p" | awk '{print $3}' | grep -Ev "$PREP_ALLOWED" || true)"
  [ -z "$bad" ] || die "prep patch $(basename "$p") touches kernel code: $bad"
  apply_patch_hard "$SRC" "$p"; PREP_PATCHES+=("$(basename "$p")")
done

# ---------------------------------------------------------- 2. KMI baseline
BASELINE="$OUT/kmi-baseline.symvers"
case "$KMI_BASELINE" in
  stg)
    [ -f "$SRC/android/abi_gki_aarch64.stg" ] || die "base has no android/abi_gki_aarch64.stg"
    python3 "$REPO_ROOT/scripts/verify/kmi_gate.py" stg2symvers "$SRC/android/abi_gki_aarch64.stg" > "$BASELINE"
    BASELINE_DESC="CRCs published in the base's android/abi_gki_aarch64.stg ($(wc -l < "$BASELINE") symbols)" ;;
  file)
    [ -s "${KMI_BASELINE_FILE:-}" ] || die "KMI_BASELINE=file needs KMI_BASELINE_FILE"
    cp "$KMI_BASELINE_FILE" "$BASELINE"
    BASELINE_DESC="user-supplied file $(basename "$KMI_BASELINE_FILE")" ;;
  self)
    key="$(printf '%s %s %s %s %s' "$ACTUAL_SHA" "$CLANG_VERSION" "$BASE_MAKE_TARGETS" "$(sha256sum < "$OUT/ref.config")" \
            "$(cat /dev/null "$REPO_ROOT"/patches/"$BASE"/prep/*.patch 2>/dev/null | sha256sum)" | sha256sum | cut -c1-16)"
    cache="$WORK/kmi-self-$BASE-$key.symvers"
    if [ ! -s "$cache" ]; then
      log "KMI baseline pass: building the base with its stock config, before any of our changes (cached afterwards)"
      # shellcheck disable=SC2086
      run_make "$DIST/build-baseline.log" $BASE_MAKE_TARGETS
      [ -s "$OUT/$BASE_SYMVERS" ] || die "baseline pass produced no $BASE_SYMVERS"
      cp "$OUT/$BASE_SYMVERS" "$cache"
    else
      log "KMI baseline: reusing $cache"
    fi
    cp "$cache" "$BASELINE"
    BASELINE_DESC="$BASE_SYMVERS of the untouched base built with its stock config ($(wc -l < "$BASELINE") symbols)" ;;
  *) die "KMI_BASELINE must be stg, self or file" ;;
esac
[ -s "$BASELINE" ] || die "empty KMI baseline"

# ------------------------------------------------------------- 3. our changes
PATCHES=("${PREP_PATCHES[@]+"${PREP_PATCHES[@]}"}")
for p in "$REPO_ROOT"/patches/common/*.patch "$REPO_ROOT"/patches/"$BASE"/*.patch; do
  [ -e "$p" ] || continue
  apply_patch_hard "$SRC" "$p"; PATCHES+=("$(basename "$p")")
done

# Stock GKI modules in system_dlkm are signed with Google's key, which our
# Image cannot verify. With the protected-exports list in place such modules
# (zsmalloc, zram, bluetooth, ...) would be refused with -EACCES. Emptying the
# list changes no CRC and no structure. See docs/DESIGN.md "Module protection".
for f in "$SRC"/android/abi_gki_protected_exports_*; do
  [ -e "$f" ] || continue
  : > "$f"
done

FRAGMENTS=("$REPO_ROOT/configs/tuning.fragment")
[ "$LTO" = thin ] && FRAGMENTS+=("$REPO_ROOT/configs/thinlto.fragment")
KSU_DESC=none; SUSFS_DESC=none
if [ "$FLAVOR" = ksun ]; then
  if [ "$SUSFS" = 1 ]; then
    fetch_pinned "$KSUN_SUSFS_URL" "$KSUN_SUSFS_SHA" "$WORK/ksun-susfs" "" full
    KSU_DIR="$WORK/ksun-susfs"; KSU_DESC="KernelSU-Next (pershoot dev-susfs) @ $KSUN_SUSFS_SHA"
  else
    fetch_pinned "$KSUN_URL" "$KSUN_SHA" "$WORK/ksun" "" full
    KSU_DIR="$WORK/ksun"; KSU_DESC="KernelSU-Next $KSUN_TAG @ $KSUN_SHA"
  fi
  [ ! -f "$KSU_DIR/.git/shallow" ] || die "KernelSU-Next clone is shallow (its version number would be wrong)"
  [ "$(git -C "$KSU_DIR" rev-list --count HEAD)" -gt 1000 ] || die "KernelSU-Next history looks truncated"
  [ -z "$(git -C "$KSU_DIR" status --porcelain)" ] || die "KernelSU-Next checkout is dirty"
  # Same three edits as KernelSU-Next's own kernel/setup.sh, done here so
  # nothing downloaded is executed at build time.
  ln -sfn "$KSU_DIR/kernel" "$SRC/drivers/kernelsu"
  grep -q 'drivers/kernelsu/Kconfig' "$SRC/drivers/Kconfig" || sed -i '/^endmenu$/i source "drivers/kernelsu/Kconfig"' "$SRC/drivers/Kconfig"
  grep -q 'drivers/kernelsu/Kconfig' "$SRC/drivers/Kconfig" || die "could not hook KernelSU Kconfig"
  grep -q 'kernelsu/' "$SRC/drivers/Makefile" || printf '\nobj-$(CONFIG_KSU) += kernelsu/\n' >> "$SRC/drivers/Makefile"
  FRAGMENTS+=("$REPO_ROOT/configs/ksun.fragment")
  if [ "$SUSFS" = 1 ]; then
    fetch_pinned "$SUSFS_URL" "$SUSFS_SHA" "$WORK/susfs4ksu"
    sv="$(sed -n 's/^#define SUSFS_VERSION[^"]*"\([^"]*\)".*/\1/p' "$WORK/susfs4ksu/kernel_patches/include/linux/susfs.h" | head -n1)"
    [ "$sv" = "$SUSFS_EXPECT_VERSION" ] || die "SUSFS version is '$sv', pins.env expects $SUSFS_EXPECT_VERSION"
    apply_patch_hard "$SRC" "$WORK/susfs4ksu/$SUSFS_PATCH"
    cp -v "$WORK"/susfs4ksu/kernel_patches/fs/* "$SRC/fs/"
    cp -v "$WORK"/susfs4ksu/kernel_patches/include/linux/* "$SRC/include/linux/"
    FRAGMENTS+=("$REPO_ROOT/configs/susfs.fragment")
    SUSFS_DESC="susfs4ksu $sv @ $SUSFS_SHA"
  fi
fi
# shellcheck disable=SC2206
[ -z "${EXTRA_FRAGMENTS:-}" ] || FRAGMENTS+=(${EXTRA_FRAGMENTS})

# ------------------------------------------------------------------ 4. config
cp "$OUT/ref.config" "$OUT/.config"
( cd "$SRC" && ARCH=arm64 scripts/kconfig/merge_config.sh -m -O out out/.config "${FRAGMENTS[@]}" ) > "$DIST/merge-config.log" 2>&1 \
  || { cat "$DIST/merge-config.log" >&2; die "merge_config failed"; }
mk -s olddefconfig >/dev/null
for f in "${FRAGMENTS[@]}"; do
  while IFS= read -r line; do
    case "$line" in
      CONFIG_*=*)
        grep -qxF "$line" "$OUT/.config" || die "requested option did not survive Kconfig: $line  (from $(basename "$f"))" ;;
      "# CONFIG_"*" is not set")
        sym="${line#\# }"; sym="${sym% is not set}"
        if grep -q "^$sym=" "$OUT/.config"; then die "option should be off but is on: $sym"; fi ;;
    esac
  done < "$f"
done
log "config: every requested option is present in the final .config"

# kernel release string
WANT_RELEASE="${KERNEL_RELEASE:-${BASE_RELEASE:-$REF_RELEASE}}"
kver="$(mk -s kernelversion | tail -n1)"
lver="$(cfg_val "$OUT/.config" LOCALVERSION | tr -d '"')"; [ "$lver" = n ] && lver=""
prefix="$kver$lver"
case "$WANT_RELEASE" in
  "$prefix"*) printf '%s\n' "${WANT_RELEASE#"$prefix"}" > "$SRC/.scmversion" ;;
  *) die "wanted release '$WANT_RELEASE' does not start with '$prefix'" ;;
esac
[ "$(cfg_val "$OUT/.config" LOCALVERSION_AUTO)" = y ] || die "CONFIG_LOCALVERSION_AUTO is off; cannot set the release string"

[ "${STOP_AFTER:-}" = config ] && { cp "$OUT/.config" "$DIST/config"; log "STOP_AFTER=config"; exit 0; }

# ------------------------------------------------------------------- 5. build
log "building: $BASE_MAKE_TARGETS (-j$JOBS), log: $DIST/build.log"
# shellcheck disable=SC2086
run_make "$DIST/build.log" $BASE_MAKE_TARGETS
IMG="$OUT/arch/arm64/boot/Image"
[ -s "$IMG" ] || die "no Image produced"
[ -s "$OUT/$BASE_SYMVERS" ] || die "no $BASE_SYMVERS produced"
GOT_RELEASE="$(cat "$OUT/include/config/kernel.release")"
[ "$GOT_RELEASE" = "$WANT_RELEASE" ] || die "kernel release is '$GOT_RELEASE', wanted '$WANT_RELEASE'"

cp "$IMG" "$DIST/Image"
cp "$OUT/.config" "$DIST/config"
cp "$OUT/ref.config" "$DIST/config.reference"
cp "$OUT/$BASE_SYMVERS" "$DIST/Module.symvers"
cp "$BASELINE" "$DIST/kmi-baseline.symvers"
# names the vendor declared it needs from the kernel (qcom + xiaomi KMI symbol lists)
: > "$DIST/kmi-required.txt"
for l in abi_gki_aarch64_qcom abi_gki_aarch64_xiaomi; do
  [ ! -f "$SRC/android/$l" ] || git -C "$SRC" show "$ACTUAL_SHA:android/$l" >> "$DIST/kmi-required.txt"
done
GKI_BOOT_IMG_SIZE="$(sed -n 's/^BUILD_GKI_BOOT_IMG_SIZE=\([0-9]*\)$/\1/p' "$SRC/build.config.gki.aarch64" 2>/dev/null | head -n1)"

python3 - "$DIST/build-info.json" <<EOF
import json, sys
json.dump({
  "base": "$BASE", "flavor": "$FLAVOR", "lto": "$LTO", "susfs": "$SUSFS",
  "base_url": "$BASE_URL", "base_sha_pinned": "$BASE_SHA", "base_sha_built": "$ACTUAL_SHA",
  "base_mismatch": bool($BASE_MISMATCH),
  "kernel_release": "$GOT_RELEASE", "reference_release": "$REF_RELEASE",
  "reference_config": "${REF_CONFIG:+user REF_CONFIG}${REF_CONFIG:-$BASE_DEFCONFIG}",
  "toolchain": "$CLANG_VERSION",
  "kmi_baseline_kind": "$KMI_BASELINE", "kmi_baseline": "$BASELINE_DESC",
  "symvers_kind": "$BASE_SYMVERS",
  "patches": "${PATCHES[*]}".split(), "fragments": [f.split("/")[-1] for f in "${FRAGMENTS[*]}".split()],
  "ksu": "$KSU_DESC", "susfs_source": "$SUSFS_DESC",
  "gki_boot_img_size": "$GKI_BOOT_IMG_SIZE", "boot_partition_bytes": "$BOOT_PARTITION_BYTES",
  "device": "$DEVICE_CODENAME", "repo_commit": "$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)",
}, open(sys.argv[1], "w"), indent=2)
EOF
[ "${STOP_AFTER:-}" = build ] && { log "STOP_AFTER=build"; exit 0; }

# -------------------------------------------------- 6. preflight, then package
PF=(python3 "$REPO_ROOT/scripts/verify/preflight.py" --dist "$DIST" --repo "$REPO_ROOT")
[ -z "${VENDOR_MODULES:-}" ] || PF+=(--vendor-modules "$VENDOR_MODULES")
[ "${SKIP_QEMU:-0}" != 1 ] || PF+=(--skip-qemu)
log "preflight: config, kmi, image, qemu"
"${PF[@]}" --stages config,kmi,image,qemu || die "preflight FAILED - nothing was packaged. Report: $DIST/preflight-report.txt"

"$REPO_ROOT/scripts/package.sh" "$DIST"

log "preflight: package"
"${PF[@]}" --stages package --resume || { rm -f "$DIST"/*.zip; die "package gate FAILED - zip removed. Report: $DIST/preflight-report.txt"; }

( cd "$DIST" && sha256sum -- *.zip Image config Module.symvers preflight-report.txt preflight-report.json > SHA256SUMS )
log "done: $DIST"
sed -n '1,12p' "$DIST/preflight-report.txt"
