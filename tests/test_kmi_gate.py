"""Unit tests for the KMI CRC gate, with synthetic changed/removed/added symbols."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts", "verify"))
import kmi_gate  # noqa: E402

GATE = os.path.join(HERE, "..", "scripts", "verify", "kmi_gate.py")
BASE = {"alpha": 0x11111111, "beta": 0x22222222, "gamma": 0x33333333}


def write(d, name, text):
    p = os.path.join(d, name)
    with open(p, "w") as fh:
        fh.write(text)
    return p


def symvers(m):
    return "".join(f"0x{c:08x}\t{s}\tvmlinux\tEXPORT_SYMBOL\t\n" for s, c in m.items())


class Compare(unittest.TestCase):
    def test_identical_passes(self):
        r = kmi_gate.compare(BASE, dict(BASE))
        self.assertTrue(r["ok"])
        self.assertEqual((r["counts"]["changed"], r["counts"]["removed"], r["counts"]["added"]), (0, 0, 0))

    def test_changed_crc_fails(self):
        cand = dict(BASE, beta=0xDEADBEEF)
        r = kmi_gate.compare(BASE, cand)
        self.assertFalse(r["ok"])
        self.assertEqual([e["symbol"] for e in r["changed"]], ["beta"])
        self.assertEqual(r["changed"][0]["candidate"], "0xdeadbeef")

    def test_removed_symbol_fails(self):
        cand = {k: v for k, v in BASE.items() if k != "gamma"}
        r = kmi_gate.compare(BASE, cand)
        self.assertFalse(r["ok"])
        self.assertEqual(r["removed"], ["gamma"])

    def test_added_symbol_is_fine(self):
        r = kmi_gate.compare(BASE, dict(BASE, delta=0x44444444))
        self.assertTrue(r["ok"])
        self.assertEqual(r["added"], ["delta"])

    def test_accepted_drift_needs_exact_new_crc(self):
        cand = dict(BASE, beta=0xDEADBEEF)
        self.assertTrue(kmi_gate.compare(BASE, cand, accepted={"beta": 0xDEADBEEF})["ok"])
        self.assertFalse(kmi_gate.compare(BASE, cand, accepted={"beta": 0x1})["ok"])
        self.assertFalse(kmi_gate.compare(BASE, cand, accepted={"alpha": 0xDEADBEEF})["ok"])

    def test_required_missing_and_mismatch_fail(self):
        r = kmi_gate.compare(BASE, dict(BASE), required={"alpha": None, "zeta": None})
        self.assertFalse(r["ok"])
        self.assertEqual(r["required_missing"], ["zeta"])
        r = kmi_gate.compare(BASE, dict(BASE), required={"alpha": 0x99})
        self.assertFalse(r["ok"])
        self.assertEqual(r["required_mismatch"][0]["symbol"], "alpha")
        self.assertTrue(kmi_gate.compare(BASE, dict(BASE), required={"alpha": 0x11111111, "beta": None})["ok"])

    def test_provided_elsewhere_is_not_removed(self):
        cand = {k: v for k, v in BASE.items() if k != "gamma"}
        r = kmi_gate.compare(BASE, cand, provided_elsewhere={"gamma"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["provided_elsewhere"], ["gamma"])


class Parsing(unittest.TestCase):
    def test_stg(self):
        stg = ('elf_symbol {\n  id: 0x1\n  name: "foo"\n  is_defined: true\n  crc: 0x0c8597fa\n}\n'
               'elf_symbol {\n  id: 0x2\n  name: "nocrc"\n  is_defined: true\n}\n'
               'function {\n  id: 0x3\n  name: "notasymbol"\n  crc: 0x1\n}\n'
               'elf_symbol {\n  id: 0x4\n  name: "bar"\n  crc: 0xffffffff\n  full_name: "bar"\n}\n')
        with tempfile.TemporaryDirectory() as d:
            got = kmi_gate.stg_to_symvers(write(d, "a.stg", stg))
        self.assertEqual(got, {"foo": 0x0C8597FA, "bar": 0xFFFFFFFF})

    def test_empty_stg_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                kmi_gate.stg_to_symvers(write(d, "a.stg", "nothing here\n"))

    def test_garbage_symvers_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                kmi_gate.load_symvers(write(d, "x", "this is not a symvers file\n"))

    def test_required_formats(self):
        with tempfile.TemporaryDirectory() as d:
            got = kmi_gate.load_required(write(d, "r", "[abi_symbol_list]\n# c\n  foo\n0x00000001\tbar\n"))
        self.assertEqual(got, {"foo": None, "bar": 1})


class Cli(unittest.TestCase):
    def run_gate(self, base, cand, *extra):
        with tempfile.TemporaryDirectory() as d:
            a, b = write(d, "a", symvers(base)), write(d, "b", symvers(cand))
            return subprocess.run([sys.executable, GATE, "compare", a, b, *extra], capture_output=True, text=True)

    def test_exit_codes(self):
        self.assertEqual(self.run_gate(BASE, BASE).returncode, 0)
        self.assertEqual(self.run_gate(BASE, dict(BASE, delta=1)).returncode, 0)
        r = self.run_gate(BASE, dict(BASE, alpha=5))
        self.assertEqual(r.returncode, 1)
        self.assertIn("CHANGED\talpha\t0x11111111\t0x00000005", r.stdout)
        r = self.run_gate(BASE, {"alpha": BASE["alpha"]})
        self.assertEqual(r.returncode, 1)
        self.assertIn("REMOVED\tbeta", r.stdout)
        self.assertIn("removed=2", r.stderr)


if __name__ == "__main__":
    unittest.main()
