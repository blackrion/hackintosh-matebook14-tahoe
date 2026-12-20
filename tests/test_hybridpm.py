#!/usr/bin/env python3
"""Offline tests for FLMHHybridPM: HWP rescale arithmetic (host build of hwp_math.h) and, on the live machine, that
the XCPM routine the kext routes exists byte for byte in the installed kernel."""
from __future__ import annotations

import pathlib
import platform
import struct
import subprocess

from _native import run_native, WARN
from _paths import REPO
BASE = REPO / "subsystems/cpu-pm/hybridpm"
KERNEL = pathlib.Path("/System/Library/Kernels/kernel")
PROLOGUE = bytes([0x55, 0x48, 0x89, 0xE5, 0x53, 0x50, 0x89, 0xFB])
WRITE = bytes([0x89, 0xF8, 0xC1, 0xEA, 0x18, 0xB9, 0x74, 0x07, 0x00, 0x00, 0x0F, 0x30])
WRITE_AT, KNOWN_OFF, SCAN = 0x168, 0x1190, 0x4000

def math_test() -> None:
    print(run_native("hybridpm_math", (BASE / "test_hwp_math.c").read_text(), "c", ["-std=c11", *WARN],
                     {"hwp_math.h": (BASE / "hwp_math.h").read_text(), "smc_math.h": (BASE / "smc_math.h").read_text()}))

