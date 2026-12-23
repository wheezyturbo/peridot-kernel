#!/usr/bin/env bash
# Shared helpers. Sourced, never executed.
# shellcheck shell=bash

log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
warn() { printf '[%s] WARNING: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die()  { printf '::error::%s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

is_full_sha() { [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }

# load_pins <base>: source pins.env and map <BASE>_* onto BASE_* variables.
load_pins() {
  local base="$1" up v
  # shellcheck source=../../pins.env
  source "$REPO_ROOT/pins.env"
  case "$base" in stock|lts) ;; *) die "unknown base '$base' (stock|lts)" ;; esac
  up=$(printf '%s' "$base" | tr '[:lower:]' '[:upper:]')
  for v in URL SHA BRANCH_HINT SUBLEVEL DEFCONFIG SCMVERSION BUILD_NUMBER RELEASE KMI_BASELINE MAKE_TARGETS SYMVERS; do
    local src="${up}_${v}"
    printf -v "BASE_${v}" '%s' "${!src-}"
  done
  is_full_sha "$BASE_SHA" || die "${up}_SHA in pins.env is not a full 40-char SHA"
  local p
  for p in KSUN_SHA KSUN_SUSFS_SHA SUSFS_SHA AK3_SHA; do
    is_full_sha "${!p}" || die "$p in pins.env is not a full 40-char SHA"
  done
}

# fetch_pinned <url> <sha> <dir> [branch-hint] [full]
# Leaves <dir> checked out at exactly <sha>, or dies. Never falls back to a
# branch tip: the hint is only a place to look for the SHA.
fetch_pinned() {
  local url="$1" sha="$2" dir="$3" hint="${4:-}" full="${5:-}" i ok=0
  is_full_sha "$sha" || die "fetch_pinned: '$sha' is not a full SHA"
  if [ -d "$dir/.git" ] && [ "$(git -C "$dir" rev-parse HEAD 2>/dev/null)" = "$sha" ]; then
    log "reusing $dir @ ${sha:0:12}"
    return 0
  fi
  rm -rf "$dir"; mkdir -p "$dir"
  git -C "$dir" init -q
  git -C "$dir" remote add origin "$url"
  for i in 1 2 3; do
    if [ "$full" = full ]; then
      # full history wanted (KernelSU derives its version from the commit count)
      if git -C "$dir" fetch -q --tags origin '+refs/heads/*:refs/remotes/origin/*' \
         && { git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null || git -C "$dir" fetch -q origin "$sha"; }; then ok=1; break; fi
    else
      if git -C "$dir" fetch -q --depth=1 origin "$sha"; then ok=1; break; fi
      if [ -n "$hint" ] && git -C "$dir" fetch -q --filter=blob:none origin "refs/heads/$hint" \
         && git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null; then ok=1; break; fi
    fi
    warn "fetch of ${sha:0:12} from $url failed (attempt $i/3)"
    sleep $((i * 10))
  done
  [ "$ok" = 1 ] || die "could not fetch $sha from $url"
  git -C "$dir" -c advice.detachedHead=false checkout -q "$sha"
  [ "$(git -C "$dir" rev-parse HEAD)" = "$sha" ] || die "$dir is not at pinned $sha after checkout"
  log "fetched $url @ $sha"
}

# apply_patch_hard <srcdir> <patch>: no fuzz, no rejects, no swallowed errors.
apply_patch_hard() {
  local src="$1" p="$2"
  [ -s "$p" ] || die "patch missing or empty: $p"
  git -C "$src" apply --check --whitespace=nowarn "$p" || die "patch does not apply cleanly: $p"
  git -C "$src" apply --whitespace=nowarn "$p" || die "patch failed while applying: $p"
  log "applied $(basename "$p")"
}

cfg_val() {  # cfg_val <config-file> <SYMBOL> -> value, or 'n' when unset
  local v
  v=$(sed -n "s/^CONFIG_$2=//p" "$1" | head -n1)
  printf '%s' "${v:-n}"
}
