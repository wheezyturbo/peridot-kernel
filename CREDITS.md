# Credits and licences

The scripts, documentation and configuration in this repository are licensed
under the GNU General Public License, version 2 only (see `LICENSE`), the
licence of the Linux kernel they build.

This repository contains no kernel source tree, no toolchain, no Xiaomi or
Qualcomm binaries and no installer binaries. They are fetched at build time
from the places below, at the exact commits recorded in `pins.env`.

| What | Where it comes from | Licence | How it is used |
|---|---|---|---|
| Android Common Kernel `android14-6.1` | Google, android.googlesource.com/kernel/common | GPL-2.0 | base `stock`, fetched at build time |
| LineageOS peridot kernel | LineageOS/android_kernel_xiaomi_sm8635 (`lineage-24.0`) | GPL-2.0 | base `lts`, fetched at build time |
| ADIOS I/O scheduler 3.2.0 (`block/adios.c`) | Masahito Suzuki; copy taken from Mohithash/kernel_xiaomi_sm8635 `theettam-2.8` @ `38d491869bb5` | GPL-2.0 | vendored as `patches/common/0001-*.patch`, unmodified source file |
| KernelSU-Next | KernelSU-Next/KernelSU-Next | GPL-2.0 (kernel part) | flavor `ksun`, fetched at build time |
| KernelSU-Next with SUSFS glue | pershoot/KernelSU-Next `dev-susfs` | GPL-2.0 | only with `SUSFS=1` |
| susfs4ksu | simonpunk, gitlab.com/simonpunk/susfs4ksu | GPL-2.0 | only with `SUSFS=1` |
| AnyKernel3 | osm0sis/AnyKernel3 | AnyKernel3 licence (see its `LICENSE`, shipped inside every zip); bundles busybox (GPL-2.0) and magiskboot (GPL-3.0) binaries | installer inside the flashable zip, fetched at build time |

## Ideas and hard-won knowledge taken from other peridot projects

No code was copied from these, but this repository would be worse without
what they wrote down:

- **Mohithash/kernel_xiaomi_sm8635 (Theettam)** - `docs/BOOT-NOTES.md`: the
  rule that a clean compile proves nothing, the Module.symvers CRC gate, the
  two documented bootloops (`CGROUP_PIDS`/`CGROUP_DEVICE`,
  `BRIDGE_NETFILTER`/`NF_TABLES`), full-SHA pinning, the "accepted drift"
  idea, and the BORE port that `docs/DESIGN.md` assesses.
- **ZxAlif-ID/Flavenz-Kernel-Peridot** - building pure ACK at the commit in
  Xiaomi's stock kernel string, the `CFS_BANDWIDTH` bootloop report, the
  RAM-only `fastboot boot` test idea, the forbidden-config gate.
- **sakanamaru/Flavenz-Kernel-SukiSU-Peridot** and
  **Kyne0328/peridot-bakasu-kernel** - the full SHA of the stock ACK commit
  and of the KernelSU-Next `dev-susfs` commit; the idea of checking stock
  modules' imported CRCs directly.
- **huyinayena-commits/peridot-kernel-builder** - a required-symbols list as
  a second gate.
- **WildKernels/GKI_KernelSU_SUSFS** - emptying the GKI protected-exports
  list for self-signed GKI builds.

Source for any binary built from this repository: this repository at the
commit recorded in the zip's `build-info.json`/report, plus the upstream
commits in `pins.env`. Nothing else goes in.
