# Verification log

What was actually run on 2026-12-23, and what came out. Nothing here was run
on a phone. Environment: Linux container, 2 cores, 7 GB RAM, Ubuntu clang
18.1.3 / LLD 18.1.3, pahole 1.25, QEMU 8.2.2 (TCG, `-M virt -cpu max`),
shellcheck 0.9.0. All builds `LTO=none`.

## 1. Static checks and unit tests (`tests/run.sh`)

- `bash -n` on all shell files: pass.
- `shellcheck -x -S warning` on all scripts except the AnyKernel3 installer
  script (sourced by AnyKernel3's busybox shell): no findings.
- Workflow YAML parses; jobs `matrix`, `build`.
- 53 unit tests pass without a kernel; 4 more (QEMU) pass with a built Image.
  The CRC gate tests cover synthetic CHANGED, REMOVED, ADDED, accepted-drift
  and required-symbol cases, and the command's exit codes.

## 2. Bases

| Base | Pinned commit | Built locally? |
|---|---|---|
| `lts` | `db0c2edbbf0e825a9df05c2da98d1359ed6f5780` | **yes, the pinned commit**, fetched by SHA from GitHub |
| `stock` | `0c3d559bcd85c64dae9c9c9687abbe5347fff3ad` | **no.** android.googlesource.com was unreachable and the commit is not on `aosp-mirror/kernel_common` or any other GitHub repository tried. Built instead: `6337dbdbee758f7ecde2b0b1ea8662826ac58f4d`, the tip of the same Google release branch `android14-6.1-2025-06` on the GitHub mirror (dated 2025-11-18, also 6.1.138), with `ALLOW_BASE_MISMATCH=1`. The pinned commit is probably a later commit of that branch; that is an inference, not checked. Every report and zip of these builds is marked UNPINNED. |

The full `stock` SHA is taken from two reference projects; its existence is
unconfirmed until CI fetches it.

## 3. Patches and configuration

- `patches/common/0001` (ADIOS) applies with `git apply --check` to the
  `stock` stand-in and to pinned `lts`.
- `patches/lts/prep/0001` (host tool `certs/extract-cert.c`) was needed: the
  untouched LineageOS tree does not build outside the Android build
  environment (`use of undeclared identifier 'key_pass'`).
- Final `.config` vs the base's stock config, both bases, flavor `clean` -
  exactly these lines and nothing else:
  `DAMON_PADDR=y DAMON_RECLAIM=y DEFAULT_CUBIC=y KFENCE_DEFERRABLE=y
  MQ_IOSCHED_ADIOS=y TCP_CONG_ADVANCED=y TCP_CONG_BBR=y`; `ksun` adds
  `KSU=y`. Both bases have `HZ=250` and `LTO_NONE` in stock.
- `LTO=thin` was configured (not built) on `lts`: adds `LTO`, `LTO_CLANG`,
  `LTO_CLANG_THIN`, removes `LTO_NONE`.
- Two mistakes were caught by the "requested option must survive" and
  "no unexpected drift" checks while writing the fragment: `TCP_CONG_BBR`
  silently dropped without `TCP_CONG_ADVANCED`, and `TCP_CONG_BIC=m`
  appearing as a side effect.

## 4. Compiles and preflight results

Full compile of `stock`/`clean` (`Image modules`): about 31 minutes, no
errors. `CONFIG_WERROR=y` stayed on in every build, so any C compiler warning
would have stopped it. The first `stock` build log held 17 lines containing
"warning" that were not examined before an incremental rebuild overwrote the
log; the rebuild logs contain none. Full compile of the `lts` baseline: about
20 minutes with a partly warm ccache; its only warnings are the tree's own
duplicate-Makefile-recipe notices. The other builds were incremental in
the same tree.

| Build | PASS | FAIL | WARN | SKIPPED | NOT RUN | Verdict |
|---|---|---|---|---|---|---|
| stock / clean (stand-in commit) | 27 | 0 | 1 | 3 | none | development build on an unpinned base - passed all checks available without a phone |
| stock / ksun (stand-in commit) | 27 | 0 | 1 | 3 | none | same |
| lts / clean (pinned commit) | 28 | 0 | 0 | 3 | none | passed all checks available without a phone |
| lts / ksun (pinned commit) | 28 | 0 | 0 | 3 | none | passed all checks available without a phone |

- WARN (stock only): `pinned-base` - not the pinned commit.
- SKIPPED (all four): `vendor-module-crcs`, `vendor-module-vermagic` (no
  real Xiaomi/ROM modules were available), `fits-boot-partition` (partition
  size unknown).
- NOT RUN: `LTO=thin` builds; `SUSFS=1` builds; the GitHub workflow itself.

KMI stage:

| Build | Baseline | changed | removed | added |
|---|---|---|---|---|
| stock / clean | 8,466 CRCs from `android/abi_gki_aarch64.stg` | 0 | 0 | 7,190 |
| stock / ksun | same | 0 | 0 | 7,190 |
| lts / clean | 15,618 exports of the base built with its stock config | 0 | 0 | 0 |
| lts / ksun | same | 0 | 0 | 0 |

"added" on `stock` are exports that exist in any untrimmed build but are not
part of Google's KMI list; they are not caused by our changes. That a plain
`make` build with clang 18 reproduces all 8,466 published CRCs also confirms
the `.stg` file is usable as a baseline. The `lts` baseline from a full build
and from a later incremental rebuild were byte-identical.

QEMU stage (all four): booted to the test init in about 1.5 s of guest time,
correct release string, no WARNING/Oops/panic/CFI failure, default TCP
congestion control `cubic`, `bbr` offered, DAMON reclaim `N`,
`/proc/config.gz` present, I/O schedulers `[none] mq-deadline kyber adios
bfq` with ADIOS selectable on a loop device. `ksun`: the KernelSU driver
logged 53 initialisation lines, none reporting an error.

## 5. Can the checker fail? (deliberately broken inputs)

- **Real build with a documented bootloop option** (`lts` + `CONFIG_CGROUP_PIDS=y`
  via `EXTRA_FRAGMENTS`): compiled without any error or warning, then
  `preflight` FAILED - config gate (forbidden option, unexpected drift) and
  KMI gate: **5,686 of 15,618 CRCs changed**, including `__put_task_struct`,
  `wake_up_process` and `sched_setscheduler`, the symbols named in the
  Theettam bootloop notes. Nothing was packaged.
- Module check on real 6.1 `.ko` files (the 60 GKI modules of our own stock
  build, as a stand-in for vendor modules): 3,592 imported CRCs, all match;
  after overwriting CRCs in `Module.symvers`: FAIL with per-module detail.
- QEMU: an init that exits immediately -> FAIL "kernel panic"; an Image with
  its first megabyte of code zeroed -> FAIL; a marker with a different nonce
  is not accepted. Run against the `stock`/`clean` and `lts`/`ksun` Images.
- QEMU could not start at first (missing network option ROM): reported as
  FAIL, not as a pass; fixed with `-nic none`.
- Unit tests: forbidden options, changed `HZ`, dropped CFI/SCS/MODVERSIONS/
  PREEMPT/4K pages, wrong device, other partition, extra payload, different
  Image in the zip, wrong vermagic, missing inputs -> SKIPPED.

## 6. Packaging

Four AnyKernel3 zips were produced (about 17 MB each) and passed the package
gate: 13 entries, `Image` identical to the checked one, device `peridot`
only, `BLOCK=boot`, `IS_SLOT_DEVICE=1`, `split_boot` + one `flash_boot`, the
11 installer files byte-identical to AnyKernel3 at the pinned commit. The
installer was **not executed** (it needs an Android recovery).

`scripts/repack-boot.py` was exercised with a synthetic header-v4 boot image
wrapped around a real Image; not with a real Xiaomi `boot.img`.

## 7. Not done / unresolved

1. No boot on a POCO F6. No real vendor module was checked.
2. `stock` at the pinned commit: not fetched, not built (section 2).
3. `SUSFS=1`: gitlab.com unreachable; `SUSFS_SHA` is copied from a reference
   project and unverified; the patch has never been applied by us.
4. `LTO=thin`: never compiled.
5. GitHub Actions workflow: YAML validated only, never executed. Action SHAs
   were resolved with `git ls-remote` (checkout v7.0.1, cache v6.1.0,
   upload-artifact v7.0.2).
6. `lts` stock config fragment list and the natural release string
   (`6.1.176-gdb0c2edbbf0e`) are not confirmed against a real ROM build.
7. Boot partition size on peridot: unknown, check skipped.
8. Clang 18 instead of Google's clang 17 for this branch.

## Update, 24 December 2026

The tables above describe the first local builds. Since then, in GitHub Actions:

- The pinned `stock` commit was fetched and built. The owner's phone (HyperOS
  OS3.0.303.0.WNPINXM) reports the same kernel release string.
- `lts` @ 6.1.176 was checked against the 768 module files (400 vendor_dlkm, 60
  system_dlkm, 308 vendor_boot; many are in more than one place) of the official
  lineage-24.0-20261127 build: no CRC mismatch, no unresolved symbol.
- That build ships 6.1.182, so the `lts` pin moved to the same commit. Results
  for the current pin are in the reports attached to each workflow run.

Still true: nothing has been booted on a phone.

Current `lts` pin (6.1.182, Actions run 51467498419), both flavors: 31 checks
passed, none skipped. All 41,036 symbol imports of the 768 LineageOS module files
were satisfied with matching CRCs. `stock`: 29 passed, 2 skipped (real drivers).