def hot_path_test() -> None:
    code = (BASE / "FLMHHybridPM.cpp").read_text(encoding="utf-8")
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
static int current, gOn = 1, gEpp = -1, gEppBat = -1, gAcOnline = 1, gHighestSeen; static uint32_t gTurboMax = 45; static bool gHasHwp, gHasHwpPkg;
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
    static_assert(alignof(FlmhPerCpu) == 64 && sizeof(FlmhPerCpu) % 64 == 0); run(0); assert(!reads[0x770]);
    gHasHwp = true; run(0); assert(!reads[0x774] && !reads[0x771] && !reads[0x772]);
    msrs[0x770] = 1; msrs[0x771] = 56; msrs[0x774] = FLMH_HWP_PKG_CONTROL; msrs[0x772] = 45 << 8;
    run(0); assert(!reads[0x772] && !written); gHasHwpPkg = true;
    run(0); run(0); assert(reads[0x770] == 4 && reads[0x771] == 1 && reads[0x772] == 2 && reads[0x774] == 3);
    assert(written == flmh_hwp_rescale_scaled(msrs[0x774], msrs[0x772], 56, 45, 1, -1, -1));
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastPkgReq>) == msrs[0x772]);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastReq>) == FLMH_HWP_PKG_CONTROL);
    msrs[0x771] = 36; msrs[0x774] = 45 << 8; run(1);
    assert(reads[0x770] == 5 && reads[0x771] == 2 && reads[0x772] == 2);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastCap>) == 36 && !readValue(sysctlCpuLast<&FlmhPerCpu::lastPkgReq>));
    run(0);
    assert(readValue(sysctlCpuLast<&FlmhPerCpu::lastCap>) == 56 && readValue(sysctlCpuLast<&FlmhPerCpu::lastReq>) == msrs[0x774]);
    run(-1); run(kMaxCpu);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::calls>) == 7 && readValue(sysctlCpuSum<&FlmhPerCpu::rescaled>) == 3);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNoHwp>) == 2 && readValue(sysctlCpuSum<&FlmhPerCpu::skipPkg>) == 3);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNotHigher>) == 1 && readValue(sysctlHighest) == 56);
    // Reset a CPU whose HWP capabilities are already cached.
    const auto enables = reads[0x770], requests = reads[0x774]; msrs[0x770] &= ~1ULL; run(0);
    assert(reads[0x770] == enables + 1 && reads[0x774] == requests);
    assert(readValue(sysctlCpuSum<&FlmhPerCpu::skipNoHwp>) == 3);
    puts("PASS: per-CPU HWP cache, read counts, fallback, sysctl aggregation and idle table order");
}
"""
    print(run_native("hybridpm_hot", src, "cpp", ["-std=c++17", *WARN],
                     {"hwp_math.h": (BASE / "hwp_math.h").read_text(encoding="utf-8")}))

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

def builder_and_pl1_rmw_test() -> None:
    import json
    build_sh = (BASE / "build.sh").read_text(encoding="utf-8")
    subprocess.run(["bash", "-n", str(BASE / "build.sh")], check=True)
    assert "codesign -f -s -" in build_sh and "|| true" not in build_sh.split("codesign", 1)[1].splitlines()[0], "build.sh must fail closed on codesign error"
    cpp = (BASE / "FLMHHybridPM.cpp").read_text(encoding="utf-8")
    pl1_body = cpp.split("static int msrPl1Apply(", 1)[1].split("\n}", 1)[0]
    assert "flmh_rapl_restore_pl1(" in pl1_body and "wrmsr64(MSR_PKG_POWER_LIMIT, gBiosPl1Msr)" not in pl1_body
    manifest = json.loads((REPO / "platform/manifest.json").read_text(encoding="utf-8"))
    entry = manifest["components"]["active_builders"]["flmh_hybrid_pm"]
    assert entry["script"] == "subsystems/cpu-pm/hybridpm/build.sh"
    assert "mackernelsdk_hybridpm" in entry.get("upstreams", [])
    print("PASS: FLMHHybridPM manifest registration, codesign fail-closed and PL1 RMW restore")

def smc_sensors_test() -> None:
    import json
    math = r'''
#include <assert.h>
#include <stdio.h>
#include "smc_math.h"
int main(void) {
    int valid = 0;
    assert(flmh_smc_gt_temp(0, 100, &valid) == 0 && !valid);
    assert(flmh_smc_gt_temp(0x80A00000u, 100, &valid) == 68 && valid);
    assert(flmh_smc_gt_temp(0x80FF0000u, 100, &valid) == 0 && valid);
    assert(flmh_smc_rapl_delta(0, 0xffffffffu) == 1);
    assert(flmh_smc_rapl_mw(1000, 10, 1000000000ULL) == 977);
    assert(flmh_smc_rapl_mw(1, 0, 1000000000ULL) == 0);
    assert(flmh_smc_rapl_mw(1, 10, 49999999ULL) == 0);
    assert(flmh_smc_rapl_mw(1, 10, 15000000001ULL) == 0);
    assert(flmh_smc_rapl_mw(0xffffffffu, 1, 50000000ULL) == 250000);
    assert(flmh_smc_sp78(200) == 32512 && flmh_smc_sp96(1000) == 64);
    assert(flmh_smc_fpe2(5500) == 22000 && flmh_smc_flt_mw(1000) == 0x3f800000u);
    assert(flmh_smc_flt_u32(0) == 0u && flmh_smc_flt_u32(1) == 0x3f800000u);
    assert(flmh_smc_flt_u32(4260) == 0x45852000u && flmh_smc_flt_u32(5500) == 0x45abe000u);
    assert(flmh_smc_flt_u32(99999) == flmh_smc_flt_u32(16383));
    puts("PASS: SMC temperature, RAPL, fixed-point, fan and IEEE float boundaries");
}
'''
    print(run_native("hybridpm_smc_math", math, "c", ["-std=c11", *WARN],
                     {"smc_math.h": (BASE / "smc_math.h").read_text(encoding="utf-8")}))
    cpp = (BASE / "FLMHSmcSensors.cpp").read_text(encoding="utf-8")
    plist_text = subprocess.check_output(["plutil", "-convert", "json", "-o", "-", str(BASE / "Info.plist")], text=True)
    plist = json.loads(plist_text)
    assert "com.flmh.FLMHSmcSensors" in plist["IOKitPersonalities"]
    assert plist["IOKitPersonalities"]["com.flmh.FLMHSmcSensors"]["IOResourceMatch"] == "ACPI"
    assert plist["OSBundleLibraries"]["as.vit9696.VirtualSMC"] == "1.0.0"
    assert plist["OSBundleLibraries"]["com.apple.iokit.IOPCIFamily"] == "1.0.0"
    assert "withPhysicalAddress" in cpp and "withAddressRange" not in cpp
    assert "mp_rendezvous" not in cpp and "readAccess()" in cpp
    assert all(token in cpp for token in ("kPollIdle", "kPollArmed", "kPollSleeping", "kPollStopped"))
    assert "gPollState" in cpp and "gSleeping" not in cpp and "gPollArmed" not in cpp
    assert cpp.count("thread_call_cancel_wait") >= 2
    assert "gLastActiveSeq" in cpp and "gLastActiveNs" in cpp and "gLastFanNs" in cpp
    assert "now - gLastActiveNs < 5000000000ULL" in cpp
    assert "now - gLastFanNs >= 2000000000ULL" in cpp
    assert "gVsmcSubmitted ? 1 : 0" in cpp and "(unsigned long long)s.mchbar" in cpp
    # Wait-free snapshot (no seqlock spin under IOSimpleLock) and permanent VirtualSMC lifecycle.
    assert "for (;;)" not in cpp and "gSnapSeq" not in cpp
    assert "this->retain();" in cpp and "thread_call_free(" not in cpp
    assert "thread_call_allocate_with_options(" in cpp and "THREAD_CALL_OPTIONS_ONCE" in cpp
    read_body = cpp.split("SMC_RESULT readAccess()", 1)[1].split("};", 1)[0]
    assert "evaluateObject" not in read_body and "IOSleep" not in read_body and "IOLock" not in read_body
    import re
    registered_keys = re.findall(r'addKey\("([A-Za-z0-9]{4})"', cpp)
    assert len(registered_keys) == len(set(registered_keys)), f"duplicate SMC keys: {registered_keys}"
    for key in ("TCGC", "TG0D", "TG0P", "TGDD", "PCPG", "PCGC", "PCGM", "PC0G", "PG0R", "TC0D", "TC0E", "TC0F", "TC0P", "PCPC", "PC0C", "PC0R", "PCAM", "PCPT", "PCPR", "PCTR", "FNum", "F0Ac", "F1Ac", "F0ID", "F1ID"):
        assert key in registered_keys, key
    assert 'addKey("F0Ac", SmcKeyTypeFloat, 5, 4)' in cpp and 'addKey("TGDD", SmcKeyTypeSp78, 0, 2)' in cpp
    print("PASS: VirtualSMC personality, physical mapping, wait-free cache and nonblocking readAccess guards")

if __name__ == "__main__":
    math_test()
    smc_sensors_test()
    hot_path_test()
    perf_script_test()
    builder_and_pl1_rmw_test()
    kernel_site_test()
