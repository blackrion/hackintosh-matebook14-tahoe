#!/usr/bin/env python3
"""Offline tests for FLMHHybridPM: HWP rescale arithmetic (host build of hwp_math.h) and, on the live machine, that
the XCPM routine the kext routes exists byte for byte in the installed kernel."""
from __future__ import annotations

import pathlib
import platform
import struct
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
KERNEL = pathlib.Path("/System/Library/Kernels/kernel")
PROLOGUE = bytes([0x55, 0x48, 0x89, 0xE5, 0x53, 0x50, 0x89, 0xFB])
WRITE = bytes([0x89, 0xF8, 0xC1, 0xEA, 0x18, 0xB9, 0x74, 0x07, 0x00, 0x00, 0x0F, 0x30])
WRITE_AT, KNOWN_OFF, SCAN = 0x168, 0x1190, 0x4000


def math_test() -> None:
    with tempfile.TemporaryDirectory() as td:
        exe = pathlib.Path(td) / "t"
        subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-o", str(exe), str(REPO / "subsystems/cpu-pm/hybridpm/test_hwp_math.c")], check=True)
        out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()
    print(out)


def vm_to_file(data: bytes, vm: int) -> int | None:
    ncmds = struct.unpack_from("<I", data, 16)[0]
    off = 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 0x19:  # LC_SEGMENT_64
            vmaddr, _vmsize, fileoff, filesize = struct.unpack_from("<QQQQ", data, off + 24)
            if vmaddr <= vm < vmaddr + filesize:
                return fileoff + (vm - vmaddr)
        off += size
    return None


def find_site(data: bytes, base_off: int) -> int | None:
    def at(o: int) -> bool:
        return data[o:o + len(PROLOGUE)] == PROLOGUE and data[o + WRITE_AT:o + WRITE_AT + len(WRITE)] == WRITE
    if at(base_off + KNOWN_OFF):
        return KNOWN_OFF
    hits = [i for i in range(SCAN - WRITE_AT - len(WRITE)) if at(base_off + i)]
    return hits[0] if len(hits) == 1 else None


def kernel_site_test() -> None:
    if platform.system() != "Darwin" or not KERNEL.exists() or platform.machine() != "x86_64":
        print("SKIP: kernel site check (not an x86_64 macOS host)")
        return
    sym = subprocess.run(["nm", "-arch", "x86_64", str(KERNEL)], check=True, capture_output=True, text=True).stdout
    line = next((l for l in sym.splitlines() if l.endswith(" _xcpm_enable_pstate_ctrs")), None)
    if line is None:
        raise SystemExit("FAIL: _xcpm_enable_pstate_ctrs not exported by the installed kernel")
    data = KERNEL.read_bytes()
    base = vm_to_file(data, int(line.split()[0], 16))
    off = find_site(data, base) if base is not None else None
    build = subprocess.run(["sw_vers", "-buildVersion"], capture_output=True, text=True).stdout.strip()
    if off is None:
        raise SystemExit(f"FAIL: XCPM HWP request routine not found exactly once in {build}: the kext would stay inactive (route 3)")
    print(f"PASS: XCPM HWP request routine at _xcpm_enable_pstate_ctrs+0x{off:x} on {build}")


def perf_script_test() -> None:
    script = REPO / "subsystems/cpu-pm/flmh-perf.sh"
    if not script.is_file():
        raise SystemExit(f"FAIL: missing {script}")
    subprocess.run(["bash", "-n", str(script)], check=True)
    print("PASS: flmh-perf.sh syntax check")


def main() -> int:
    math_test()
    perf_script_test()
    kernel_site_test()
    return 0


if __name__ == "__main__":
    sys.exit(main())
