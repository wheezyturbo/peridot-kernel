"""Tests for scripts/verify/preflight.py.

Every gate is exercised with a good input AND a deliberately broken one, so we
know the checker can fail. The QEMU tests need a real kernel:
    PF_TEST_IMAGE=dist/stock-clean/Image python3 -m unittest tests/test_preflight.py
Without it they are skipped (and say so).
"""
import gzip
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(REPO, "scripts", "verify"))
import preflight as pf  # noqa: E402

REF_CFG = """CONFIG_HZ=250
CONFIG_HZ_250=y
CONFIG_PREEMPT=y
CONFIG_PREEMPT_BUILD=y
CONFIG_SMP=y
CONFIG_MODULES=y
CONFIG_MODVERSIONS=y
CONFIG_MODULE_UNLOAD=y
CONFIG_CFI_CLANG=y
CONFIG_SHADOW_CALL_STACK=y
CONFIG_ARM64_4K_PAGES=y
CONFIG_IKCONFIG=y
"""
OUR_ADD = "CONFIG_KFENCE_DEFERRABLE=y\n"


def status(rep, cid):
    got = [c["status"] for c in rep.checks if c["id"] == cid]
    assert len(got) == 1, f"{cid}: {got}"
    return got[0]


class Dist:
    """A throw-away dist directory."""

    def __init__(self, cfg=REF_CFG + OUR_ADD, ref=REF_CFG, fragments=("tuning.fragment",), **info):
        self.dir = tempfile.mkdtemp()
        self.repo = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.repo, "configs"))
        for f in ("forbidden.list", "invariants.list", "allowed-side-effects.list"):
            shutil.copy(os.path.join(REPO, "configs", f), os.path.join(self.repo, "configs", f))
        with open(os.path.join(self.repo, "configs", "tuning.fragment"), "w") as fh:
            fh.write(OUR_ADD)
        self.write("config", cfg)
        self.write("config.reference", ref)
        self.info = {"base": "stock", "flavor": "clean", "lto": "none", "kernel_release": "6.1.138-test",
                     "base_mismatch": False, "base_sha_pinned": "a" * 40, "base_sha_built": "a" * 40,
                     "fragments": list(fragments), "device": "peridot", "gki_boot_img_size": "67108864",
                     "boot_partition_bytes": "", "kmi_baseline": "synthetic"}
        self.info.update(info)

    def write(self, name, data):
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(os.path.join(self.dir, name), mode) as fh:
            fh.write(data)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        shutil.rmtree(self.repo, ignore_errors=True)


class ConfigGate(unittest.TestCase):
    def run_cfg(self, **kw):
        d = Dist(**kw)
        self.addCleanup(d.cleanup)
        rep = pf.Report()
        pf.stage_config(rep, d.dir, d.repo, d.info)
        return rep

    def test_good_config_passes(self):
        rep = self.run_cfg()
        self.assertEqual({c["status"] for c in rep.checks}, {"PASS"})

    def test_forbidden_option_fails(self):
        for opt in ("CFS_BANDWIDTH", "CGROUP_PIDS", "CGROUP_DEVICE", "BRIDGE_NETFILTER", "NF_TABLES", "SYSVIPC"):
            rep = self.run_cfg(cfg=REF_CFG + OUR_ADD + f"CONFIG_{opt}=y\n")
            self.assertEqual(status(rep, "forbidden-options"), "FAIL", opt)

    def test_changed_hz_fails(self):
        rep = self.run_cfg(cfg=REF_CFG.replace("CONFIG_HZ=250", "CONFIG_HZ=300").replace("HZ_250", "HZ_300") + OUR_ADD)
        self.assertEqual(status(rep, "stock-invariants"), "FAIL")

    def test_dropped_hardening_fails(self):
        for opt in ("CFI_CLANG", "SHADOW_CALL_STACK", "MODVERSIONS", "PREEMPT", "ARM64_4K_PAGES"):
            rep = self.run_cfg(cfg=REF_CFG.replace(f"CONFIG_{opt}=y\n", "") + OUR_ADD)
            self.assertEqual(status(rep, "stock-invariants"), "FAIL", opt)

    def test_requested_option_missing_fails(self):
        rep = self.run_cfg(cfg=REF_CFG)
        self.assertEqual(status(rep, "requested-options"), "FAIL")

    def test_unexpected_drift_fails(self):
        rep = self.run_cfg(cfg=REF_CFG + OUR_ADD + "CONFIG_SOMETHING_SELECTED=y\n")
        self.assertEqual(status(rep, "no-unexpected-drift"), "FAIL")

    def test_unpinned_base_is_flagged(self):
        rep = self.run_cfg(base_mismatch=True, base_sha_built="b" * 40)
        self.assertEqual(status(rep, "pinned-base"), "WARN")
        s = pf.summarise(rep, ["config"], {"base_mismatch": True})
        self.assertIn("UNPINNED", s["verdict"])


