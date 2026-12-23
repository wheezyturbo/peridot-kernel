"""Tests for scripts/repack-boot.py with a synthetic header-v4 boot image."""
import gzip
import importlib.util
import os
import struct
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("repack_boot", os.path.join(HERE, "..", "scripts", "repack-boot.py"))
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)

PAGE = 4096


def image(tag=b"A", size=10000):
    return b"\0" * 56 + b"ARM\x64" + b"\0" * 4 + tag * size


def boot_v4(kernel, ramdisk=b"RAMDISK" * 100, sig=b"S" * 4096, version=4):
    hdr = bytearray(PAGE)
    hdr[:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel), len(ramdisk), 0x1234, 1584 if version == 4 else 1580)
    struct.pack_into("<I", hdr, 40, version)
    hdr[44:44 + 9] = b"cmdline=1"
    if version == 4:
        struct.pack_into("<I", hdr, 1580, len(sig))
    return bytes(hdr) + rb.pad(kernel) + rb.pad(ramdisk) + (rb.pad(sig) if version == 4 else b"")


class Repack(unittest.TestCase):
    def parse(self, out):
        ks, rs = struct.unpack_from("<2I", out, 8)
        k = out[PAGE:PAGE + ks]
        roff = PAGE + len(rb.pad(k))
        return k, out[roff:roff + rs]

    def test_raw_kernel_replaced_ramdisk_kept(self):
        out = rb.repack(boot_v4(image(b"A")), image(b"B", 20000))
        k, r = self.parse(out)
        self.assertEqual(k, image(b"B", 20000))
        self.assertEqual(r, b"RAMDISK" * 100)
        self.assertEqual(struct.unpack_from("<I", out, 1580)[0], 0)      # signature dropped
        self.assertEqual(out[44:53], b"cmdline=1")                       # header otherwise untouched
        self.assertEqual(len(out) % PAGE, 0)

    def test_gzip_kernel_stays_gzip(self):
        out = rb.repack(boot_v4(gzip.compress(image(b"A"))), image(b"B"))
        k, _ = self.parse(out)
        self.assertEqual(k[:2], b"\x1f\x8b")
        self.assertEqual(gzip.decompress(k), image(b"B"))

    def test_v3(self):
        out = rb.repack(boot_v4(image(b"A"), version=3), image(b"B"))
        self.assertEqual(self.parse(out)[0], image(b"B"))

    def test_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            rb.repack(b"NOTANDROID" + b"\0" * 5000, image())
        with self.assertRaises(ValueError):
            rb.repack(boot_v4(image()), b"not a kernel" * 100)
        with self.assertRaises(ValueError):
            rb.repack(boot_v4(image(), version=2), image())
        with self.assertRaises(ValueError):
            rb.repack(boot_v4(image())[:PAGE + 100], image())


if __name__ == "__main__":
    unittest.main()
