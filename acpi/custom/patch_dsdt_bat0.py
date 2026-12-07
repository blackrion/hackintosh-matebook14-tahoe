#!/usr/bin/env python3
"""In-place binary rename of HWEC.BAT0._STA/_BIX/_BST, AC0._PSR, and HWEC.LIDV inside DSDT-FLMH-SCOPE.aml
so Darwin-only SSDT-BAT0.aml can override them cleanly without symbol collisions.

OpenCore applies ACPI -> Patch BEFORE ACPI -> Add, so DSDT tables injected via ACPI -> Add
must carry method renames directly in the .aml file (with updated ACPI header checksum).
"""
import os
import sys
import tempfile
from pathlib import Path

PATCHES = [
    ("BAT0._STA -> XSTA", bytes.fromhex("5f53544100a0117b"), bytes.fromhex("5853544100a0117b")),
    ("BAT0._BIX -> XBIX", bytes.fromhex("5f42495808"), bytes.fromhex("5842495808")),
    ("BAT0._BST -> XBST", bytes.fromhex("5f42535408"), bytes.fromhex("5842535408")),
    ("AC0._PSR  -> XPSR", bytes.fromhex("5f50535200"), bytes.fromhex("5850535200")),
    ("HWEC.LIDV -> XLID", bytes.fromhex("141b4c49445608"), bytes.fromhex("141b584c494408")),
]


def patch_dsdt_bytes(data: bytes) -> tuple[bytes, bool]:
    if len(data) < 36 or data[:4] != b"DSDT":
        raise ValueError(f"Invalid DSDT table (len={len(data)}, sig={data[:4]!r})")
    tlen = int.from_bytes(data[4:8], "little")
    if tlen != len(data):
        raise ValueError(f"DSDT length mismatch: header={tlen} != file={len(data)}")
    raw = bytearray(data)
    changed = False
    for label, find_b, repl_b in PATCHES:
        if len(find_b) != len(repl_b):
            raise ValueError(f"Length mismatch in patch definition {label}")
        c_find, c_repl = raw.count(find_b), raw.count(repl_b)
        if c_find == 1:
            idx = raw.index(find_b)
            raw[idx : idx + len(find_b)] = repl_b
            changed = True
        elif not (c_find == 0 and c_repl == 1):
            raise ValueError(f"Unexpected match counts for {label}: find={c_find}, repl={c_repl}")
    old_ck = raw[9]
    raw[9] = 0
    raw[9] = (-sum(raw)) & 0xFF
    if raw[9] != old_ck:
        changed = True
    return bytes(raw), changed


def main() -> int:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <path/to/DSDT-FLMH-SCOPE.aml>", file=sys.stderr)
        return 2
    p = Path(sys.argv[1])
    try:
        out, changed = patch_dsdt_bytes(p.read_bytes())
    except ValueError as exc:
        raise SystemExit(f"ABORT: {exc}")
    if changed:
        fd, tmp = tempfile.mkstemp(prefix=".dsdt.", dir=str(p.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(out)
            os.replace(tmp, p)
        except BaseException:
            os.unlink(tmp)
            raise
        print(f"Wrote updated {p} (len={len(out)}, checksum=0x{out[9]:02x})")
    else:
        print(f"No write needed ({p} already up to date, checksum=0x{out[9]:02x})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