# ----------------------------------------------------------------- synthetic .ko
def make_ko(path, imports, vermagic, exports=None, machine=183):
    """Write a tiny ELF64 relocatable with .modinfo, __versions and a symtab."""
    exports = exports or {}
    modinfo = b"license=GPL\0vermagic=" + vermagic.encode() + b"\0"
    versions = b"".join(struct.pack("<Q56s", crc, name.encode()) for name, crc in imports.items())
    strtab = b"\0"
    symtab = b"\0" * 24
    for name, crc in exports.items():
        for sym, shndx, val in ((f"__ksymtab_{name}", 1, 0), (f"__crc_{name}", 0xFFF1, crc)):
            symtab += struct.pack("<IBBHQQ", len(strtab), 0x10, 0, shndx, val, 0)
            strtab += sym.encode() + b"\0"
    names = [b"", b".modinfo", b"__versions", b".symtab", b".strtab", b".shstrtab"]
    shstr = b"\0".join(names) + b"\0"
    offs, o = [], 0
    for n in names:
        offs.append(o)
        o += len(n) + 1
    blobs = [b"", modinfo, versions, symtab, strtab, shstr]
    types = [0, 1, 1, 2, 3, 3]
    body, pos, sh = b"", 64, []
    for i, b in enumerate(blobs):
        link = 4 if types[i] == 2 else 0
        sh.append(struct.pack("<IIQQQQIIQQ", offs[i], types[i], 0, 0, pos, len(b), link, 0, 1, 24 if types[i] == 2 else 0))
        body += b
        pos += len(b)
    ehdr = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HHIQQQIHHHHHH", 1, machine, 1, 0, 0, pos, 0, 64, 0, 0, 64, len(blobs), 5)
    with open(path, "wb") as fh:
        fh.write(ehdr + body + b"".join(sh))


GOOD_VM = "6.1.138-android14-11-gdeadbeef SMP preempt mod_unload modversions aarch64"
SYMVERS = {"kmalloc": 0x1111, "printk": 0x2222, "wake_up_process": 0x3333}


class VendorModules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = pf.read_config(self._w("cfg", REF_CFG))

    def _w(self, name, text):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def check(self, mods):
        d = os.path.join(self.tmp, "mods")
        os.makedirs(d, exist_ok=True)
        for name, kw in mods.items():
            make_ko(os.path.join(d, name), **kw)
        rep = pf.Report()
        pf.check_vendor_modules(rep, d, SYMVERS, self.cfg)
        return rep

    def test_matching_modules_pass(self):
        rep = self.check({"a.ko": dict(imports={"kmalloc": 0x1111, "printk": 0x2222}, vermagic=GOOD_VM),
                          "b.ko": dict(imports={"helper": 0x77}, vermagic=GOOD_VM),
                          "c.ko": dict(imports={"printk": 0x2222}, vermagic=GOOD_VM, exports={"helper": 0x77})})
        self.assertEqual(status(rep, "vendor-module-crcs"), "PASS")
        self.assertEqual(status(rep, "vendor-module-vermagic"), "PASS")

    def test_crc_mismatch_fails(self):
        rep = self.check({"a.ko": dict(imports={"kmalloc": 0x1111, "wake_up_process": 0xBAD}, vermagic=GOOD_VM)})
        self.assertEqual(status(rep, "vendor-module-crcs"), "FAIL")
        self.assertIn("wake_up_process", [c for c in rep.checks if c["id"] == "vendor-module-crcs"][0]["detail"])

    def test_intermodule_crc_mismatch_fails(self):
        rep = self.check({"b.ko": dict(imports={"helper": 0x78}, vermagic=GOOD_VM),
                          "c.ko": dict(imports={"printk": 0x2222}, vermagic=GOOD_VM, exports={"helper": 0x77})})
        self.assertEqual(status(rep, "vendor-module-crcs"), "FAIL")

    def test_unresolved_symbol_is_a_warning_not_a_pass(self):
        rep = self.check({"a.ko": dict(imports={"kmalloc": 0x1111, "from_system_dlkm": 0x5}, vermagic=GOOD_VM)})
        self.assertEqual(status(rep, "vendor-module-crcs"), "WARN")

    def test_wrong_vermagic_fails(self):
        rep = self.check({"a.ko": dict(imports={"kmalloc": 0x1111},
                                       vermagic="6.1.138-x SMP mod_unload modversions aarch64")})
        self.assertEqual(status(rep, "vendor-module-vermagic"), "FAIL")

    def test_missing_input_is_skipped_never_pass(self):
        rep = pf.Report()
        pf.check_vendor_modules(rep, os.path.join(self.tmp, "nope"), SYMVERS, self.cfg)
        self.assertEqual(status(rep, "vendor-module-crcs"), "SKIPPED")
        self.assertEqual(status(rep, "vendor-module-vermagic"), "SKIPPED")
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        rep = pf.Report()
        pf.check_vendor_modules(rep, empty, SYMVERS, self.cfg)
        self.assertEqual(status(rep, "vendor-module-crcs"), "SKIPPED")


