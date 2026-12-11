#!/usr/bin/env python3
"""Firmware hard gate for XeGfx.kext (Issue #46).

The 2026-12-10 boot failure happened because tools/link.sh embedded firmware from a default path
that did not exist: the table silently came out empty, GuC/HuC/GSC never came up, XeGfxAccel never
matched and WindowServer aborted.  This gate makes that class of build impossible to ship:

  * XEGFX_FW must be set explicitly and contain all four MTL blobs (no silent fallback);
  * after linking, every blob name must appear in the binary's embedded `_xg_fw_embedded` table;
  * `__DATA/__const` must be larger than 2 MB (the four blobs are ~2.08 MB together);
  * every blob must also be present in Contents/Resources.

  python3 subsystems/display-kms/builders/xegfx_fw_gate.py check-fw "$XEGFX_FW"
  python3 subsystems/display-kms/builders/xegfx_fw_gate.py verify-kext /path/to/XeGfx.kext
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys

BLOBS = ["mtl_guc_70.bin", "mtl_dmc.bin", "mtl_huc_gsc.bin", "mtl_gsc_1.bin"]
MIN_CONST = 2_000_000


class GateError(RuntimeError):
    pass


def resolve_firmware(explicit: str | None = None) -> pathlib.Path:
    """XEGFX_FW is mandatory; there is deliberately no default path to fall back to."""
    value = explicit if explicit is not None else os.environ.get("XEGFX_FW")
    if not value:
        raise GateError("XEGFX_FW is not set (point it at the linux-firmware tree with "
                        "mtl_guc_70.bin/mtl_dmc.bin/mtl_huc_gsc.bin/mtl_gsc_1.bin)")
    path = pathlib.Path(value).expanduser()
    if not path.is_dir():
        raise GateError(f"XEGFX_FW is not a directory: {path}")
    missing = [b for b in BLOBS if not (path / b).is_file() or (path / b).stat().st_size == 0]
    if missing:
        raise GateError(f"{path} is missing firmware blob(s): {', '.join(missing)}")
    return path


def parse_const_size(size_output: str) -> int:
    """Return the size of the __const section inside the __DATA segment (0 if absent)."""
    segment = None
    for line in size_output.splitlines():
        line = line.strip()
        m = re.match(r"Segment (\S+):\s+(\d+)", line)
        if m:
            segment = m.group(1)
            continue
        m = re.match(r"Section (\S+):\s+(\d+)", line)
        if m and segment == "__DATA" and m.group(1) == "__const":
            return int(m.group(2))
    return 0


def embedded_blob_names(strings_output: str) -> set[str]:
    return {b for b in BLOBS if b in strings_output}


def check_binary(binary: pathlib.Path) -> dict:
    if not binary.is_file():
        raise GateError(f"binary not found: {binary}")
    strings = subprocess.run(["strings", "-a", str(binary)], capture_output=True, text=True, check=True).stdout
    size = subprocess.run(["size", "-m", str(binary)], capture_output=True, text=True, check=True).stdout
    names = embedded_blob_names(strings)
    const = parse_const_size(size)
    missing = [b for b in BLOBS if b not in names]
    ok = not missing and const > MIN_CONST
    return {"ok": ok, "missing_blobs": missing, "const": const, "min_const": MIN_CONST}


def check_kext(kext: pathlib.Path) -> dict:
    result = check_binary(kext / "Contents" / "MacOS" / "XeGfx")
    res_dir = kext / "Contents" / "Resources"
    res_missing = [b for b in BLOBS if not (res_dir / b).is_file() or (res_dir / b).stat().st_size == 0]
    result["resources_missing"] = res_missing
    result["ok"] = result["ok"] and not res_missing
    return result


def render(path: pathlib.Path, result: dict) -> str:
    if result["ok"]:
        return (f"PASS: {path.name} embeds {len(BLOBS)} firmware blobs "
                f"(__DATA/__const {result['const']} B > {result['min_const']})")
    lines = [f"FAIL: {path} firmware gate"]
    if result.get("missing_blobs"):
        lines.append(f"  not embedded: {', '.join(result['missing_blobs'])}")
    if result["const"] <= result["min_const"]:
        lines.append(f"  __DATA/__const is {result['const']} B (must be > {result['min_const']})")
    if result.get("resources_missing"):
        lines.append(f"  missing from Resources: {', '.join(result['resources_missing'])}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_fw = sub.add_parser("check-fw", help="validate an XEGFX_FW directory")
    p_fw.add_argument("dir", nargs="?", help="firmware directory (defaults to $XEGFX_FW)")
    p_kext = sub.add_parser("verify-kext", help="verify a built XeGfx.kext")
    p_kext.add_argument("kext", type=pathlib.Path)
    args = ap.parse_args(argv)

    try:
        if args.cmd == "check-fw":
            path = resolve_firmware(args.dir)
            print(f"PASS: {path} carries {len(BLOBS)} firmware blobs")
            return 0
        result = check_kext(args.kext)
        print(render(args.kext, result))
        return 0 if result["ok"] else 1
    except (GateError, subprocess.CalledProcessError) as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
