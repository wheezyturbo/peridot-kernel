# Design decisions

This file records what the kernel changes, why, what was rejected, and how
every claim is checked. If something here and the code disagree, the code is
what gets built: fix the document.

## 1. The one constraint everything follows from

The zip replaces the kernel inside `boot` and nothing else. Display, touch,
camera, Wi-Fi, modem, UFS, GPU, fingerprint and charging drivers are prebuilt
modules in the ROM's `vendor_dlkm` (plus Google's GKI modules in
`system_dlkm`). They were compiled against the ROM's own kernel and stay as
they are.

A module records a checksum (CRC) of the type signature of every kernel
symbol it imports. At load time the kernel compares them with its own. One
mismatch and the module is refused; refuse the display or UFS driver and the
phone bootloops. A config option that adds one field to a shared structure is
enough, and **the kernel still compiles cleanly**. Other peridot projects
have bootlooped exactly this way (`CREDITS.md`).

So the rules are:

1. No exported-symbol CRC may change or disappear. The build fails otherwise.
2. Things the modules have compiled in but that no CRC covers (tick rate
   `HZ`, preemption model, page size, CFI mode) must equal the stock value.
   The build fails otherwise.
3. Anything else is allowed only if it is explained below and can be turned
   off.

## 2. Two bases

| | `stock` | `lts` |
|---|---|---|
| For | Xiaomi HyperOS (and ROMs that reuse Xiaomi's `vendor_dlkm`) | LineageOS / AOSP ROMs that build their vendor modules from the LineageOS kernel tree |
| Source | Android Common Kernel `android14-6.1`, the commit in Xiaomi's kernel string `6.1.138-android14-11-g0c3d559bcd85` | `LineageOS/android_kernel_xiaomi_sm8635`, `lineage-24.0`, 6.1.182 |
| Stock config | `gki_defconfig` | `gki_defconfig` + `vendor/pineapple_GKI.config` + `vendor/peridot_GKI.config` (assumed, see 9) |
| KMI baseline | the CRCs Google publishes in the tree itself (`android/abi_gki_aarch64.stg`) | two-pass: the untouched tree is built first with the stock config and its exports recorded |
| `uname -r` | reproduced exactly: `6.1.138-android14-11-g0c3d559bcd85-ab14529422` | whatever the untouched tree produces, or `KERNEL_RELEASE=` |

Why two KMI baselines. For `stock`, the vendor modules were built against
Google's signed GKI image, and the `.stg` file at the same commit is Google's
own record of that image's exported CRCs, so it is the authoritative baseline
and needs no extra build. For `lts` the tree is a device kernel carrying
Qualcomm changes; its `.stg` does not describe it (in the comparable Theettam
tree 5,844 of 8,826 shared symbols differ from the `.stg`), so the only
honest baseline is a build of the untouched tree. Kbuild's dependency
tracking makes the second pass incremental.

"Untouched" has one exception, and the build enforces its limits: the
LineageOS tree's host program `certs/extract-cert.c` does not compile against
a normal host OpenSSL (it is normally built inside the Android build
environment), so `patches/lts/prep/` fixes that one host tool before the
baseline pass. `build.sh` refuses any prep patch that touches a path outside
`certs/extract-cert.c`, `scripts/` or `tools/`, i.e. anything that is compiled
into the kernel.

**Pick the base that matches the ROM. A `stock` Image on a LineageOS ROM, or
the reverse, is expected to bootloop.** `docs/TESTING.md` step 2 shows how to
tell.

## 3. What is changed (both bases, both flavors)

Format: what / why / KMI risk / how to turn it off.

### 3.1 ADIOS I/O scheduler, available but not default
- **What:** `block/adios.c` (ADIOS 3.2.0, Masahito Suzuki, GPL-2.0) as a
  built-in elevator. `CONFIG_MQ_IOSCHED_ADIOS=y`.
- **Why:** a latency-adaptive scheduler that some peridot kernels ship as
  default. It is here so it can be A/B-tested against the ROM's choice, not
  because it is known to be better on UFS 4.0, where the device does most of
  the scheduling itself. No measurement backs a default.
- **KMI risk:** none expected: one new file, registers an elevator, touches
  no existing structure or export. Covered by the CRC gate.
- **Off:** it is off until you select it:
  `echo adios > /sys/block/sda/queue/scheduler` (root). Reboot reverts.
  The `MQ_IOSCHED_DEFAULT_ADIOS` hook of the source tree is not carried, and
  the config gate forbids it.

### 3.2 TCP BBR (v1) available, CUBIC stays default
- **What:** `CONFIG_TCP_CONG_ADVANCED=y`, `CONFIG_TCP_CONG_BBR=y`,
  `CONFIG_DEFAULT_CUBIC=y`; BIC/Westwood/HTCP explicitly off.
- **Why:** BBR can help on lossy mobile links, and can hurt fairness and
  battery on others. That is a per-network trade-off, so it is a choice, not
  a default. `fq` is already built into stock for pacing.
- **KMI risk:** none expected: self-contained congestion-control module
  using the existing private area of the socket.
- **Off:** it is off by default (`cubic`). Try it with
  `sysctl -w net.ipv4.tcp_congestion_control=bbr` (root); reboot reverts.
  The QEMU stage checks that the default is still `cubic` and `bbr` is
  listed.

### 3.3 DAMON physical-address monitoring + DAMON_RECLAIM, off at runtime
- **What:** `CONFIG_DAMON_PADDR=y`, `CONFIG_DAMON_RECLAIM=y`. Stock already
  has `DAMON`, `DAMON_VADDR`, `DAMON_SYSFS`.
- **Why:** proactive reclaim of cold memory before pressure builds. With
  MGLRU and lmkd already active on Android the benefit is unproven, so it
  ships disabled for A/B testing.
- **KMI risk:** low: upstream code, no new fields in shared structures
  (`PAGE_IDLE_FLAG` is already selected by stock's `DAMON_VADDR`). Covered
  by the CRC gate and the config-drift gate.
- **Off:** it is off: `/sys/module/damon_reclaim/parameters/enabled` is `N`
  (checked in QEMU). Enable with `echo Y > ...enabled` (root).

### 3.4 `CONFIG_KFENCE_DEFERRABLE=y`
- **What:** KFENCE's 500 ms sampling timer becomes deferrable.
- **Why:** stock wakes an idle CPU every sample interval just to re-arm a
  memory-error detector. The upstream Kconfig text recommends the deferrable
  timer where idle power matters. The cost: sampling pauses while the system
  is idle, when little is allocating anyway. KFENCE stays on.
- **KMI risk:** none: timer flag inside `mm/kfence`.
- **Off:** remove the line from `configs/tuning.fragment` and rebuild.

### 3.5 Emptied GKI protected-exports list (necessary, not a tweak)
- **What:** `android/abi_gki_protected_exports_*` is emptied before the
  build.
- **Why:** with `CONFIG_MODULE_SIG_PROTECT`, a module that is not signed by
  the key built into *this* kernel may not export a symbol on that list.
  Google's GKI modules in `system_dlkm` (zsmalloc, zram, bluetooth, ...) are
  signed with Google's key, which a self-built Image cannot verify, so they
  would be refused with `-EACCES`. Every GKI custom kernel that keeps the
  stock `system_dlkm` does this.
- **Cost:** one hardening feature is weakened: an unsigned module may now
  provide those symbols. Loading a module still needs root and SELinux
  permission, and `MODULE_SIG_FORCE` is off in stock too.
- **KMI risk:** none: changes a generated lookup table, no CRC, no struct.
- **Off:** not optional for an Image-only kernel.

### 3.6 Kernel release string
`stock` reproduces Xiaomi's `uname -r` exactly, because init scripts and
module loaders may build paths from it. `/proc/version` still shows this
project's build host and compiler; nothing is hidden. If your phone reports a
different string, stop: your ROM was built from a different commit than the
pinned one (`docs/TESTING.md` step 2).

### 3.7 Optional: ThinLTO (`LTO=thin`), not default
- **Why not default:** stock `gki_defconfig` for 6.1 uses no LTO. ThinLTO
  changes code generation everywhere, and a CRC is a hash of type
  signatures, not of generated code, so **the KMI gate cannot validate it**.
  Expected gain is a few percent at best and unmeasured here. It was not
  compiled in the authoring environment (7 GB RAM).
- **Recommendation:** boot-test the default build first; treat `LTO=thin` as
  a separate experiment with its own boot test.

### 3.8 Flavor `ksun`
KernelSU-Next v3.3.0 at a pinned full SHA, linked in as `drivers/kernelsu`
with the same three edits its own `setup.sh` makes (done by `build.sh` so no
downloaded script runs). It hooks through kprobes, which stock GKI already
enables; no core kernel source is patched. v3.3.0 was chosen because the
Theettam project records it booting on this device family; newer tags exist
and are not evaluated here.

`SUSFS=1` additionally fetches susfs4ksu (pinned SHA, version string
checked), applies its kernel patch with `git apply --check` (no fuzz, no
rejects tolerated, no `|| true`) and switches to the pinned `dev-susfs`
KernelSU-Next tree. A reference project carries a *rebased* copy of that
patch for this exact ACK commit, which suggests the upstream patch may not
apply as-is; if so the build stops, by design. SUSFS exists to hide root from
apps; this repository takes no position on using it and has not built it.

## 4. Evaluated and rejected

| Candidate | Decision | Reason |
|---|---|---|
| **BORE scheduler** (Theettam port) | **left out** | Read from source. KMI: the new `sched_entity` fields are placed in all four `ANDROID_KABI_RESERVE` slots with `ANDROID_KABI_USE`, which genksyms does not see, so CRCs should hold; the cost is that no reserve slot is left for a future Google fix. Runtime switch: `kernel.sched_bore=0` only removes the burst penalty. The same `#ifdef` also changes `sysctl_sched_latency` 6 ms -> 24 ms, `min_granularity` -> 3 ms, `wakeup_granularity` -> 4 ms and tunable scaling to NONE at compile time, and the tree sets `sched_child_runs_first=1`; none of that reverts with the sysctl, and three of those variables are exported to vendor modules. So it is **not runtime-disableable as implemented**, which was the condition. Its interaction with Qualcomm's vendor scheduler hooks on HyperOS is also untested by anyone we could find. Revisit only after `clean` boots, as its own flavor with its own baseline. |
| `CONFIG_HZ=300` | rejected | Stock is 250 on both bases. Vendor modules have `HZ` compiled into every `msecs_to_jiffies(constant)`; no CRC covers it, so their timeouts would silently be 20 % off. |
| CAKE qdisc | rejected (placebo here) | A shaper for a router that knows the link rate. A phone is an endpoint on Wi-Fi/cellular whose bottleneck queue is in the modem or the access point. `fq` and `fq_codel` are already in stock. |
| MGLRU | nothing to do | Already `CONFIG_LRU_GEN=y` and enabled by default in stock. |
| zram lz4/zstd, zram writeback | rejected (not ours) | `CONFIG_ZRAM=m`: zram is a GKI *module* shipped by the ROM in `system_dlkm`, not part of the Image. lz4 and zstd are already built into stock and selectable by the ROM. Building zram into the Image would collide with the ROM's module. Writeback is a property of the ROM's `zram.ko` and fstab. |
| RCU lazy on by default | rejected for now | Stock builds `RCU_LAZY` with Google's `RCU_LAZY_DEFAULT_OFF`. Turning it on only acts on callback-offloaded CPUs, which depends on the device's kernel command line that we cannot see, and Google ships it off deliberately. Changing a boot-time default with no way to measure or switch it at runtime is not justified. Both symbols are in the invariants list. |
| Boeffla wakelock blocker | rejected | Saves power by making the kernel ignore wakelocks drivers asked for. Theettam documents it blocking modem/IPA/Bluetooth locks on this device family (VoLTE/data risk). It patches the wakeup hot path, and fixes a symptom instead of the offending driver. |
| `SYSVIPC` | not offered | Needs a patch that relocates two `task_struct` members into KABI reserve slots; without it: bootloop. Out of scope for a daily/gaming kernel; forbidden by the config gate. |
| `CFS_BANDWIDTH`, `CGROUP_PIDS`, `CGROUP_DEVICE`, `BRIDGE_NETFILTER`, `NF_TABLES` | forbidden | Documented bootloops on peridot. `configs/forbidden.list`. |
| Overclock, undervolt, thermal limit changes, charging current | not done | Out of bounds for this project; also live in vendor modules/device tree, which are not touched. |
| "Benchmark detection" / uname spoofing per app | not done | Deception, not performance. |
| `-O3`, `-mcpu=`, Polly | rejected | Unmeasured, and invisible to the KMI gate for the same reason as ThinLTO. |
| Disabling KFENCE, UBSAN traps, debug info, `IKHEADERS`, CFI or SCS for speed | rejected | Hardening and stock parity stay. The config gate compares each to stock. |

Honest summary: with stock vendor modules, a fixed tick rate and the vendor's
own scheduler/thermal/cpufreq logic in modules, **an Image-only GKI kernel
has little room to make games faster.** What this build offers is a
verifiable, stock-compatible kernel with a few opt-in knobs to measure, and
optionally root. Anyone promising large FPS gains from an Image-only kernel
on this phone should show their measurements.

## 5. Gates (`scripts/verify/preflight.sh`)

Run by `scripts/build.sh` after every build, locally and in CI. A FAIL stops
before packaging; a zip that fails the package gate is deleted.

| Stage | Checks |
|---|---|
| config | forbidden options off; 72 options identical to the stock reference config (HZ, PREEMPT, CFI, SCS, page size, MODVERSIONS, ...); every requested option present; **no other difference from stock at all** unless allow-listed (catches Kconfig `select` side effects) |
| kmi | every baseline CRC unchanged and present; vendor-declared symbols (qcom + xiaomi KMI lists) present; with `VENDOR_MODULES=`: every CRC imported by each real `.ko` and each module's vermagic |
| image | arm64 header, 4K pages, fits the GKI boot image size, `Linux version` banner equals the expected release, embedded config identical to the shipped config, flavor content |
| qemu | boots in `qemu-system-aarch64 -M virt` to a tiny static init that prints a per-run random marker; FAIL on panic/Oops/BUG/CFI failure/hang; reads back runtime defaults (CUBIC default, BBR offered, DAMON reclaim off, ADIOS offered but inactive) and switches a loop device to ADIOS once so its init path runs; for `ksun`, the driver must log its initialisation |
| package | zip integrity, Image identical to the checked one, only `peridot` accepted, only `boot` of the active slot written, no other payload, installer files identical to pinned AnyKernel3 |

A check whose input is missing is SKIPPED, never PASS. The best possible
verdict is "passed all checks available without a phone".

**What QEMU proves and does not.** It proves the Image is a working arm64
kernel: it relocates itself, brings up the MMU, scheduler,
CFI/SCS-instrumented code paths, initramfs and userspace. It proves nothing
about the phone: no Qualcomm SoC, no Xiaomi bootloader or device tree, no
firmware, and none of the vendor modules whose loading is the actual risk.

`tests/` exercises every gate with a deliberately broken input (changed CRC,
removed symbol, forbidden option, changed HZ, wrong device, extra partition,
corrupted Image, panicking init) so that a green result means something.

## 6. Pinning

Everything external is in `pins.env` as a full 40-character commit SHA and is
fetched by SHA; `build.sh` re-checks `HEAD` afterwards and never falls back
to a branch tip. GitHub Actions are pinned by commit SHA. The compiler is the
Ubuntu 24.04 `clang-18` package (major version enforced), not a downloaded
tarball: nothing unsigned is executed on the build host.

## 7. Toolchain

Google builds this branch with AOSP clang r487747c (17.0.2). This project
uses distribution clang 18.1.3 because it is what the free runner provides
from a signed archive and what the build was actually verified with. CRCs do
not depend on the compiler. Code generation does, and only a boot test covers
that.

## 8. Layout

```
pins.env                     every external input
configs/                     fragments and gate lists
patches/common/              applied to both bases, fail-hard
scripts/build.sh             fetch -> reference config -> baseline -> patch -> build -> preflight -> package
scripts/verify/              preflight.sh/.py, kmi_gate.py, QEMU test init
scripts/package.sh           AnyKernel3 zip
scripts/repack-boot.py       boot.img for RAM-only `fastboot boot`
anykernel/anykernel.sh       installer script template
tests/                       unit tests and self-tests of the gates
```

## 9. Open assumptions

Listed in `README.md` under "Not verified". The important ones: the `lts`
fragment list is inferred from the files in the tree, not confirmed against a
ROM's build; the peridot boot partition size is unknown to us; nothing has
run on a phone.