class KmiStage(unittest.TestCase):
    def run_kmi(self, baseline, cand, required=""):
        d = Dist()
        self.addCleanup(d.cleanup)
        fmt = lambda m: "".join(f"0x{c:08x}\t{s}\tvmlinux\tEXPORT_SYMBOL\t\n" for s, c in m.items())  # noqa: E731
        d.write("kmi-baseline.symvers", fmt(baseline))
        d.write("Module.symvers", fmt(cand))
        if required:
            d.write("kmi-required.txt", required)
        rep = pf.Report()
        pf.stage_kmi(rep, d.dir, d.repo, d.info, None)
        return rep

    def test_pass_and_modules_skipped(self):
        rep = self.run_kmi(SYMVERS, dict(SYMVERS, extra=1), "[abi_symbol_list]\n  kmalloc\n  only_in_a_module\n")
        self.assertEqual(status(rep, "crc-vs-baseline"), "PASS")
        self.assertEqual(status(rep, "required-symbols"), "PASS")
        self.assertEqual(status(rep, "vendor-module-crcs"), "SKIPPED")

    def test_changed_and_removed_fail(self):
        self.assertEqual(status(self.run_kmi(SYMVERS, dict(SYMVERS, printk=9)), "crc-vs-baseline"), "FAIL")
        self.assertEqual(status(self.run_kmi(SYMVERS, {"kmalloc": 0x1111}), "crc-vs-baseline"), "FAIL")

    def test_required_symbol_removed_fails(self):
        rep = self.run_kmi(SYMVERS, {"kmalloc": 0x1111, "printk": 0x2222}, "wake_up_process\n")
        self.assertEqual(status(rep, "required-symbols"), "FAIL")

    def test_no_required_list_is_skipped(self):
        self.assertEqual(status(self.run_kmi(SYMVERS, SYMVERS), "required-symbols"), "SKIPPED")


# ----------------------------------------------------------------- synthetic Image
def make_image(release="6.1.138-test", config=REF_CFG + OUR_ADD, magic=b"ARM\x64", flags=0b0010, extra=b""):
    body = (b"\0" * 64 + b"Linux version " + release.encode() + b" (build@host) (clang version 18.1.3, LLD 18.1.3) #1 SMP\n\0"
            + b"IKCFG_ST" + gzip.compress(config.encode()) + b"IKCFG_ED" + extra + b"\0" * 4096)
    hdr = struct.pack("<IIQQQQQQ4sI", 0, 0, 0, len(body) + 65536, flags, 0, 0, 0, magic, 0)
    return hdr + body[64:]


