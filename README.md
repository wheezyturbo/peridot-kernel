# peridot-kernel

Build scripts for a custom GKI kernel for the **Xiaomi POCO F6 / Redmi Turbo 3**
(codename `peridot`, Snapdragon 8s Gen 3 / SM8635, `android14-6.1`).

> **Status: compile-verified, not boot-tested.**
> No build from this repository has ever run on a phone. The automatic checks
> pass "all checks available without a phone" and nothing stronger: the QEMU
> test machine has none of the F6's Qualcomm hardware, bootloader, firmware
> or vendor modules, so it cannot show that the kernel boots on the device.
> Read [docs/TESTING.md](docs/TESTING.md) before flashing anything. You need
> an unlocked bootloader (unlocking erases the phone) and the stock
> `boot.img` of your exact ROM version to recover.

This repository contains no kernel source and no binaries. It contains the
recipe: pinned inputs, one small patch, config fragments, and the checks.

## What it is

An **Image-only** kernel: the zip replaces the kernel inside the `boot`
partition of the active slot and nothing else. Your ROM's `vendor_dlkm`,
`vendor_boot`, `dtbo` and `init_boot` stay stock, so every hardware driver
keeps coming from the ROM. That is only possible if the new kernel is
binary-compatible with those prebuilt drivers, and most of this repository
exists to check that before you flash.

## Bases and flavors

| Base | For | Source |
|---|---|---|
| `stock` (default) | Xiaomi HyperOS | pure Android Common Kernel 6.1.138, the commit in Xiaomi's own kernel string |
| `lts` | LineageOS / AOSP-based ROMs | LineageOS peridot kernel, 6.1.176 |

| Flavor | Root | Note |
|---|---|---|
| `clean` (default) | none | boot-test this one first |
| `ksun` | KernelSU-Next v3.3.0 built in | optional `SUSFS=1` |

Use the base that matches your ROM. The wrong one is expected to bootloop.

## Features

| Feature | State in this kernel | Default at runtime | Turn on / off |
|---|---|---|---|
| Stock tick rate, preemption, page size, CFI, shadow call stack, MODVERSIONS | identical to the ROM's kernel, enforced by the build | - | not changeable |
| MGLRU | already in stock, unchanged | on | - |
| ADIOS I/O scheduler | added | **off** (ROM's scheduler stays) | `echo adios > /sys/block/sda/queue/scheduler` |
| TCP BBR (v1) | added | **off** (CUBIC stays default) | `sysctl -w net.ipv4.tcp_congestion_control=bbr` |
| DAMON proactive reclaim | added | **off** | `echo Y > /sys/module/damon_reclaim/parameters/enabled` |
| KFENCE deferrable timer | on | on | build-time (`configs/tuning.fragment`) |
| ThinLTO | optional build (`LTO=thin`) | not in default builds | build-time |
| KernelSU-Next | flavor `ksun` only | - | choose the flavor |

The runtime switches need root and reset at reboot.

Deliberately **not** included, with reasons in [docs/DESIGN.md](docs/DESIGN.md):
BORE scheduler, `HZ=300`, CAKE, zram changes, lazy RCU by default, wakelock
blockers, overclock/undervolt, thermal or charging changes, benchmark
detection. An Image-only kernel that keeps the vendor's drivers has little
room to make games faster; this one aims to be verifiably compatible and to
give you a few knobs worth measuring.

## Build

Ubuntu 24.04:

```
sudo apt install clang-18 lld-18 llvm-18 make bc bison flex libssl-dev libelf-dev dwarves \
                 ccache zip unzip cpio lz4 python3 python3-yaml shellcheck qemu-system-arm \
                 erofs-utils e2fsprogs git
tests/run.sh                       # static checks + unit tests, no kernel needed
scripts/build.sh stock clean       # or: lts clean | stock ksun | lts ksun
```

Output in `dist/<base>-<flavor>/`: the AnyKernel3 zip, raw `Image`,
`config`, `Module.symvers`, `SHA256SUMS`, and `preflight-report.txt/.json`.
Options (`LTO=thin`, `SUSFS=1`, `VENDOR_MODULES=`, `REF_CONFIG=`,
`KERNEL_RELEASE=`) are described at the top of `scripts/build.sh`.

On GitHub the **build** workflow runs when a build input changes on `main`, or
by hand: Actions -> **build** -> Run workflow. It builds all four
base/flavor combinations by default and uploads the files as run artifacts.
It never publishes a release.

## The pre-flash checker

`scripts/build.sh` runs `scripts/verify/preflight.sh` after every build. If a
check fails, nothing is packaged.

1. **Config** - known-bootloop options off; tick rate, preemption, CFI, page
   size, MODVERSIONS and about 64 more options equal to the ROM kernel's config; no
   unexplained difference from stock.
2. **KMI** - every exported-symbol checksum identical to the baseline; with
   `VENDOR_MODULES=<your ROM's vendor_dlkm image or .ko folder>`, every
   checksum each real driver imports, and each driver's vermagic.
3. **Image** - valid arm64 kernel, fits a GKI boot image, right version
   string, embedded config.
4. **QEMU** - boots in an emulator to a tiny init program; fails on panic,
   Oops, BUG, CFI failure or hang.
5. **Package** - the zip accepts only `peridot` and writes only `boot`.

Anything that could not be checked is reported as SKIPPED, never as a pass.

You can run it by hand on any build directory:

```
scripts/verify/preflight.sh dist/stock-clean /path/to/vendor_dlkm.img
```

## Not verified (read this)

- **Nothing has been booted on a phone.**
- The `stock` base commit could not be downloaded in the environment where
  this was written (Google's server was unreachable, and no GitHub mirror has
  that commit). The scripts were exercised against the newest commit of the
  same Google release branch that a mirror does have (same 6.1.138), with an
  explicit "unpinned" override. The pinned commit is fetched and verified by
  hash in CI; the first CI run is its first real test.
- SUSFS (`SUSFS=1`) has never been built: its source host was unreachable.
  The build stops if its patch does not apply.
- ThinLTO has never been built here.
- The `lts` stock-config fragment list is inferred from the tree, not
  confirmed with a ROM maintainer.
- The peridot boot partition size is not known to us; that check is skipped.
- `fastboot boot` is described from other projects' reports, not from our
  own test.

Exact results of what *was* run are in [docs/VERIFICATION.md](docs/VERIFICATION.md).

## Documents

- [docs/TESTING.md](docs/TESTING.md) - step-by-step first test and recovery
- [docs/DESIGN.md](docs/DESIGN.md) - every decision and every rejected tweak
- [docs/VERIFICATION.md](docs/VERIFICATION.md) - what was checked, with results
- [CREDITS.md](CREDITS.md) - sources and licences

## Licence

GPL-2.0-only for everything in this repository. Kernels built with it are
GPL-2.0; the corresponding source is this repository at the commit named in
the build report plus the upstream commits in `pins.env`.

No warranty. You flash at your own risk.
