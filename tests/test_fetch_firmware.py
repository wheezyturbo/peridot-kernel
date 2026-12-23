import hashlib, io, lzma, os, struct, sys, tempfile, unittest, zipfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "verify"))
import fetch_firmware as ff


def vi(n):
    o = b""
    while True:
        o += bytes([(n & 127) | (128 if n > 127 else 0)])
        n >>= 7
        if not n:
            return o


def fv(k, n): return vi(k << 3) + vi(n)
def fb(k, b): return vi(k << 3 | 2) + vi(len(b)) + b


def make_ota(corrupt=False):
    blobs, parts, imgs = b"", b"", {}
    for idx, name in enumerate(ff.WANT):
        img = bytes([65 + idx]) * 4096 + b"\0" * 4096 + os.urandom(4096)
        imgs[name] = img
        ops = b""
        for typ, start in ((ff.OP_REPLACE_XZ, 0), (ff.OP_ZERO, 1), (ff.OP_REPLACE, 2)):
            raw = img[start * 4096:(start + 1) * 4096]
            ext = (fv(1, start) if start else b"") + fv(2, 1)
            op = fv(1, typ) if typ else b""
            if typ != ff.OP_ZERO:
                d = lzma.compress(raw) if typ == ff.OP_REPLACE_XZ else raw
                op += fv(2, len(blobs)) + fv(3, len(d)) + fb(8, hashlib.sha256(d).digest())
                blobs += d
            ops += fb(8, op + fb(6, ext))
        parts += fb(13, fb(1, name.encode()) + fb(7, fv(1, len(img)) + fb(2, hashlib.sha256(img).digest())) + ops)
    man = fv(3, 4096) + parts
    if corrupt:
        blobs = blobs[:-1] + bytes([blobs[-1] ^ 1])
    payload = struct.pack(">4sQQI", b"CrAU", 2, len(man), 0) + man + blobs
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as f:
        f.writestr("metadata", "x")
        f.writestr("payload.bin", payload)
    return z.getvalue(), imgs


class Fake:
    def __init__(self, d): self.d, self.size, self.got = d, len(d), 0
    def read(self, off, n): return self.d[off:off + n]


class Ota(unittest.TestCase):
    def test_extract(self):
        d, imgs = make_ota()
        with tempfile.TemporaryDirectory() as t:
            r = Fake(d)
            ff.extract(r, ff.find_payload(r), t)
            for n, img in imgs.items():
                with open(os.path.join(t, n + ".img"), "rb") as f:
                    self.assertEqual(f.read(), img)

    def test_corruption_is_refused(self):
        d, _ = make_ota(corrupt=True)
        with tempfile.TemporaryDirectory() as t, self.assertRaises(SystemExit):
            r = Fake(d)
            ff.extract(r, ff.find_payload(r), t)

    def test_cpio_cannot_escape(self):
        name, body = b"lib/modules/../../../evil.ko\0", b"DATA"
        h = b"070701" + b"".join(b"%08x" % x for x in (1, 0o100644, 0, 0, 1, 0, len(body), 0, 0, 0, 0, len(name), 0))
        d = h + name
        d += b"\0" * (-len(d) % 4) + body
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(ff.cpio_modules(d, os.path.join(t, "m")), 1)
            self.assertEqual(os.listdir(os.path.join(t, "m")), ["evil.ko"])


if __name__ == "__main__":
    unittest.main()