class ImageGate(unittest.TestCase):
    def run_img(self, image, **info):
        d = Dist(**info)
        self.addCleanup(d.cleanup)
        d.write("Image", image)
        rep = pf.Report()
        pf.stage_image(rep, d.dir, d.info)
        return rep

    def test_good_image(self):
        rep = self.run_img(make_image())
        for cid in ("arm64-header", "fits-gki-boot-image", "version-banner", "embedded-config", "flavor-content"):
            self.assertEqual(status(rep, cid), "PASS", cid)
        self.assertEqual(status(rep, "fits-boot-partition"), "SKIPPED")

    def test_bad_magic(self):
        self.assertEqual(status(self.run_img(make_image(magic=b"XXXX")), "arm64-header"), "FAIL")

    def test_wrong_page_size(self):
        self.assertEqual(status(self.run_img(make_image(flags=0b0100)), "arm64-header"), "FAIL")

    def test_too_big(self):
        rep = self.run_img(make_image(), gki_boot_img_size="8192", boot_partition_bytes="4096")
        self.assertEqual(status(rep, "fits-gki-boot-image"), "FAIL")
        self.assertEqual(status(rep, "fits-boot-partition"), "FAIL")

    def test_wrong_release(self):
        self.assertEqual(status(self.run_img(make_image(release="6.1.999-other")), "version-banner"), "FAIL")

    def test_config_differs(self):
        self.assertEqual(status(self.run_img(make_image(config="CONFIG_X=y\n")), "embedded-config"), "FAIL")

    def test_ksu_in_clean_and_missing_in_ksun(self):
        self.assertEqual(status(self.run_img(make_image(extra=b"KernelSU: hi")), "flavor-content"), "FAIL")
        self.assertEqual(status(self.run_img(make_image(), flavor="ksun"), "flavor-content"), "FAIL")
        self.assertEqual(status(self.run_img(make_image(extra=b"KernelSU: hi"), flavor="ksun"), "flavor-content"), "PASS")


# ----------------------------------------------------------------- package gate
with open(os.path.join(REPO, "anykernel", "anykernel.sh")) as _fh:
    GOOD_AK = _fh.read().replace("@KERNEL_STRING@", "test")


class PackageGate(unittest.TestCase):
    def run_pkg(self, ak=GOOD_AK, extra=None, image_in_zip=None, drop=()):
        d = Dist()
        self.addCleanup(d.cleanup)
        img = make_image()
        d.write("Image", img)
        files = {"Image": img if image_in_zip is None else image_in_zip, "anykernel.sh": ak.encode(),
                 "META-INF/com/google/android/update-binary": b"#!/sbin/sh\n",
                 "META-INF/com/google/android/updater-script": b"#\n",
                 "tools/ak3-core.sh": b"#\n", "tools/busybox": b"bb", "tools/magiskboot": b"mb"}
        files.update(extra or {})
        for n in drop:
            files.pop(n)
        with zipfile.ZipFile(os.path.join(d.dir, "k.zip"), "w") as z:
            for n, b in files.items():
                z.writestr(n, b)
        rep = pf.Report()
        pf.stage_package(rep, d.dir, d.repo, d.info)
        return rep

    def test_good_package(self):
        rep = self.run_pkg()
        self.assertNotIn("FAIL", {c["status"] for c in rep.checks}, rep.checks)
        for cid in ("zip-contents", "only-kernel-payload", "image-identical", "device-restriction", "writes-only-boot"):
            self.assertEqual(status(rep, cid), "PASS", cid)

    def test_other_device_fails(self):
        self.assertEqual(status(self.run_pkg(GOOD_AK.replace("device.name2=", "device.name2=garnet")), "device-restriction"), "FAIL")
        self.assertEqual(status(self.run_pkg(GOOD_AK.replace("do.devicecheck=1", "do.devicecheck=0")), "device-restriction"), "FAIL")

    def test_other_partition_fails(self):
        for bad in (GOOD_AK.replace("BLOCK=boot;", "BLOCK=vendor_boot;"),
                    GOOD_AK + "\nBLOCK=init_boot;\nreset_ak;\nsplit_boot;\nflash_boot;\n",
                    GOOD_AK + "\ndd if=x of=/dev/block/by-name/dtbo_a;\n",
                    GOOD_AK.replace("IS_SLOT_DEVICE=1;", "IS_SLOT_DEVICE=0;"),
                    GOOD_AK.replace("split_boot;", "dump_boot;").replace("flash_boot;", "write_boot;")):
            self.assertEqual(status(self.run_pkg(bad), "writes-only-boot"), "FAIL")

    def test_extra_payload_fails(self):
        self.assertEqual(status(self.run_pkg(extra={"dtbo.img": b"x"}), "only-kernel-payload"), "FAIL")
        self.assertEqual(status(self.run_pkg(extra={"modules/vendor/x.ko": b"x"}), "only-kernel-payload"), "FAIL")

    def test_different_image_fails(self):
        self.assertEqual(status(self.run_pkg(image_in_zip=b"not the image"), "image-identical"), "FAIL")

    def test_missing_installer_fails(self):
        self.assertEqual(status(self.run_pkg(drop=("tools/magiskboot",)), "zip-contents"), "FAIL")

    def test_no_zip_fails(self):
        d = Dist()
        self.addCleanup(d.cleanup)
        rep = pf.Report()
        pf.stage_package(rep, d.dir, d.repo, d.info)
        self.assertEqual(status(rep, "zip-present"), "FAIL")


