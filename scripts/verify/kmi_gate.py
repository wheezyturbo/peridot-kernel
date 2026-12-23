#!/usr/bin/env python3
"""KMI gate: compare exported-symbol CRCs of a build against a baseline.

A prebuilt vendor module records the CRC of every symbol it imports. The
kernel refuses the module when a CRC differs or the symbol is gone, and on
this phone that means a bootloop. So:

  CHANGED  (same symbol, different CRC)   -> FAIL
  REMOVED  (in baseline, not in build)    -> FAIL
  ADDED    (new export)                   -> fine
  ACCEPTED (changed, but the new CRC is listed in an accepted-drift file
            that records real boot evidence)  -> reported, not a failure

Usage:
  kmi_gate.py stg2symvers <abi_gki_aarch64.stg>            > baseline.symvers
  kmi_gate.py compare <baseline> <candidate> [--required FILE]
                      [--accepted FILE] [--provided-elsewhere FILE] [--json OUT]

File formats accepted everywhere: Module.symvers ("0xCRC<TAB>name<TAB>...")
or "0xCRC name" pairs. A --required file may also be bare symbol names.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

CRC_RE = re.compile(r"^(0x)?[0-9a-fA-F]{1,8}$")


def load_symvers(path: str) -> dict[str, int]:
    """symbol -> crc from a Module.symvers-like file."""
    out: dict[str, int] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2 or not CRC_RE.match(parts[0]):
                raise ValueError(f"{path}: not a 'crc symbol' line: {raw.rstrip()!r}")
            out[parts[1]] = int(parts[0], 16)
    return out


def load_required(path: str) -> dict[str, int | None]:
    """symbol -> crc (or None when the file lists bare names)."""
    out: dict[str, int | None] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].strip()
            if not line or line == "[abi_symbol_list]":
                continue
            parts = line.split()
            if len(parts) >= 2 and CRC_RE.match(parts[0]) and parts[0].lower().startswith("0x"):
                out[parts[1]] = int(parts[0], 16)
            else:
                out[parts[0]] = None
    return out


def stg_to_symvers(path: str) -> dict[str, int]:
    """Extract name -> crc from an ABI .stg (text protobuf) file.

    Every exported KMI symbol is an `elf_symbol { name: "..." crc: 0x... }`
    block. Symbols without a crc field are skipped (they are not versioned).
    """
    out: dict[str, int] = {}
    name = crc = None
    inside = False
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("elf_symbol {"):
                inside, name, crc = True, None, None
            elif inside and line.startswith("  name: \""):
                name = line.split('"')[1]
            elif inside and line.startswith("  crc: "):
                crc = int(line.split()[1], 16)
            elif inside and line.startswith("}"):
                inside = False
                if name is not None and crc is not None:
                    out[name] = crc
    if not out:
        raise ValueError(f"{path}: no elf_symbol blocks with a crc found")
    return out


def compare(baseline: dict[str, int], candidate: dict[str, int],
            required: dict[str, int | None] | None = None,
            accepted: dict[str, int] | None = None,
            provided_elsewhere: set[str] | None = None) -> dict:
    """Pure comparison; returns a result dict with 'ok'."""
    accepted = accepted or {}
    provided_elsewhere = provided_elsewhere or set()
    changed, removed, added, acc, elsewhere = [], [], [], [], []
    for sym in sorted(baseline):
        if sym not in candidate:
            if sym in provided_elsewhere:
                elsewhere.append(sym)
            else:
                removed.append(sym)
        elif candidate[sym] != baseline[sym]:
            entry = {"symbol": sym, "baseline": f"0x{baseline[sym]:08x}", "candidate": f"0x{candidate[sym]:08x}"}
            if accepted.get(sym) == candidate[sym]:
                acc.append(entry)
            else:
                changed.append(entry)
    for sym in sorted(candidate):
        if sym not in baseline:
            added.append(sym)

    req_missing, req_mismatch = [], []
    if required:
        for sym in sorted(required):
            if sym not in candidate:
                if sym not in provided_elsewhere:
                    req_missing.append(sym)
            elif required[sym] is not None and required[sym] != candidate[sym]:
                req_mismatch.append({"symbol": sym, "required": f"0x{required[sym]:08x}",
                                     "candidate": f"0x{candidate[sym]:08x}"})
    ok = not (changed or removed or req_missing or req_mismatch)
    return {
        "ok": ok,
        "counts": {"baseline": len(baseline), "candidate": len(candidate), "changed": len(changed),
                   "removed": len(removed), "added": len(added), "accepted": len(acc),
                   "provided_elsewhere": len(elsewhere),
                   "required": len(required) if required else 0,
                   "required_missing": len(req_missing), "required_mismatch": len(req_mismatch)},
        "changed": changed, "removed": removed, "accepted": acc, "added": added,
        "provided_elsewhere": elsewhere,
        "required_missing": req_missing, "required_mismatch": req_mismatch,
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stg2symvers")
    s.add_argument("stg")
    c = sub.add_parser("compare")
    c.add_argument("baseline")
    c.add_argument("candidate")
    c.add_argument("--required")
    c.add_argument("--accepted")
    c.add_argument("--provided-elsewhere", help="file of symbol names exported by modules we do not ship")
    c.add_argument("--json")
    a = ap.parse_args(argv)

    if a.cmd == "stg2symvers":
        for name, crc in sorted(stg_to_symvers(a.stg).items()):
            print(f"0x{crc:08x}\t{name}")
        return 0

    res = compare(
        load_symvers(a.baseline), load_symvers(a.candidate),
        load_required(a.required) if a.required else None,
        load_symvers(a.accepted) if a.accepted else None,
        set(load_required(a.provided_elsewhere)) if a.provided_elsewhere else None,
    )
    for e in res["changed"]:
        print(f"CHANGED\t{e['symbol']}\t{e['baseline']}\t{e['candidate']}")
    for sym in res["removed"]:
        print(f"REMOVED\t{sym}")
    for e in res["accepted"]:
        print(f"ACCEPTED\t{e['symbol']}\t{e['baseline']}\t{e['candidate']}")
    for sym in res["required_missing"]:
        print(f"REQUIRED-MISSING\t{sym}")
    for e in res["required_mismatch"]:
        print(f"REQUIRED-MISMATCH\t{e['symbol']}\t{e['required']}\t{e['candidate']}")
    cnt = res["counts"]
    print("SUMMARY " + " ".join(f"{k}={v}" for k, v in cnt.items()), file=sys.stderr)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
