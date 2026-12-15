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

if __package__:
    from ._native import run_native
else:
    from _native import run_native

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


def hot_path_test() -> None:
    base = REPO / "subsystems/cpu-pm/hybridpm"
    code = (base / "FLMHHybridPM.cpp").read_text(encoding="utf-8")
    hot = code[code.index("static uint64_t flmhSetReq("):code.index("// The routine XCPM uses")]
    assert "struct alignas(64) FlmhPerCpu" in code and "static FlmhPerCpu gCpu[kMaxCpu]" in code
    assert "OSIncrementAtomic64" not in hot
    for msr in ("PM_ENABLE", "HWP_REQUEST", "HWP_CAPABILITIES", "HWP_REQUEST_PKG"):
        assert hot.count(f"rdmsr64(MSR_{msr})") == 1, msr
    for fn in ("applyProfile", "sysctlCst"):
        body = code.split(" " + fn, 1)[1].split("\n}", 1)[0]
        assert body.index("cstSet(") < body.index("cstDescribe();"), fn
    for name in ("calls", "rescaled", "skip_nohwp", "skip_pkg", "skip_nothigher", "last_req", "last_cap", "last_pkg_req"):
        oid = code.split(f"SYSCTL_PROC(_debug_flmhpm, OID_AUTO, {name},", 1)[1].split(");", 1)[0]
        assert "CTLTYPE_QUAD" in oid and '"Q"' in oid, name

    # Exercise the actual hook and sysctl reducers. No host MSRs are accessed.
    table = code[code.index("static constexpr int kMaxCpu"):code.index("static uint64_t flmhSetReq(")]
    reducers = code[code.index("template <uint64_t FlmhPerCpu::*Field>"):code.index("SYSCTL_NODE(")]
    src = r"""
#include <assert.h>
#include <stdio.h>
#include "hwp_math.h"
static int current, gOn = 1, gEpp = -1, gHighestSeen;
static bool gHasHwp, gHasHwpPkg;
static uint64_t now, gLastPmEnable, written, msrs[0x775], reads[0x775];
extern "C" int cpu_number() { return current; }
static uint64_t mach_absolute_time() { return ++now; }
static uint64_t rdmsr64(unsigned n) { ++reads[n]; return msrs[n]; }
static void wrmsr64(unsigned n, uint64_t v) { assert(n == 0x774); written = v; }
static uint64_t original(uint64_t v, uint64_t, uint64_t, uint64_t) { return v; }
#define FunctionCast(fn, addr) original
#define SYSCTL_HANDLER_ARGS ()
static uint64_t output;
#define SYSCTL_OUT(req, ptr, len) (output = *(ptr), 0)
static uint64_t readValue(int (*handler)()) { assert(!handler()); return output; }
""" + code[code.index("enum : uint32_t"):code.index("static constexpr uint32_t kPl1")] + table + hot + reducers + r"""
static void run(int c) { current = c; assert(flmhSetReq(42, 0, 0, 0) == 42); }
int main() {
    static_assert(alignof(FlmhPerCpu) == 64 && sizeof(FlmhPerCpu) % 64 == 0);
    run(0);
    assert(!reads[0x770]);
    gHasHwp = true;
    run(0);
    assert(!reads[0x774] && !reads[0x771] && !reads[0x772]);
    msrs[0x770] = 1; msrs[0x771] = 56;
    msrs[0x774] = FLMH_HWP_PKG_CONTROL; msrs[0x772] = 45 << 8;
    run(0);
    assert(!reads[0x772] && !written);
    gHasHwpPkg = true;
    run(0); run(0);
    assert(reads[0x770] == 4 && reads[0x771] == 1 && reads[0x772] == 2 && reads[0x774] == 3);
    assert(written == flmh_hwp_rescale_any(msrs[0x774], msrs[0x772], 56, -1));
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastPkgReq>) == msrs[0x772]);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastReq>) == FLMH_HWP_PKG_CONTROL);
    msrs[0x771] = 36; msrs[0x774] = 45 << 8;
    run(1);
    assert(reads[0x770] == 5 && reads[0x771] == 2 && reads[0x772] == 2);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastCap>) == 36 && !readValue(sysctlCpuLast<&FlmhPerCpu::lastPkgReq>));
    run(0);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastCap>) == 56 && readValue(sysctlCpuLast<&FlmhPerCpu::lastReq>) == msrs[0x774]);
    run(-1); run(kMaxCpu);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::calls>) == 7 && readValue(sysctlCpuSum<&FlmhPerCpu::rescaled>) == 3);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNoHwp>) == 2 && readValue(sysctlCpuSum<&FlmhPerCpu::skipPkg>) == 3);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNotHigher>) == 1 && readValue(sysctlHighest) == 56);
    // Reset a CPU whose HWP capabilities are already cached.
    const auto enables = reads[0x770], requests = reads[0x774];
    msrs[0x770] &= ~1ULL;
    run(0);
    assert(reads[0x770] == enables + 1 && reads[0x774] == requests);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNoHwp>) == 3);
    puts("PASS: per-CPU HWP cache, read counts, fallback, sysctl aggregation and idle table order");
}
"""
    print(run_native("hybridpm_hot", src, "cpp", ["-std=c++17", "-Wall", "-Wextra", "-Werror"],
                     {"hwp_math.h": (base / "hwp_math.h").read_text(encoding="utf-8")}))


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
    hot_path_test()
    perf_script_test()
    kernel_site_test()
    return 0


if __name__ == "__main__":
    sys.exit(main())