class Reporting(unittest.TestCase):
    def test_verdict_wording(self):
        rep = pf.Report()
        rep.add("config", "x", "PASS", "ok")
        rep.add("kmi", "y", "SKIPPED", "no input")
        s = pf.summarise(rep, ["config", "kmi"], {})
        self.assertTrue(s["verdict"].startswith("passed all checks available without a phone"))
        self.assertIn("1 skipped", s["verdict"])
        self.assertIn("stages not run: image, qemu, package", s["verdict"])
        for word in ("safe to flash", "will boot"):
            self.assertNotIn(word, json.dumps(s).lower())
        rep.add("image", "z", "FAIL", "bad")
        self.assertTrue(pf.summarise(rep, ["config"], {})["verdict"].startswith("FAILED"))

    def test_crashing_stage_is_a_failure(self):
        d = Dist()
        self.addCleanup(d.cleanup)
        d.write("build-info.json", json.dumps(d.info))
        rc = pf.main(["--dist", d.dir, "--repo", d.repo, "--stages", "kmi"])  # no symvers files -> crash
        self.assertEqual(rc, 1)
        with open(os.path.join(d.dir, "preflight-report.json")) as fh:
            self.assertEqual(json.load(fh)["checks"][0]["id"], "checker-error")


IMAGE = os.environ.get("PF_TEST_IMAGE", "")
HAVE_QEMU = bool(shutil.which("qemu-system-aarch64")) and os.path.isfile(IMAGE)


@unittest.skipUnless(HAVE_QEMU, "set PF_TEST_IMAGE=<built Image> and install qemu-system-aarch64 to run the QEMU tests")
class QemuStage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def boot(self, image, init_src=None, timeout=300):
        initrd, why = pf.build_initramfs(REPO, self.tmp, init_src)
        self.assertTrue(initrd, why)
        return pf.run_qemu(image, initrd, "cafe0123", timeout, os.path.join(self.tmp, "log"))

    def test_real_image_boots(self):
        r = self.boot(IMAGE)
        self.assertEqual(r["verdict"], "PASS", r["reason"] + "\n" + r["log"][-2000:])

    def test_panicking_init_is_detected(self):
        r = self.boot(IMAGE, os.path.join(REPO, "scripts/verify/qemu/init-panic.c"))
        self.assertEqual(r["verdict"], "FAIL")
        self.assertIn("kernel panic", r["reason"])

    def test_corrupted_image_is_detected(self):
        with open(IMAGE, "rb") as fh:
            data = bytearray(fh.read())
        # keep the 64-byte header so QEMU loads it, destroy the first megabyte of code
        data[64:64 + (1 << 20)] = b"\0" * (1 << 20)
        bad = os.path.join(self.tmp, "Image.bad")
        with open(bad, "wb") as fh:
            fh.write(data)
        r = self.boot(bad, timeout=40)
        self.assertEqual(r["verdict"], "FAIL")

    def test_stale_marker_from_another_run_does_not_count(self):
        initrd, _ = pf.build_initramfs(REPO, self.tmp)
        r = pf.run_qemu(IMAGE, initrd, "cafe0123", 300, os.path.join(self.tmp, "log"))
        self.assertIn("PERIDOT-PREFLIGHT-INIT-OK cafe0123", r["log"])
        self.assertNotIn("PERIDOT-PREFLIGHT-INIT-OK deadbeef", r["log"])


if __name__ == "__main__":
    unittest.main()
