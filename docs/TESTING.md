# Testing guide (read all of it before touching the phone)

**Status of this kernel: compile-verified, not boot-tested.** Nobody has run
it on a POCO F6. The automatic checks (config, CRCs, Image, QEMU, package)
cannot show that it boots on the phone: QEMU has none of the F6's Qualcomm
hardware, bootloader, firmware or vendor modules. You are the first tester,
on your only phone. Go slowly; every step below has a way back.

Things only you can decide and that this guide cannot undo:

- **Unlocking the bootloader erases the phone** (apps, photos, internal
  storage) and may affect warranty and apps that check device integrity
  (banking, wallets). Back up first. Xiaomi's unlock process has its own
  waiting period and account rules; follow Xiaomi's official instructions.
- **Never relock the bootloader with a custom kernel installed.** Relock only
  on a completely stock, booting ROM.
- **Anti-rollback:** Xiaomi phones can refuse, or be bricked by, flashing
  firmware *older* than what is installed. This kernel does not touch that,
  but if you ever reflash a ROM to recover, use the same version you are on
  or a newer one, never an older one. `fastboot getvar anti` shows the
  phone's counter; compare it with the ROM package before flashing one.

## What you need

- A computer with `adb` and `fastboot` (Android platform-tools) and a good
  USB cable.
