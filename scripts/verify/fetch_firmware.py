#!/usr/bin/env python3
"""Fetch selected partitions of an official full OTA and lay out the kernel modules in it.

Reads the OTA zip with HTTP range requests, so only the wanted partitions are
downloaded. Every operation and every finished partition is checked against the
SHA-256 values in the OTA's own manifest. (The whole-file MD5 is NOT checked,
because the whole file is never downloaded.) Nothing from the firmware is executed.

  fetch_firmware.py <source> <outdir>
<source> is a full OTA zip you already downloaded, an https URL, or
"lineage:<device>" for the newest official LineageOS build.
Result: <outdir>/modules/**.ko, stock-config, firmware-info.json
"""
from __future__ import annotations
import bz2, hashlib, json, lzma, os, shutil, struct, subprocess, sys, time, urllib.error, urllib.request

WANT = ["boot", "vendor_boot", "vendor_dlkm", "system_dlkm"]
OPTIONAL = {"system_dlkm"}
UA = "peridot-kernel-ci (+https://github.com/wheezyturbo/peridot-kernel)"
OP_REPLACE, OP_REPLACE_BZ, OP_ZERO, OP_DISCARD, OP_REPLACE_XZ = 0, 1, 6, 7, 8


def die(msg: str) -> None:
    sys.exit(f"fetch_firmware: {msg}")


def varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 127) << s
        if c < 128:
            return r, i
        s += 7


def pb(b: bytes) -> dict[int, list]:
    """Decode one protobuf message to {field: [values]}."""
    out: dict[int, list] = {}
    i = 0
    while i < len(b):
        key, i = varint(b, i)
        wt = key & 7
        if wt == 0:
            v, i = varint(b, i)
        elif wt == 2:
            n, i = varint(b, i)
            v = bytes(b[i:i + n])
            i += n
        elif wt == 1:
            v = b[i:i + 8]
            i += 8
        elif wt == 5:
            v = b[i:i + 4]
            i += 4
        else:
            raise ValueError(f"wire type {wt}")
        out.setdefault(key >> 3, []).append(v)
    return out


