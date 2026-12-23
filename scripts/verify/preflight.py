#!/usr/bin/env python3
"""Pre-flash checker for a finished build (run by scripts/build.sh; usable alone).

Stages:  config  kmi  image  qemu  package
Each check ends as PASS, FAIL, WARN or SKIPPED. A check that could not run
because an input is missing is SKIPPED with the reason - never PASS. A stage
that was not requested is listed as NOT RUN.

Exit status: 0 when no check FAILED, 1 otherwise.

WHAT THIS CANNOT TELL YOU: whether the kernel boots on a POCO F6. QEMU's
"virt" machine has none of the phone's Qualcomm hardware, bootloader,
firmware or vendor modules. The strongest statement this tool makes is
"passed all checks available without a phone".
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kmi_gate  # noqa: E402

STAGES = ["config", "kmi", "image", "qemu", "package"]
LIMIT = ("QEMU 'virt' has none of the POCO F6's Qualcomm hardware, bootloader, firmware or "
         "vendor modules. These checks cannot show that the kernel boots on the phone; "
         "only a boot test on the device can (docs/TESTING.md).")
FORBIDDEN_PARTITIONS = ["vendor_boot", "vendor_kernel_boot", "init_boot", "dtbo", "vendor_dlkm",
                        "system_dlkm", "vbmeta", "recovery", "super", "modem", "abl", "xbl"]


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def add(self, stage: str, cid: str, status: str, detail: str, **extra) -> None:
        assert status in ("PASS", "FAIL", "WARN", "SKIPPED")
        self.checks.append({"stage": stage, "id": cid, "status": status, "detail": detail, **extra})

    def drop_stage(self, stage: str) -> None:
        self.checks = [c for c in self.checks if c["stage"] != stage]


# --------------------------------------------------------------------------- helpers
def read_config(path: str) -> dict[str, str]:
    cfg: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.match(r"^CONFIG_([A-Za-z0-9_]+)=(.*)$", line.rstrip("\n"))
            if m:
                cfg[m.group(1)] = m.group(2)
    return cfg


def read_list(path: str) -> list[tuple[str, str]]:
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if line:
                parts = line.split(None, 1)
                out.append((parts[0], parts[1] if len(parts) > 1 else ""))
    return out


def read_fragment(path: str) -> dict[str, str]:
    """symbol -> wanted value ('n' for '# CONFIG_X is not set')."""
    want: dict[str, str] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            m = re.match(r"^CONFIG_([A-Za-z0-9_]+)=(.*)$", line)
            if m:
                want[m.group(1)] = m.group(2)
                continue
            m = re.match(r"^# CONFIG_([A-Za-z0-9_]+) is not set$", line)
            if m:
                want[m.group(1)] = "n"
    return want


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- stage: config
def stage_config(rep: Report, dist: str, repo: str, info: dict) -> None:
    st = "config"
    cfg = read_config(os.path.join(dist, "config"))
    ref = read_config(os.path.join(dist, "config.reference"))

    if info.get("base_mismatch"):
        rep.add(st, "pinned-base", "WARN",
                f"built from {info['base_sha_built']}, NOT the pinned {info['base_sha_pinned']} "
                "(development override). Not a build to flash.")
    else:
        rep.add(st, "pinned-base", "PASS", f"base is the pinned commit {info['base_sha_pinned']}")

    bad = [f"{s}={cfg[s]} ({why})" for s, why in read_list(os.path.join(repo, "configs/forbidden.list"))
           if cfg.get(s, "n") != "n"]
    n = len(read_list(os.path.join(repo, "configs/forbidden.list")))
    rep.add(st, "forbidden-options", "FAIL" if bad else "PASS",
            "; ".join(bad) if bad else f"all {n} known-bootloop / rejected options are off")

    inv = [s for s, _ in read_list(os.path.join(repo, "configs/invariants.list"))]
    diff = [f"{s}: stock={ref.get(s, 'n')} ours={cfg.get(s, 'n')}" for s in inv if ref.get(s, "n") != cfg.get(s, "n")]
    rep.add(st, "stock-invariants", "FAIL" if diff else "PASS",
            "; ".join(diff) if diff else
            f"{len(inv)} options identical to the base's stock config "
            f"(HZ={cfg.get('HZ')}, PREEMPT={cfg.get('PREEMPT', 'n')}, CFI_CLANG={cfg.get('CFI_CLANG', 'n')}, "
            f"SHADOW_CALL_STACK={cfg.get('SHADOW_CALL_STACK', 'n')}, 4K pages={cfg.get('ARM64_4K_PAGES', 'n')}, "
            f"MODVERSIONS={cfg.get('MODVERSIONS', 'n')})")

    requested: dict[str, str] = {}
    missing_frag = []
    for name in info.get("fragments", []):
        p = os.path.join(repo, "configs", name)
        if os.path.exists(p):
            requested.update(read_fragment(p))
        else:
            missing_frag.append(name)
    absent = [f"{s} wanted {v} got {cfg.get(s, 'n')}" for s, v in requested.items() if cfg.get(s, "n") != v]
    rep.add(st, "requested-options", "FAIL" if absent else "PASS",
            "; ".join(absent) if absent else f"all {len(requested)} requested options have the requested value")
    if missing_frag:
        rep.add(st, "extra-fragments", "WARN", "fragments outside configs/ not re-checked: " + ", ".join(missing_frag))

    allowed = {s for s, _ in read_list(os.path.join(repo, "configs/allowed-side-effects.list"))}
    drift = sorted(s for s in set(cfg) | set(ref)
                   if cfg.get(s, "n") != ref.get(s, "n") and s not in requested and s not in allowed)
    rep.add(st, "no-unexpected-drift", "FAIL" if drift else "PASS",
            "differs from stock without being requested or allow-listed: " +
            ", ".join(f"{s}({ref.get(s, 'n')}->{cfg.get(s, 'n')})" for s in drift) if drift else
            "the only differences from the stock config are the requested options",
            changed=sorted(s for s in set(cfg) | set(ref) if cfg.get(s, "n") != ref.get(s, "n")))


# --------------------------------------------------------------------------- ELF (.ko) parsing
class Ko:
    """Just enough ELF64-LE parsing for a kernel module."""

    def __init__(self, path: str) -> None:
        self.path = path
        with open(path, "rb") as fh:
            self.d = fh.read()
        d = self.d
        if d[:4] != b"\x7fELF" or d[4] != 2 or d[5] != 1:
            raise ValueError("not an ELF64 little-endian file")
        self.machine = struct.unpack_from("<H", d, 18)[0]
        shoff, = struct.unpack_from("<Q", d, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from("<HHH", d, 0x3A)
        self.sections = []
        for i in range(shnum):
            name, typ, _flags, _addr, off, size, link, _info, _align, entsize = struct.unpack_from(
                "<IIQQQQIIQQ", d, shoff + i * shentsize)
            self.sections.append({"name_off": name, "type": typ, "off": off, "size": size, "link": link,
                                  "entsize": entsize})
        strs = self.sections[shstrndx]
        for s in self.sections:
            s["name"] = self._cstr(strs["off"] + s["name_off"])

    def _cstr(self, off: int) -> str:
        end = self.d.index(b"\0", off)
        return self.d[off:end].decode("latin-1")

    def section(self, name: str):
        for s in self.sections:
            if s["name"] == name:
                return s
        return None

    def data(self, s) -> bytes:
        return b"" if s["type"] == 8 else self.d[s["off"]:s["off"] + s["size"]]

    def modinfo(self) -> dict[str, str]:
        s = self.section(".modinfo")
        out: dict[str, str] = {}
        if s:
            for item in self.data(s).split(b"\0"):
                if b"=" in item:
                    k, v = item.split(b"=", 1)
                    out.setdefault(k.decode("latin-1"), v.decode("latin-1"))
        return out

    def imports(self) -> dict[str, int]:
        """symbol -> crc recorded in __versions (struct modversion_info, 64 bytes)."""
        s = self.section("__versions")
        out: dict[str, int] = {}
        if s:
            raw = self.data(s)
            for i in range(0, len(raw) - 63, 64):
                crc, = struct.unpack_from("<Q", raw, i)
                name = raw[i + 8:i + 64].split(b"\0", 1)[0].decode("latin-1")
                if name:
                    out[name] = crc & 0xFFFFFFFF
        return out

    def exports(self) -> dict[str, int | None]:
        """symbol -> crc (None when no __crc_ symbol is present)."""
        out: dict[str, int | None] = {}
        for sec in self.sections:
            if sec["type"] != 2:  # SHT_SYMTAB
                continue
            strtab = self.sections[sec["link"]]
            crcs: dict[str, int] = {}
            names = []
            for i in range(0, sec["size"], 24):
                st_name, _info, _other, shndx, value, _size = struct.unpack_from("<IBBHQQ", self.d, sec["off"] + i)
                n = self._cstr(strtab["off"] + st_name) if st_name else ""
                if n.startswith("__ksymtab_"):
                    names.append(n[len("__ksymtab_"):])
                elif n.startswith("__crc_"):
                    if shndx == 0xFFF1:  # SHN_ABS
                        crcs[n[6:]] = value & 0xFFFFFFFF
                    elif 0 < shndx < len(self.sections):
                        so = self.sections[shndx]
                        crcs[n[6:]] = struct.unpack_from("<I", self.d, so["off"] + value)[0]
            for n in names:
                out[n] = crcs.get(n)
        return out


def expected_vermagic_tail(cfg: dict[str, str]) -> str:
    """Everything after the version token in VERMAGIC_STRING for this config (arm64)."""
    parts = []
    if cfg.get("SMP") == "y":
        parts.append("SMP")
    if cfg.get("PREEMPT_RT") == "y":
        parts.append("preempt_rt")
    elif cfg.get("PREEMPT_BUILD") == "y":
        parts.append("preempt")
    if cfg.get("MODULE_UNLOAD") == "y":
        parts.append("mod_unload")
    if cfg.get("MODVERSIONS") == "y":
        parts.append("modversions")
    if cfg.get("RANDSTRUCT") == "y":
        parts.append("RANDSTRUCT")
    parts.append("aarch64")
    return " ".join(parts)


def collect_modules(path: str, tmp: str) -> tuple[list[str], str | None]:
    """Return (.ko paths, skip-reason). Accepts a directory or a filesystem image."""
    if os.path.isdir(path):
        kos = [os.path.join(r, f) for r, _, fs in os.walk(path) for f in fs if f.endswith(".ko")]
        return (sorted(kos), None) if kos else ([], f"no .ko files under {path}")
    if not os.path.isfile(path):
        return [], f"{path} does not exist"
    with open(path, "rb") as fh:
        head = fh.read(2048)
    dest = os.path.join(tmp, "vendor-modules")
    os.makedirs(dest, exist_ok=True)
    if head[:4] == b"\x3a\xff\x26\xed":
        return [], "image is Android sparse; convert it first: simg2img vendor_dlkm.img raw.img"
    if head[1024:1028] == b"\xe2\xe1\xf5\xe0":
        if not shutil.which("fsck.erofs"):
            return [], "EROFS image but fsck.erofs (erofs-utils) is not installed"
        r = subprocess.run(["fsck.erofs", f"--extract={dest}", "--overwrite", path], capture_output=True, text=True)
        if r.returncode != 0:
            return [], "fsck.erofs could not extract the image: " + r.stderr.strip()[-200:]
    elif head[1080:1082] == b"\x53\xef":
        if not shutil.which("debugfs"):
            return [], "ext4 image but debugfs (e2fsprogs) is not installed"
        r = subprocess.run(["debugfs", "-R", f"rdump / {dest}", path], capture_output=True, text=True)
        if r.returncode != 0:
            return [], "debugfs could not extract the image: " + r.stderr.strip()[-200:]
    else:
        return [], "unrecognised image format (expected a directory of .ko, or a raw EROFS/ext4 image)"
    return collect_modules(dest, tmp)


def check_vendor_modules(rep: Report, path: str, symvers: dict[str, int], cfg: dict[str, str]) -> None:
    st = "kmi"
    with tempfile.TemporaryDirectory() as tmp:
        kos, why = collect_modules(path, tmp)
        if why:
            rep.add(st, "vendor-module-crcs", "SKIPPED", why)
            rep.add(st, "vendor-module-vermagic", "SKIPPED", why)
            return
        mods = []
        unreadable = []
        for k in kos:
            try:
                mods.append(Ko(k))
            except (ValueError, struct.error, IndexError) as e:
                unreadable.append(f"{os.path.basename(k)}: {e}")
        mod_exports: dict[str, int | None] = {}
        for m in mods:
            mod_exports.update(m.exports())
        mismatch, unresolved, checked, via_module, no_versions = [], set(), 0, 0, []
        for m in mods:
            imp = m.imports()
            if not imp:
                no_versions.append(os.path.basename(m.path))
            for sym, crc in imp.items():
                checked += 1
                if sym in symvers:
                    if symvers[sym] != crc:
                        mismatch.append(f"{os.path.basename(m.path)}: {sym} wants 0x{crc:08x}, kernel has 0x{symvers[sym]:08x}")
                elif sym in mod_exports:
                    via_module += 1
                    if mod_exports[sym] is not None and mod_exports[sym] != crc:
                        mismatch.append(f"{os.path.basename(m.path)}: {sym} wants 0x{crc:08x}, "
                                        f"supplying module has 0x{mod_exports[sym]:08x}")
                else:
                    unresolved.add(sym)
        detail = (f"{len(mods)} modules, {checked} imported symbols: {checked - via_module - len(mismatch)} match the "
                  f"kernel, {via_module} supplied by other modules in the set")
        status = "PASS"
        if unreadable or no_versions:
            status = "WARN"
            detail += f"; {len(unreadable)} unreadable, {len(no_versions)} without __versions"
        if unresolved:
            status = "WARN"
            detail += (f"; {len(unresolved)} symbols exported by neither the kernel nor the supplied modules "
                       f"(GKI modules from system_dlkm? supply them too): " + ", ".join(sorted(unresolved)[:8]))
        if mismatch:
            status = "FAIL"
            detail = f"{len(mismatch)} CRC mismatches, e.g. " + " | ".join(mismatch[:6]) + " ;; " + detail
        if checked == 0:
            status, detail = "SKIPPED", "the supplied modules carry no __versions data; nothing could be compared"
        rep.add(st, "vendor-module-crcs", status, detail, mismatches=mismatch[:200], unresolved=sorted(unresolved))

        want = expected_vermagic_tail(cfg)
        bad = []
        for m in mods:
            vm = m.modinfo().get("vermagic", "")
            tail = vm.split(" ", 1)[1].strip() if " " in vm else ""
            if m.machine != 183:
                bad.append(f"{os.path.basename(m.path)}: not an arm64 module")
            elif tail != want:
                bad.append(f"{os.path.basename(m.path)}: '{vm}'")
        rep.add(st, "vendor-module-vermagic", "FAIL" if bad else "PASS",
                f"expected '<version> {want}'; mismatching: " + " | ".join(bad[:6]) if bad else
                f"all {len(mods)} modules carry '<version> {want}' (the version token is ignored by the kernel "
                "when CRCs are present)")


# --------------------------------------------------------------------------- stage: kmi
def stage_kmi(rep: Report, dist: str, repo: str, info: dict, vendor_modules: str | None) -> None:
    st = "kmi"
    base = info["base"]
    baseline = kmi_gate.load_symvers(os.path.join(dist, "kmi-baseline.symvers"))
    cand = kmi_gate.load_symvers(os.path.join(dist, "Module.symvers"))
    acc_path = os.path.join(repo, "kmi", f"accepted-drift-{base}.txt")
    accepted = kmi_gate.load_symvers(acc_path) if os.path.exists(acc_path) else None
    res = kmi_gate.compare(baseline, cand, accepted=accepted)
    c = res["counts"]
    detail = (f"baseline: {info.get('kmi_baseline')}. changed={c['changed']} removed={c['removed']} "
              f"added={c['added']} accepted={c['accepted']}")
    if not res["ok"]:
        ex = [f"{e['symbol']} {e['baseline']}->{e['candidate']}" for e in res["changed"][:8]] + \
             [f"{s} REMOVED" for s in res["removed"][:8]]
        detail += " ;; " + ", ".join(ex)
    rep.add(st, "crc-vs-baseline", "PASS" if res["ok"] else "FAIL", detail,
            changed=res["changed"][:500], removed=res["removed"][:500], added_count=c["added"])

    # required vendor-module symbols
    req_names: dict[str, int | None] = {}
    sources = []
    lists = os.path.join(dist, "kmi-required.txt")
    if os.path.exists(lists):
        req_names.update(kmi_gate.load_required(lists))
        sources.append("the base's qcom+xiaomi KMI symbol lists")
    user = os.path.join(repo, "kmi", f"required-{base}.txt")
    if os.path.exists(user):
        req_names.update(kmi_gate.load_required(user))
        sources.append(os.path.relpath(user, repo))
    if not req_names:
        rep.add(st, "required-symbols", "SKIPPED", "no required-symbol list available for this base")
    else:
        # A listed symbol that the stock kernel image does not export either is
        # supplied by a module, not by us; it cannot be judged here.
        in_scope = {s: v for s, v in req_names.items() if s in baseline or s in cand or v is not None}
        r2 = kmi_gate.compare({}, cand, required=in_scope)
        bad = r2["required_missing"] + [e["symbol"] for e in r2["required_mismatch"]]
        rep.add(st, "required-symbols", "FAIL" if bad else "PASS",
                (f"{len(bad)} required symbols missing or with a different CRC: " + ", ".join(bad[:10])) if bad else
                f"{len(in_scope)} required symbols present ({' + '.join(sources)}); "
                f"{len(req_names) - len(in_scope)} more are module-provided and out of scope",
                missing=bad[:500])

    if vendor_modules:
        # Only what OUR Image exports counts here. Module.symvers also lists
        # exports of modules we build but never ship; the phone uses its own.
        image_exports = {}
        with open(os.path.join(dist, "Module.symvers"), encoding="utf-8") as fh:
            for line in fh:
                f = line.rstrip("\n").split("\t")
                if len(f) >= 3 and f[2] == "vmlinux":
                    image_exports[f[1]] = int(f[0], 16)
        check_vendor_modules(rep, vendor_modules, image_exports or cand, read_config(os.path.join(dist, "config")))
    else:
        why = ("no vendor modules supplied (pass VENDOR_MODULES=<dir of .ko | vendor_dlkm image> from YOUR ROM "
               "to check every imported CRC directly)")
        rep.add(st, "vendor-module-crcs", "SKIPPED", why)
        rep.add(st, "vendor-module-vermagic", "SKIPPED", why)


# --------------------------------------------------------------------------- stage: image
def extract_ikconfig(img: bytes) -> bytes | None:
    a = img.find(b"IKCFG_ST")
    b = img.find(b"IKCFG_ED", a + 8) if a >= 0 else -1
    if a < 0 or b < 0:
        return None
    try:
        return gzip.decompress(img[a + 8:b])
    except (OSError, EOFError, zlib.error):
        return None


def stage_image(rep: Report, dist: str, info: dict) -> None:
    st = "image"
    path = os.path.join(dist, "Image")
    with open(path, "rb") as fh:
        img = fh.read()
    size = len(img)

    ok = size >= 64 and img[56:60] == b"ARM\x64"
    if ok:
        text_offset, image_size, flags = struct.unpack_from("<QQQ", img, 8)
        page = {1: "4K", 2: "16K", 3: "64K"}.get((flags >> 1) & 3, "unknown")
        problems = []
        if flags & 1:
            problems.append("big-endian kernel")
        if page != "4K":
            problems.append(f"page size {page}")
        if image_size < size:
            problems.append(f"header image_size {image_size} < file size {size}")
        rep.add(st, "arm64-header", "FAIL" if problems else "PASS",
                "; ".join(problems) if problems else
                f"magic ARM\\x64 ok, little-endian, 4K pages, text_offset={text_offset:#x}, "
                f"image_size={image_size} (file {size} bytes)")
    else:
        rep.add(st, "arm64-header", "FAIL", "no arm64 Image magic at offset 56")

    gki = int(info.get("gki_boot_img_size") or 0)
    if gki:
        room = gki - 2 * 4096
        rep.add(st, "fits-gki-boot-image", "PASS" if size <= room else "FAIL",
                f"uncompressed Image is {size} bytes; the certified GKI boot.img for this branch is {gki} bytes "
                f"(header+padding leaves {room})")
    else:
        rep.add(st, "fits-gki-boot-image", "SKIPPED", "base tree does not state BUILD_GKI_BOOT_IMG_SIZE")
    part = int(info.get("boot_partition_bytes") or 0)
    if part:
        rep.add(st, "fits-boot-partition", "PASS" if size + 2 * 4096 <= part else "FAIL",
                f"Image {size} bytes vs boot partition {part} bytes")
    else:
        rep.add(st, "fits-boot-partition", "SKIPPED",
                "the peridot boot partition size is not known to this repo (BOOT_PARTITION_BYTES in pins.env is empty)")

    m = re.search(rb"Linux version (\S+) \(([^)]*)\) \(([^\n]*?)\) #", img)
    want = info.get("kernel_release", "")
    if not m:
        rep.add(st, "version-banner", "FAIL", "no 'Linux version' banner found in the Image")
    else:
        rel = m.group(1).decode("latin-1")
        rep.add(st, "version-banner", "PASS" if rel == want else "FAIL",
                f"banner release '{rel}'" + ("" if rel == want else f" != expected '{want}'") +
                f", built by {m.group(2).decode('latin-1')} with {m.group(3).decode('latin-1')[:60]}")

    emb = extract_ikconfig(img)
    if emb is None:
        rep.add(st, "embedded-config", "FAIL", "no readable IKCONFIG block in the Image")
    else:
        with open(os.path.join(dist, "config"), "rb") as fh:
            same = fh.read() == emb
        rep.add(st, "embedded-config", "PASS" if same else "FAIL",
                "config embedded in the Image is byte-identical to dist/config" if same else
                "config embedded in the Image differs from dist/config")

    has_ksu = b"KernelSU" in img
    if info.get("flavor") == "clean":
        rep.add(st, "flavor-content", "FAIL" if has_ksu else "PASS",
                "clean flavor but the Image contains KernelSU strings" if has_ksu else
                "clean flavor: no KernelSU strings in the Image")
    else:
        rep.add(st, "flavor-content", "PASS" if has_ksu else "FAIL",
                "ksun flavor: KernelSU driver strings present" if has_ksu else
                "ksun flavor but no KernelSU strings in the Image")


# --------------------------------------------------------------------------- stage: qemu
FAIL_PATTERNS = [
    (r"Kernel panic", "kernel panic"),
    (r"Internal error: Oops", "Oops"),
    (r"Unable to handle kernel", "kernel fault"),
    (r"\bBUG: ", "BUG"),
    (r"kernel BUG at", "BUG"),
    (r"CFI failure", "CFI failure"),
    (r"Unhandled fault", "unhandled fault"),
    (r"stack-protector: Kernel stack is corrupted", "stack protector"),
    (r"rcu: INFO: rcu_\w+ detected stalls", "RCU stall"),
    (r"watchdog: BUG: soft lockup", "soft lockup"),
]


def cpio_newc(entries: list[tuple[str, int, bytes, tuple[int, int]]]) -> bytes:
    """Minimal newc cpio writer: (name, mode, data, (rmajor, rminor))."""
    out = bytearray()
    ino = 1
    for name, mode, data, rdev in entries + [("TRAILER!!!", 0, b"", (0, 0))]:
        nb = name.encode() + b"\0"
        hdr = "070701" + "".join(f"{v:08X}" for v in (
            ino, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(nb), 0))
        out += hdr.encode() + nb
        out += b"\0" * (-len(out) % 4)
        out += data
        out += b"\0" * (-len(out) % 4)
        ino += 1
    return bytes(out)


def build_initramfs(repo: str, tmp: str, init_src: str | None = None) -> tuple[str | None, str]:
    cc = next((c for c in ("clang-18", "clang") if shutil.which(c)), None)
    if not cc:
        return None, "clang not found to build the test init"
    src = init_src or os.path.join(repo, "scripts/verify/qemu/init.c")
    exe = os.path.join(tmp, "init")
    r = subprocess.run([cc, "--target=aarch64-linux-gnu", "-Os", "-static", "-nostdlib", "-ffreestanding",
                        "-fno-stack-protector", "-fuse-ld=lld", "-Wl,-e,_start", "-o", exe, src],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None, "could not compile the test init: " + r.stderr.strip()[-300:]
    with open(exe, "rb") as fh:
        init = fh.read()
    arc = cpio_newc([
        ("dev", 0o040755, b"", (0, 0)),
        ("proc", 0o040755, b"", (0, 0)),
        ("sys", 0o040755, b"", (0, 0)),
        ("dev/console", 0o020600, b"", (5, 1)),
        ("init", 0o100755, init, (0, 0)),
    ])
    path = os.path.join(tmp, "initramfs.cpio.gz")
    with gzip.open(path, "wb") as fh:
        fh.write(arc)
    return path, ""


def run_qemu(image: str, initrd: str, nonce: str, timeout: int, log_path: str) -> dict:
    """Boot and classify. Returns {'verdict': PASS|FAIL, 'reason', 'log', 'features', 'seconds'}."""
    cmd = ["qemu-system-aarch64", "-M", "virt,gic-version=3", "-cpu", "max,pauth-impdef=on", "-smp", "2",
           "-m", "2048", "-nographic", "-no-reboot", "-nic", "none", "-monitor", "none", "-serial", "stdio",
           "-kernel", image, "-initrd", initrd,
           "-append", f"console=ttyAMA0 earlycon ignore_loglevel panic=-1 pfnonce={nonce}"]
    t0 = time.time()
    timed_out = False
    qemu_rc = None
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        out = p.stdout + p.stderr
        qemu_rc = p.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        out = (e.stdout or b"") + (e.stderr or b"")
    log = out.decode("utf-8", "replace").replace("\r", "")
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write(log)
    secs = round(time.time() - t0, 1)
    features = dict(re.findall(r"^PF-FEATURE (\S+)=(.*)$", log, flags=re.M))
    hits = [name for pat, name in FAIL_PATTERNS if re.search(pat, log)]
    marker = f"PERIDOT-PREFLIGHT-INIT-OK {nonce}" in log
    done = f"PERIDOT-PREFLIGHT-DONE {nonce}" in log
    warnings = len(re.findall(r"^\[[ \d.]+\] WARNING: ", log, flags=re.M))
    if hits:
        v, why = "FAIL", "kernel log shows: " + ", ".join(sorted(set(hits)))
    elif qemu_rc not in (None, 0) and "Booting Linux" not in log and "Linux version" not in log:
        v, why = "FAIL", ("QEMU itself could not start, so the kernel was NOT tested (tooling problem): "
                          + log.strip()[-200:])
    elif not log.strip():
        v, why = "FAIL", "no output at all on the serial console (kernel did not start)"
    elif not marker:
        v, why = "FAIL", ("hang: " if timed_out else "") + "init never printed the marker for this run"
    elif timed_out or not done:
        v, why = "FAIL", "init started but the run did not finish cleanly" + (" (timeout)" if timed_out else "")
    else:
        v, why = "PASS", f"kernel booted to userspace in QEMU and init printed the per-run marker ({secs}s)"
    return {"verdict": v, "reason": why, "log": log, "features": features, "seconds": secs,
            "warnings": warnings, "booted_release": (re.search(r"Linux version (\S+)", log) or [None, None])[1]}


def stage_qemu(rep: Report, dist: str, repo: str, info: dict, skip: bool, timeout: int) -> None:
    st = "qemu"
    if skip:
        rep.add(st, "qemu-boot", "SKIPPED", "skipped on request (SKIP_QEMU=1 / --skip-qemu)")
        return
    if not shutil.which("qemu-system-aarch64"):
        rep.add(st, "qemu-boot", "SKIPPED", "qemu-system-aarch64 is not installed (apt install qemu-system-arm)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        initrd, why = build_initramfs(repo, tmp)
        if not initrd:
            rep.add(st, "qemu-boot", "SKIPPED", why)
            return
        nonce = secrets.token_hex(8)
        log_path = os.path.join(dist, "qemu-console.log")
        r = run_qemu(os.path.join(dist, "Image"), initrd, nonce, timeout, log_path)
    rep.add(st, "qemu-boot", r["verdict"], r["reason"] + f"; console log: {os.path.basename(log_path)}",
            seconds=r["seconds"])
    if r["verdict"] != "PASS":
        return
    rel = r["booted_release"]
    rep.add(st, "qemu-release", "PASS" if rel == info.get("kernel_release") else "FAIL",
            f"running kernel reports '{rel}'")
    rep.add(st, "qemu-kernel-warnings", "WARN" if r["warnings"] else "PASS",
            f"{r['warnings']} WARNING splats in the kernel log" if r["warnings"] else "no WARNING splats in the kernel log")
    f = r["features"]
    expect = {
        "tcp_default": ("cubic", "default TCP congestion control is still cubic"),
        "damon_reclaim_enabled": ("N", "DAMON reclaim is built in and OFF by default"),
    }
    for key, (want, text) in expect.items():
        got = f.get(key, "<missing>")
        rep.add(st, f"runtime-{key}", "PASS" if got == want else "FAIL",
                text if got == want else f"expected {key}={want}, init saw '{got}'")
    got = f.get("tcp_available", "<missing>")
    rep.add(st, "runtime-bbr-available", "PASS" if "bbr" in got.split() else "FAIL",
            f"available congestion controls: {got}")
    before, after = f.get("iosched_before", "<missing>"), f.get("iosched_after", "<missing>")
    if before in ("<missing>", "<unreadable>"):
        rep.add(st, "runtime-adios-opt-in", "SKIPPED", "no loop block device in the test VM to read the scheduler list from")
    else:
        ok = "adios" in before.replace("[", "").replace("]", "").split() and "[adios]" not in before \
            and f.get("iosched_select") == "ok" and "[adios]" in after
        rep.add(st, "runtime-adios-opt-in", "PASS" if ok else "FAIL",
                f"offered but not active by default ('{before}'); selecting it works ('{after}')" if ok else
                f"unexpected scheduler state: before='{before}' select={f.get('iosched_select')} after='{after}'")
    got = f.get("config_gz", "<missing>")
    rep.add(st, "runtime-proc-config", "PASS" if got == "present" else "FAIL", f"/proc/config.gz {got}")
    ksu_lines = re.findall(r"^.*KernelSU: .*$", r["log"], flags=re.M)
    if info.get("flavor") == "ksun":
        bad = [ln for ln in ksu_lines if re.search(r"fail|error|abort", ln, re.I)]
        if not ksu_lines:
            rep.add(st, "ksu-driver-init", "FAIL", "no 'KernelSU:' line in the kernel log; the driver did not initialise")
        elif bad:
            rep.add(st, "ksu-driver-init", "WARN", f"driver logged {len(ksu_lines)} lines, {len(bad)} mention an error: {bad[0][-120:]}")
        else:
            rep.add(st, "ksu-driver-init", "PASS", f"KernelSU driver initialised ({len(ksu_lines)} log lines, none reporting an error)")
    else:
        rep.add(st, "ksu-driver-absent", "FAIL" if ksu_lines else "PASS",
                "clean flavor but KernelSU logged at boot" if ksu_lines else "no KernelSU activity in the kernel log")


# --------------------------------------------------------------------------- stage: package
def stage_package(rep: Report, dist: str, repo: str, info: dict) -> None:
    st = "package"
    zips = sorted(f for f in os.listdir(dist) if f.endswith(".zip"))
    if len(zips) != 1:
        rep.add(st, "zip-present", "FAIL", f"expected exactly one zip in dist, found {len(zips)}")
        return
    zpath = os.path.join(dist, zips[0])
    try:
        z = zipfile.ZipFile(zpath)
        bad = z.testzip()
    except zipfile.BadZipFile as e:
        rep.add(st, "zip-integrity", "FAIL", f"not a valid zip: {e}")
        return
    rep.add(st, "zip-integrity", "FAIL" if bad else "PASS", f"corrupt member {bad}" if bad else f"{zips[0]} passes CRC test")
    names = z.namelist()

    need = ["Image", "anykernel.sh", "META-INF/com/google/android/update-binary",
            "META-INF/com/google/android/updater-script", "tools/ak3-core.sh", "tools/busybox", "tools/magiskboot"]
    miss = [n for n in need if n not in names]
    rep.add(st, "zip-contents", "FAIL" if miss else "PASS",
            "missing: " + ", ".join(miss) if miss else f"{len(names)} entries, all required files present")

    payload = [n for n in names if re.search(r"(\.img|\.ko|\.dtb|\.dtbo|Image\.gz|Image\.lz4|dtb|dtbo)$", n)
               or n.startswith(("modules/", "ramdisk/", "patch/", "vendor_ramdisk/"))]
    payload = [n for n in payload if not n.endswith("/")]
    rep.add(st, "only-kernel-payload", "FAIL" if payload else "PASS",
            "unexpected flashable payload in the zip: " + ", ".join(payload[:8]) if payload else
            "the only flashable payload is Image (no dtb/dtbo/ramdisk/modules/partition images)")

    if "Image" in names:
        h = hashlib.sha256(z.read("Image")).hexdigest()
        same = h == sha256(os.path.join(dist, "Image"))
        rep.add(st, "image-identical", "PASS" if same else "FAIL",
                "Image in the zip is the Image that was checked" if same else "Image in the zip differs from dist/Image")

    if "anykernel.sh" not in names:
        return
    ak = z.read("anykernel.sh").decode("utf-8", "replace")
    code = "\n".join(ln.split("#", 1)[0] for ln in ak.splitlines())
    devs = [v.strip() for v in re.findall(r"^device\.name\d+=(.*)$", ak, flags=re.M) if v.strip()]
    want_dev = info.get("device", "peridot")
    ok = re.search(r"^do\.devicecheck=1$", ak, flags=re.M) and devs == [want_dev]
    rep.add(st, "device-restriction", "PASS" if ok else "FAIL",
            f"do.devicecheck=1 and the only device name is '{want_dev}'" if ok else
            f"device check is not restricted to '{want_dev}' (devicecheck/devices: {devs})")

    blocks = re.findall(r"^\s*BLOCK=([^;\s]+)", code, flags=re.M)
    slot = re.findall(r"^\s*IS_SLOT_DEVICE=([^;\s]+)", code, flags=re.M)
    others = [p for p in FORBIDDEN_PARTITIONS if re.search(rf"\b{p}\b", code)]
    raw = re.findall(r"\b(dd|flash_generic|flash_dtbo|write_boot|dump_boot|repack_ramdisk|unpack_ramdisk)\b", code)
    flashes = len(re.findall(r"\bflash_boot\b", code))
    probs = []
    if blocks != ["boot"]:
        probs.append(f"BLOCK={blocks}")
    if slot != ["1"]:
        probs.append(f"IS_SLOT_DEVICE={slot}")
    if others:
        probs.append("mentions other partitions: " + ",".join(others))
    if raw:
        probs.append("uses " + ",".join(sorted(set(raw))))
    if flashes != 1 or "split_boot" not in code:
        probs.append(f"expected exactly split_boot + one flash_boot (found {flashes})")
    if re.search(r"^do\.modules=1$", ak, flags=re.M):
        probs.append("do.modules=1")
    rep.add(st, "writes-only-boot", "FAIL" if probs else "PASS",
            "; ".join(probs) if probs else
            "installer targets BLOCK=boot on the active slot only, kernel replaced with split_boot/flash_boot, "
            "ramdisk untouched, no other partition named")

    man = os.path.join(dist, "ak3-manifest.sha256")
    if os.path.exists(man):
        want = dict(reversed(ln.split(None, 1)) for ln in open(man, encoding="utf-8").read().splitlines() if ln.strip())
        diff = [n for n, h in want.items() if n not in names or hashlib.sha256(z.read(n)).hexdigest() != h]
        extra = [n for n in names if not n.endswith("/") and n not in want and n not in ("Image", "anykernel.sh")]
        rep.add(st, "ak3-files-pinned", "FAIL" if diff or extra else "PASS",
                f"differs from pinned AnyKernel3: {diff[:5]} extra: {extra[:5]}" if diff or extra else
                f"{len(want)} installer files are byte-identical to AnyKernel3 at the pinned commit")
    else:
        rep.add(st, "ak3-files-pinned", "SKIPPED", "no ak3-manifest.sha256 next to the zip")


# --------------------------------------------------------------------------- reporting
def summarise(rep: Report, stages_run: list[str], info: dict) -> dict:
    counts = {k: sum(1 for c in rep.checks if c["status"] == k) for k in ("PASS", "FAIL", "WARN", "SKIPPED")}
    not_run = [s for s in STAGES if s not in stages_run]
    if counts["FAIL"]:
        verdict = "FAILED - do not flash"
    else:
        verdict = "passed all checks available without a phone"
        extra = []
        if counts["SKIPPED"]:
            extra.append(f"{counts['SKIPPED']} skipped")
        if counts["WARN"]:
            extra.append(f"{counts['WARN']} warnings")
        if not_run:
            extra.append("stages not run: " + ", ".join(not_run))
        if extra:
            verdict += " (" + "; ".join(extra) + ")"
        if info.get("base_mismatch"):
            verdict = "DEVELOPMENT BUILD ON AN UNPINNED BASE, not for flashing - " + verdict
    return {"verdict": verdict, "counts": counts, "stages_run": stages_run, "stages_not_run": not_run,
            "limit": LIMIT, "build": info, "checks": rep.checks}


def write_reports(summary: dict, dist: str) -> None:
    with open(os.path.join(dist, "preflight-report.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    b = summary["build"]
    c = summary["counts"]
    lines = [
        "PREFLIGHT REPORT  " + f"{b.get('base')}/{b.get('flavor')}  LTO={b.get('lto')}  {b.get('kernel_release')}",
        "VERDICT: " + summary["verdict"],
        f"PASS {c['PASS']}   FAIL {c['FAIL']}   WARN {c['WARN']}   SKIPPED {c['SKIPPED']}   "
        f"NOT RUN stages: {', '.join(summary['stages_not_run']) or 'none'}",
        "",
        "LIMIT: " + summary["limit"],
        "",
        f"base    {b.get('base_url')} @ {b.get('base_sha_built')}" + ("   ** NOT THE PINNED COMMIT **" if b.get("base_mismatch") else ""),
        f"clang   {b.get('toolchain')}",
        f"root    {b.get('ksu')}   susfs: {b.get('susfs_source')}",
        "",
    ]
    for stage in STAGES:
        if stage in summary["stages_not_run"]:
            lines.append(f"[{stage}]  NOT RUN")
            continue
        lines.append(f"[{stage}]")
        for chk in summary["checks"]:
            if chk["stage"] == stage:
                lines.append(f"  {chk['status']:<7} {chk['id']}: {chk['detail']}")
    with open(os.path.join(dist, "preflight-report.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dist", required=True)
    ap.add_argument("--repo", default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    ap.add_argument("--stages", default=",".join(STAGES))
    ap.add_argument("--resume", action="store_true", help="keep results of stages already in preflight-report.json")
    ap.add_argument("--vendor-modules")
    ap.add_argument("--skip-qemu", action="store_true")
    ap.add_argument("--qemu-timeout", type=int, default=int(os.environ.get("QEMU_TIMEOUT", "420")))
    a = ap.parse_args(argv)

    stages = [s for s in a.stages.split(",") if s]
    for s in stages:
        if s not in STAGES:
            ap.error(f"unknown stage {s}")
    with open(os.path.join(a.dist, "build-info.json"), encoding="utf-8") as fh:
        info = json.load(fh)

    rep = Report()
    ran: list[str] = []
    prev = os.path.join(a.dist, "preflight-report.json")
    if a.resume and os.path.exists(prev):
        with open(prev, encoding="utf-8") as fh:
            old = json.load(fh)
        rep.checks = [c for c in old["checks"] if c["stage"] not in stages]
        ran = [s for s in old["stages_run"] if s not in stages]

    for s in stages:
        try:
            if s == "config":
                stage_config(rep, a.dist, a.repo, info)
            elif s == "kmi":
                stage_kmi(rep, a.dist, a.repo, info, a.vendor_modules)
            elif s == "image":
                stage_image(rep, a.dist, info)
            elif s == "qemu":
                stage_qemu(rep, a.dist, a.repo, info, a.skip_qemu, a.qemu_timeout)
            elif s == "package":
                stage_package(rep, a.dist, a.repo, info)
        except Exception as e:  # a checker crash must never look like a pass
            rep.add(s, "checker-error", "FAIL", f"the {s} stage crashed: {type(e).__name__}: {e}")
        ran.append(s)

    summary = summarise(rep, [s for s in STAGES if s in ran], info)
    write_reports(summary, a.dist)
    print(f"preflight [{','.join(stages)}]: {summary['verdict']}")
    for c in rep.checks:
        if c["stage"] in stages and c["status"] != "PASS":
            print(f"  {c['status']:<7} {c['stage']}/{c['id']}: {c['detail'][:300]}")
    return 1 if summary["counts"]["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