- The phone at 60 % battery or more.
- **The full ROM package for the exact ROM version installed on the phone**
  (the fastboot/"tgz" package from the ROM's official source). It contains
  the stock `boot.img` you need for testing and for recovery. Without the
  matching `boot.img` on your computer, do not start.

## Step 1 - write down what is on the phone

With the phone booted normally and USB debugging on:

```
adb shell getprop ro.product.device            # must print: peridot
adb shell getprop ro.build.fingerprint
adb shell getprop ro.build.version.incremental
adb shell uname -r
adb shell getprop ro.boot.slot_suffix          # _a or _b: the active slot
adb shell cat /proc/version
```

Save the output in a text file. If the device is not `peridot`, stop.

## Step 2 - choose the base

Look at `uname -r`:

| `uname -r` | ROM | Base |
|---|---|---|
| exactly `6.1.138-android14-11-g0c3d559bcd85-ab14529422` | HyperOS built from the pinned commit | `stock` |
| `6.1.<something else>-android14-11-g<other hash>-ab...` and the ROM is HyperOS | a HyperOS version built from a **different** kernel commit | **stop.** The pinned `stock` base is not your kernel. Report the string; the pin must be changed and re-verified. |
| `6.1.182...` (or similar) on LineageOS / an AOSP-based ROM | built from the LineageOS tree | `lts` (confirm with the ROM maintainer which kernel tree and commit they build) |

If you can read the running kernel's config, keep it. It removes guesswork
for the `lts` base (`REF_CONFIG=`):

```
adb shell zcat /proc/config.gz > device-config.txt     # may be refused without root; that is fine
```

## Step 3 - get the files from your ROM (computer only, no risk)

1. From the ROM package for your exact version, extract `boot.img`. Keep it
   as `stock-boot.img`. Record its checksum: `sha256sum stock-boot.img`.
2. Strongly recommended: give the checker your ROM's real vendor modules.
   Extract `vendor_dlkm.img` from the same package (if the package ships
   `super.img` or `payload.bin`, unpack it with the usual tools first; if it
   is an Android sparse image run `simg2img`). Then either pass the image or
   a folder of its `.ko` files:

   ```
   VENDOR_MODULES=/path/to/vendor_dlkm.img scripts/build.sh stock clean
   ```

   The report then says, per module, whether every symbol CRC it imports
   matches this kernel. **If that check FAILS, do not flash: the build would
   very likely bootloop.** If you skip this, the report says SKIPPED and you
   are relying on the indirect baseline check only.

## Step 4 - build (or download the CI artifact) and read the report

```
scripts/build.sh stock clean        # or: lts clean
```

Open `dist/<base>-clean/preflight-report.txt`.

- `VERDICT: FAILED` - stop, nothing was packaged.
- `VERDICT: passed all checks available without a phone` - read the SKIPPED
  lines so you know what was *not* checked, then continue.
- If the report says `UNPINNED BASE`, it is a development build. Do not
  flash it.

Verify downloads: `sha256sum -c SHA256SUMS`.

## Step 5 - unlock, then back up both slots

1. Back up your data. Unlock the bootloader following Xiaomi's process
   (this wipes the phone). Boot once, set the phone up minimally, enable USB
   debugging again.
2. Repeat step 1 and confirm `uname -r` is unchanged.
3. Back up the kernel partition of **both** slots. The reliable copy is the
   `boot.img` from the ROM package (step 3). If you have a custom recovery
   for peridot, also take images of what is really on the phone:

   ```
   adb shell dd if=/dev/block/by-name/boot_a of=/tmp/boot_a.img
   adb shell dd if=/dev/block/by-name/boot_b of=/tmp/boot_b.img
   adb pull /tmp/boot_a.img ; adb pull /tmp/boot_b.img
   sha256sum boot_a.img boot_b.img stock-boot.img
   ```

   The image of the active slot should have the same content as
   `stock-boot.img` (the partition is larger than the file; compare the first
   bytes: `cmp -n $(stat -c%s stock-boot.img) stock-boot.img boot_a.img`).
   If it does not match, your `stock-boot.img` is from a different ROM
   version: sort that out before going on.
4. Copy the backups to a second place (cloud, another disk).

Do **not** back up or flash `init_boot`, `vendor_boot`, `dtbo` or `vbmeta`
for this kernel. It does not touch them, and cross-flashing those from
another ROM is a common way to break a phone.

## Step 6 - first test without writing anything: `fastboot boot`

This loads the kernel into RAM for a single boot. Nothing is written; if it
fails, holding the power button until the phone restarts brings back the
installed kernel.

```
scripts/repack-boot.py stock-boot.img dist/stock-clean/Image test-boot.img
adb reboot bootloader
fastboot devices
fastboot boot test-boot.img
```

Caveats, stated plainly: other peridot kernel projects recommend this method,
but we have not run it. Some bootloaders refuse `fastboot boot`; if yours
answers with an error, nothing has happened to the phone - `fastboot reboot`
and go to step 7 knowing that you skipped the safest test. `test-boot.img`
is only for `fastboot boot`; never `fastboot flash` it.

Outcomes:

- Boots to the lock screen: run the checks in step 8 now. A reboot returns
  to the stock kernel.
- Stuck on the logo for more than 3 minutes, or restarts in a loop: hold
  power (about 10-15 s) until it restarts. It boots the installed stock
  kernel. Do not install the zip. Report what you saw.

## Step 7 - install (clean flavor first, always)

Only if step 6 worked, or you consciously skipped it.

Install `peridot-kernel-<base>-clean-*.zip` with a custom recovery for
peridot (ADB sideload) or a kernel flasher app that supports AnyKernel3
zips. The zip refuses any device that is not `peridot`, and writes only the
kernel of the currently active slot. The other slot keeps the stock kernel.

Test order:

1. `clean`. Use it for at least a few days (step 8 and 9).
2. Only then `ksun`, with the same procedure from step 6 on, using the
   `ksun` Image for `test-boot.img`. If `clean` works and `ksun` does not,
   the root driver is the cause, which is useful to know.
3. Only then experiments such as `LTO=thin`, one change at a time.

## Step 8 - checks after it boots

Run and save the output (no root needed unless noted):

```
adb shell uname -a                         # release must equal the report's kernel_release
adb shell cat /proc/version                # shows this build's host and clang
adb shell getprop sys.boot_completed       # 1
adb shell 'lsmod | wc -l'                  # compare with the number on the stock kernel (note it in step 1 next time)
adb shell 'cat /proc/modules | wc -l'
adb logcat -d -b kernel | grep -iE "disagrees about version|Unknown symbol|exports protected|EACCES|CFI failure|Oops|BUG:" | head
```

The `logcat -b kernel` line may print nothing without root; with root use
`adb shell su -c dmesg`. **Any "disagrees about version of symbol" or
"Unknown symbol" line means a vendor module was refused: go back to stock
and report it**, even if the phone seems fine.

Then by hand, and write down each result:

| Area | What to try |
|---|---|
| Display / touch | brightness, 120 Hz setting, auto-rotate, always-on display |
| Wi-Fi | connect, load a page, toggle off/on, hotspot |
| Mobile | data on both SIMs, **make and receive a call**, VoLTE/VoWiFi icon, SMS |
| Bluetooth | pair, play audio |
| Camera | every lens, photo and video, front camera, flash |
| Fingerprint / face | unlock ten times |
| Audio | speaker, earpiece, microphone in a recording, USB-C audio |
| Sensors / GPS | compass, proximity during a call, GPS fix outdoors |
| NFC, IR blaster, vibration | each once |
| Charging | wired fast charge reaches the usual speed and **stops at 100 %**; phone does not get hotter than on stock. If charging behaves differently in any way, return to stock |
| Storage | copy a 1 GB file to and from the phone |
| Sleep | leave it idle 8 h overnight, screen off, Wi-Fi on: drain should be close to stock (see step 9); it must wake for calls and alarms |
| Stability | two days of normal use without a spontaneous reboot; check `adb shell getprop sys.boot.reason` and `ro.boot.bootreason` after any reboot |

## Step 9 - is it actually better? (A/B method)

Feelings are not data. Change one thing, measure both ways, repeat.

Battery (idle):
1. Same conditions for both runs: charge to 100 %, unplug, flight mode off,
   Wi-Fi on, same apps installed, screen off, 8 hours overnight.
2. Before and after: `adb shell dumpsys battery | grep -E "level|charge counter"`.
   The charge counter (µAh) difference divided by hours is the idle drain.
3. Do two nights on the stock kernel and two on this one. If the difference
   is smaller than the difference between two nights on the same kernel, it
   is noise.

Battery (screen on): a fixed loop (same video, same brightness, 60 minutes),
same measurement.

Gaming:
1. Same game, same scene or built-in benchmark, same graphics settings, same
   room temperature, phone cooled to the same starting battery temperature
   (`adb shell dumpsys battery | grep temperature`), not charging.
2. 15 minutes, three runs per kernel. Record average FPS, the 1 % low, and
   the battery temperature at the end. The 1 % low and the temperature
   matter more than the average.
3. Compare stock vs this kernel first. Then, on this kernel, one knob at a
   time (needs root): ADIOS on/off, BBR on/off, DAMON reclaim on/off.

Expect small differences. This kernel does not overclock or change thermal
limits, and most of what decides gaming performance on this phone lives in
vendor modules it does not replace. If a knob does nothing measurable, leave
it off.

## Recovery from a bootloop (exact steps)

You need `stock-boot.img` (step 3) on the computer. That is why step 3 comes
first.

1. Hold **Power + Volume Down** until the FASTBOOT screen appears (10-20 s).
   If the phone keeps restarting, keep holding through a restart.
2. On the computer:

   ```
   fastboot devices                       # the phone must be listed
   fastboot getvar current-slot           # a or b
   fastboot flash boot stock-boot.img     # writes the kernel of the current slot
   fastboot reboot
   ```

3. If it still does not boot, the bootloader may have switched slots after
   failed attempts. Restore both, with the backup that belongs to each (the
   ROM package's `boot.img` is correct for the slot the ROM is installed
   in):

   ```
   fastboot flash boot_a stock-boot.img
   fastboot flash boot_b stock-boot.img
   fastboot reboot
   ```

   Only flash `boot_b` this way if both slots hold the same ROM version, or
   you have that slot's own backup from step 5; otherwise leave the inactive
   slot alone and select the slot you were on:
   `fastboot set_active a` (or `b`).
4. Still not booting: reflash the complete ROM package of **the same or a
   newer version** (anti-rollback!) with the ROM's official tool or script,
   choosing the option that keeps the bootloader unlocked. This may wipe
   data.

This kernel only ever writes `boot`. If `boot` is restored and the phone
still fails, something else changed; do not start flashing other partitions
from random sources.

## What to report

`preflight-report.txt`, the outputs of steps 1 and 8, the ROM name and
version, base and flavor, and for a failure: where it stopped (logo, boot
animation, lock screen), how long, and whether `fastboot boot` or the zip was
used. After recovering, `adb shell cat /sys/fs/pstore/*` (root) may hold the
crashed kernel's last log.