class Remote:
    def __init__(self, url: str) -> None:
        self.url = url
        self.got = 0
        req = urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            if r.status != 206:
                die(f"server ignored the range request (HTTP {r.status})")
            self.size = int(r.headers["Content-Range"].rsplit("/", 1)[1])
            self.url = r.geturl()       # stay on the mirror we were redirected to

    def read(self, off: int, n: int) -> bytes:
        for attempt in range(5):
            try:
                req = urllib.request.Request(self.url, headers={
                    "Range": f"bytes={off}-{off + n - 1}", "User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as r:
                    if r.status != 206:
                        raise OSError(f"HTTP {r.status}")
                    d = r.read()
                if len(d) != n:
                    raise OSError("short read")
                self.got += n
                return d
            except OSError as e:
                if attempt == 4:
                    die(f"download failed: {e}")
                time.sleep(3 * (attempt + 1))
        raise AssertionError


class Local:
    def __init__(self, path: str) -> None:
        self.f = open(path, "rb")
        self.size = os.path.getsize(path)
        self.got = 0

    def read(self, off: int, n: int) -> bytes:
        self.f.seek(off)
        d = self.f.read(n)
        if len(d) != n:
            die("the file is truncated; download it again")
        return d


def newest_lineage(device: str) -> str:
    api = f"https://download.lineageos.org/api/v2/devices/{device}/builds"
    with urllib.request.urlopen(urllib.request.Request(api, headers={"User-Agent": UA}), timeout=60) as r:
        builds = json.load(r)
    for b in sorted(builds, key=lambda x: x.get("datetime", 0), reverse=True):
        for f in b["files"]:
            if f["filename"].startswith("lineage-") and f["filename"].endswith(".zip"):
                print(f"LineageOS build: {f['filename']}", flush=True)
                return f["url"]
    die("no LineageOS build found")
    raise AssertionError


def find_payload(r: Remote) -> int:
    """Offset of the stored payload.bin inside the zip (zip64 aware)."""
    tail_n = min(r.size, 1 << 17)
    tail = r.read(r.size - tail_n, tail_n)
    e = tail.rfind(b"PK\x05\x06")
    if e < 0:
        die("no zip end record")
    cd_size, cd_off = struct.unpack_from("<II", tail, e + 12)
    if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        z = tail.rfind(b"PK\x06\x06")
        if z < 0:
            die("no zip64 end record")
        cd_size, cd_off = struct.unpack_from("<QQ", tail, z + 40)
    cd = r.read(cd_off, cd_size)
    i = 0
    while cd[i:i + 4] == b"PK\x01\x02":
        method, = struct.unpack_from("<H", cd, i + 10)
        csz, usz, nl, xl, cl = struct.unpack_from("<IIHHH", cd, i + 20)
        lho, = struct.unpack_from("<I", cd, i + 42)
        name = cd[i + 46:i + 46 + nl]
        extra = cd[i + 46 + nl:i + 46 + nl + xl]
        if name == b"payload.bin":
            if method != 0:
                die("payload.bin is compressed; cannot range-read it")
            j = 0
            while j + 4 <= len(extra):
                hid, hs = struct.unpack_from("<HH", extra, j)
                if hid == 1 and lho == 0xFFFFFFFF:
                    lho, = struct.unpack_from("<Q", extra, j + 4 + 8 * ((usz == 0xFFFFFFFF) + (csz == 0xFFFFFFFF)))
                j += 4 + hs
            h = r.read(lho, 30)
            n2, x2 = struct.unpack_from("<HH", h, 26)
            return lho + 30 + n2 + x2
        i += 46 + nl + xl + cl
    die("no payload.bin in the zip")
    raise AssertionError


def extract(r: Remote, base: int, out: str) -> dict:
    hdr = r.read(base, 24)
    magic, ver, mlen, slen = struct.unpack(">4sQQI", hdr)
    if magic != b"CrAU" or ver != 2:
        die("not a version 2 payload")
    man = pb(r.read(base + 24, mlen))
    blk = man.get(3, [4096])[0]
    data0 = base + 24 + mlen + slen
    info = {}
    for raw in man[13]:
        p = pb(raw)
        name = p[1][0].decode()
        if name not in WANT:
            continue
        ni = pb(p[7][0])
        size, want = ni[1][0], ni[2][0]
        path = os.path.join(out, name + ".img")
        with open(path, "wb") as f:
            f.truncate(size)
            for rawop in p[8]:
                op = pb(rawop)
                typ = op.get(1, [0])[0]
                if typ in (OP_ZERO, OP_DISCARD):
                    continue
                d = r.read(data0 + op.get(2, [0])[0], op[3][0])
                if 8 in op and hashlib.sha256(d).digest() != op[8][0]:
                    die(f"{name}: operation hash mismatch")
                if typ == OP_REPLACE_BZ:
                    d = bz2.decompress(d)
                elif typ == OP_REPLACE_XZ:
                    d = lzma.decompress(d)
                elif typ != OP_REPLACE:
                    die(f"{name}: unsupported operation type {typ}")
                pos = 0
                for ext in op[6]:
                    x = pb(ext)
                    n = x[2][0] * blk
                    f.seek(x.get(1, [0])[0] * blk)
                    f.write(d[pos:pos + n])
                    pos += n
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while c := f.read(1 << 20):
                h.update(c)
        if h.digest() != want:
            die(f"{name}: partition hash mismatch")
        info[name] = {"size": size, "sha256": want.hex()}
        print(f"{name}: {size} bytes, manifest sha256 ok", flush=True)
    missing = [w for w in WANT if w not in info and w not in OPTIONAL]
    if missing:
        die("partitions missing from the OTA: " + ", ".join(missing))
    return info


def unpack_any(d: bytes) -> bytes:
    if d[:2] == b"\x1f\x8b":
        cmd = ["gzip", "-dc"]
    elif d[:4] in (b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18"):
        cmd = ["lz4", "-dc"]
    else:
        return d
    p = subprocess.run(cmd, input=d, capture_output=True)      # trailing padding makes rc nonzero
    if not p.stdout:
        die(f"{cmd[0]} failed: {p.stderr[-200:]!r}")
    return p.stdout


def cpio_modules(d: bytes, dest: str) -> int:
    """Write only *.ko members, by base name, so archive paths cannot escape dest."""
    os.makedirs(dest, exist_ok=True)
    i = n = 0
    while True:
        i = d.find(b"07070", i)
        if i < 0 or i + 110 > len(d):
            return n
        try:
            f = [int(d[i + 6 + 8 * k:i + 14 + 8 * k], 16) for k in range(13)]
        except ValueError:
            i += 1
            continue
        size, nl = f[6], f[11]
        name = d[i + 110:i + 110 + nl - 1].decode("latin-1")
        a = (i + 110 + nl + 3) & ~3
        if name.endswith(".ko") and size:
            with open(os.path.join(dest, os.path.basename(name)), "wb") as fh:
                fh.write(d[a:a + size])
            n += 1
        i = (a + size + 3) & ~3


def vendor_ramdisks(img: bytes) -> list[bytes]:
    if img[:8] != b"VNDRBOOT":
        die("vendor_boot has no VNDRBOOT magic")
    ver, page = struct.unpack_from("<II", img, 8)
    rsz, = struct.unpack_from("<I", img, 24)
    hsz, dsz = struct.unpack_from("<II", img, 28 + 2048 + 4 + 16)
    up = lambda x: (x + page - 1) // page * page        # noqa: E731
    rd = up(hsz)
    if ver < 4:
        return [img[rd:rd + rsz]]
    _tsz, cnt, esz = struct.unpack_from("<III", img, 28 + 2048 + 4 + 16 + 8 + 8)
    t = rd + up(rsz) + up(dsz)
    return [img[rd + o:rd + o + s] for s, o in
            (struct.unpack_from("<II", img, t + k * esz) for k in range(cnt))]


def main() -> None:
    src, out = sys.argv[1], os.path.abspath(sys.argv[2])
    shutil.rmtree(out, ignore_errors=True)
    mods = os.path.join(out, "modules")
    os.makedirs(mods)
    if os.path.isfile(src):
        r = Local(src)
    else:
        url = newest_lineage(src[8:]) if src.startswith("lineage:") else src
        if not url.startswith("https://"):
            die(f"{src}: no such file, and not an https URL")
        try:
            r = Remote(url)
        except urllib.error.HTTPError as e:
            die(f"{url}: HTTP {e.code}, the server refused the file")
        src = r.url
    print(f"OTA is {r.size} bytes", flush=True)
    info = extract(r, find_payload(r), out)
    print(f"downloaded {r.got} bytes in total", flush=True)

    counts = {}
    for name in ("vendor_dlkm", "system_dlkm"):
        if name not in info:
            continue
        dest = os.path.join(mods, name)
        img = os.path.join(out, name + ".img")
        with open(img, "rb") as f:
            head = f.read(2048)
        if head[1024:1028] == b"\xe2\xe1\xf5\xe0":
            p = subprocess.run(["fsck.erofs", f"--extract={dest}", img], capture_output=True, text=True)
            if p.returncode:
                die(f"{name}: fsck.erofs: {p.stderr[-300:]}")
        elif head[1080:1082] == b"\x53\xef":
            os.makedirs(dest)
            subprocess.run(["debugfs", "-R", f"rdump / {dest}", img], capture_output=True, check=True)
        else:
            die(f"{name}: unknown filesystem")
        counts[name] = sum(f.endswith(".ko") for _, _, fs in os.walk(dest) for f in fs)
    with open(os.path.join(out, "vendor_boot.img"), "rb") as f:
        vb = f.read()
    counts["vendor_boot"] = 0
    for k, rd in enumerate(vendor_ramdisks(vb)):
        counts["vendor_boot"] += cpio_modules(unpack_any(rd), os.path.join(mods, f"vendor_boot-{k}"))
    empty = [k for k, v in counts.items() if not v]
    if empty:
        die("found no modules in: " + ", ".join(empty))

    with open(os.path.join(out, "boot.img"), "rb") as f:
        b = f.read()
    if b[:8] != b"ANDROID!":
        die("boot.img has no ANDROID! magic")
    ksz, = struct.unpack_from("<I", b, 8)
    kern = unpack_any(b[4096:4096 + ksz])
    a, z = kern.find(b"IKCFG_ST"), kern.find(b"IKCFG_ED")
    if 0 <= a < z:
        cfg = subprocess.run(["gzip", "-dc"], input=kern[a + 8:z], capture_output=True).stdout
        with open(os.path.join(out, "stock-config"), "wb") as f:
            f.write(cfg)
    v = kern.find(b"Linux version ")
    banner = kern[v:kern.index(b"\n", v)].decode("latin-1") if v >= 0 else "not found"
    res = {"source": os.path.basename(src), "partitions": info, "modules": counts, "stock_banner": banner,
           "stock_kernel_bytes": len(kern), "stock_config_found": 0 <= a < z}
    with open(os.path.join(out, "firmware-info.json"), "w") as f:
        json.dump(res, f, indent=2)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
