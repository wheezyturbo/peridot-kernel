#!/usr/bin/env python3
"""Put a built Image into a copy of YOUR ROM's boot.img, for `fastboot boot`.

    scripts/repack-boot.py <stock boot.img from your ROM> <Image> <out.img>

`fastboot boot out.img` loads the kernel into RAM for one boot and writes
nothing to the phone, so a kernel that does not start is gone after a reboot.
The result is NOT for `fastboot flash`: it carries no AVB footer and is not
padded to the partition size. Use the AnyKernel3 zip to install.

Only boot image header v3/v4 (GKI) is handled. The ramdisk and the header
fields are copied from your image untouched; only the kernel is replaced, in
the same compression the original used (raw, gzip, or lz4-legacy via the
`lz4` command). The v4 boot signature is dropped because it would no longer
match.
"""
from __future__ import annotations

import gzip
import shutil
import struct
import subprocess
import sys

PAGE = 4096


def pad(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % PAGE)


def repack(stock: bytes, image: bytes) -> bytes:
    if stock[:8] != b"ANDROID!":
        raise ValueError("not an Android boot image (magic missing)")
    kernel_size, ramdisk_size, _os_version, header_size = struct.unpack_from("<4I", stock, 8)
    version, = struct.unpack_from("<I", stock, 40)
    if version not in (3, 4):
        raise ValueError(f"boot header v{version} is not supported (peridot uses v4)")
    if image[56:60] != b"ARM\x64":
        raise ValueError("the new kernel is not an uncompressed arm64 Image")
    k_off = PAGE
    r_off = k_off + len(pad(b"x" * kernel_size)) if kernel_size else k_off
    old_kernel = stock[k_off:k_off + kernel_size]
    ramdisk = stock[r_off:r_off + ramdisk_size]
    if len(ramdisk) != ramdisk_size:
        raise ValueError("boot image is truncated")

    if old_kernel[:2] == b"\x1f\x8b":
        new_kernel, how = gzip.compress(image, 9, mtime=0), "gzip"
    elif old_kernel[:4] == b"\x02\x21\x4c\x18":
        if not shutil.which("lz4"):
            raise ValueError("stock kernel is lz4-compressed; install the `lz4` command")
        new_kernel = subprocess.run(["lz4", "-l", "-12", "--favor-decSpeed", "-c"], input=image,
                                    capture_output=True, check=True).stdout
        how = "lz4-legacy"
    elif old_kernel[56:60] == b"ARM\x64":
        new_kernel, how = image, "raw"
    else:
        raise ValueError("unrecognised kernel format in the stock boot image")

    header = bytearray(stock[:PAGE])
    struct.pack_into("<I", header, 8, len(new_kernel))
    if version == 4:
        struct.pack_into("<I", header, header_size - 4, 0)  # signature_size
    print(f"header v{version}, kernel {how}: {kernel_size} -> {len(new_kernel)} bytes, ramdisk {ramdisk_size} bytes kept",
          file=sys.stderr)
    return bytes(header) + pad(new_kernel) + pad(ramdisk)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[0], "rb") as fh:
        stock = fh.read()
    with open(argv[1], "rb") as fh:
        image = fh.read()
    try:
        out = repack(stock, image)
    except (ValueError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    with open(argv[2], "wb") as fh:
        fh.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
