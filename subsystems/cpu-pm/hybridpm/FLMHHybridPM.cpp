// SPDX-License-Identifier: BSD-2-Clause
// FLMHHybridPM: give Meteor Lake P-cores their real turbo under macOS XCPM, and optionally let cores reach C8/C10.
//
// XCPM predates Intel's hybrid CPUs.  It writes IA32_HWP_REQUEST in 100 MHz ratio units, but hybrid P-cores count
// HWP performance in smaller units (80 MHz on Meteor Lake), so the 4.5 GHz turbo of a Core Ultra 5 125H P-core ends
// up at ~3.6 GHz (measured 3.37 GHz single-thread on FLMH, 2026-12-10).  This plugin routes the XCPM routine that
// writes the local CPU's request and, right after Apple's write, rescales it on cores whose own HWP highest
// performance exceeds the requested maximum (see hwp_math.h).  E-cores (100 MHz units) are left alone.
//
// The idea and the XCPM site (_xcpm_enable_pstate_ctrs + 0x1190, a static routine that ends in mov ecx,0x774; wrmsr)
// come from JulioNectar's XE-PM work for Raptor Lake (Hackintosh-XPS13Plus-IrisXe-Tahoe); this is an independent
// implementation.  Unlike that profile it never uses mp_rendezvous (an all-CPU rendezvous under GuC interrupts is
// what panicked this machine with IntelSpeedShiftEPP): every MSR write happens on the CPU XCPM is already running on.
//
// Opt-in: boot-arg -flmhpm.  Options: flmhpmepp=N (0..255, energy-performance preference; default keeps XCPM's),
// flmhpmcst=0|1 (C8/C10 instead of C3 in XCPM's idle table, default 0), -flmhpmoff disables the plugin.
// Live: sysctl debug.flmhpm (on/epp writable as root for A/B without a reboot).
#include <Headers/plugin_start.hpp>
#include <Headers/kern_api.hpp>
#include <Headers/kern_util.hpp>
#include <IOKit/IOLib.h>
#include <kern/thread_call.h>
#include <sys/sysctl.h>
#include "hwp_math.h"

static inline uint64_t rdmsr64(uint32_t m) { uint32_t lo, hi; asm volatile("rdmsr" : "=a"(lo), "=d"(hi) : "c"(m)); return ((uint64_t)hi << 32) | lo; }
static inline void wrmsr64(uint32_t m, uint64_t v) { asm volatile("wrmsr" : : "c"(m), "a"((uint32_t)v), "d"((uint32_t)(v >> 32))); }

enum : uint32_t { MSR_PM_ENABLE = 0x770, MSR_HWP_CAPABILITIES = 0x771, MSR_HWP_REQUEST = 0x774 };

static int gOn = 0;              // debug.flmhpm.on: rescale active (set 20 s after boot, writable for A/B)
static int gEpp = -1;            // debug.flmhpm.epp: -1 keeps XCPM's EPP
static int gRoute = 0;           // 1 routed; 2 symbol missing; 3 site not found; 4 route failed
static int gCst = 0;             // 1 C8/C10 on; 0 stock; 2 table missing; 3 unexpected hints; 4 write failed
static int gCstWant = 0;
static uint64_t gRouteOff = 0;   // offset of the routed site from _xcpm_enable_pstate_ctrs
static SInt64 gRescaled = 0;     // requests rewritten
static int gHighestSeen = 0;     // largest HWP highest performance seen on a rescaled core
static mach_vm_address_t gOrgSetReq = 0, gCstTablePtr = 0;
// diagnostics: how often XCPM's routine runs and why a request was left alone
static bool gHasHwp = false, gHasHwpPkg = false;   // CPUID.06H:EAX bits 7 / 11 (leaf 6 is not spoofed)
static SInt64 gCalls = 0, gSkipNoHwp = 0, gSkipPkg = 0, gSkipNotHigher = 0;
static uint64_t gLastPmEnable = 0, gLastReq = 0, gLastCap = 0, gLastPkgReq = 0;

// CPU 0 investigation (2026-12-10: CPU 0 misses rendezvous and NMIs during stackshots, platform/reports/
// 2026-12-10-cpu0-rendezvous-panics.md).  Per logical CPU, from inside XCPM's own frequent routine (no IPIs):
// MSR_SMI_COUNT (0x34, SMIs this CPU has taken) and the longest gap between two calls on that CPU.  A CPU that
// keeps disappearing into SMM shows a fast-growing SMI count; a long gap on a busy CPU means it was not running
// kernel code for that long.  debug.flmhpm.percpu shows them, writing debug.flmhpm.percpu_reset clears the gaps.
static constexpr int kMaxCpu = 32;
static uint64_t gCpuSmi[kMaxCpu], gCpuLastAbs[kMaxCpu], gCpuMaxGapAbs[kMaxCpu], gCpuMaxGapAt[kMaxCpu];
static uint64_t gCpuCalls[kMaxCpu];
extern "C" int cpu_number(void);
static void percpuNote()
{
    const int c = cpu_number();
    if (c < 0 || c >= kMaxCpu) return;
    const uint64_t now = mach_absolute_time(), last = gCpuLastAbs[c];
    if (last && now > last && now - last > gCpuMaxGapAbs[c]) { gCpuMaxGapAbs[c] = now - last; gCpuMaxGapAt[c] = now; }
    gCpuLastAbs[c] = now;
    gCpuCalls[c]++;
    if ((gCpuCalls[c] & 63) == 1) gCpuSmi[c] = rdmsr64(0x34);   // MSR_SMI_COUNT, sampled (an RDMSR is ~100 ns)
}

static uint64_t flmhSetReq(uint64_t mult, uint64_t a1, uint64_t a2, uint64_t a3)
{
    const uint64_t r = FunctionCast(flmhSetReq, gOrgSetReq)(mult, a1, a2, a3);
    OSIncrementAtomic64(&gCalls);
    percpuNote();
    if (!gHasHwp) { OSIncrementAtomic64(&gSkipNoHwp); return r; }   // no HWP MSRs at all: reading them would #GP
    // XCPM calls this before it enables HWP; the HWP MSRs #GP until IA32_PM_ENABLE bit 0 is set.
    const uint64_t pm = rdmsr64(MSR_PM_ENABLE);
    gLastPmEnable = pm;
    if (!(pm & 1)) { OSIncrementAtomic64(&gSkipNoHwp); return r; }
    {
        const uint64_t v0 = rdmsr64(MSR_HWP_REQUEST), cap0 = rdmsr64(MSR_HWP_CAPABILITIES);
        gLastReq = v0; gLastCap = cap0; if (gHasHwpPkg) gLastPkgReq = rdmsr64(0x772);
        if (v0 & FLMH_HWP_PKG_CONTROL) OSIncrementAtomic64(&gSkipPkg);
        else if ((cap0 & 0xff) <= ((v0 >> 8) & 0xff)) OSIncrementAtomic64(&gSkipNotHigher);
    }
    if (gOn || gEpp >= 0) {
        const uint64_t v = rdmsr64(MSR_HWP_REQUEST);
        const uint32_t highest = (uint32_t)(rdmsr64(MSR_HWP_CAPABILITIES) & 0xff);
        const uint64_t nv = flmh_hwp_rescale_any(v, (v & FLMH_HWP_PKG_CONTROL) && gHasHwpPkg ? rdmsr64(0x772) : 0, gOn ? highest : 0, gEpp);
        if (nv != v) {
            wrmsr64(MSR_HWP_REQUEST, nv);
            OSIncrementAtomic64(&gRescaled);
            if (gOn && (int)highest > gHighestSeen && ((nv >> 8) & 0xff) == highest) gHighestSeen = (int)highest;
        }
    }
    return r;
}

// The routine XCPM uses to write the local CPU's HWP request: push rbp; mov rbp,rsp; push rbx; push rax; mov ebx,edi
// ... and 0x168 bytes in: mov eax,edi; shr edx,0x18; mov ecx,0x774; wrmsr.  Identical at +0x1190 on 25G241 and 25G342;
// other builds are scanned for exactly one such routine before anything is routed.
static const uint8_t kPrologue[] = {0x55, 0x48, 0x89, 0xE5, 0x53, 0x50, 0x89, 0xFB};
static const uint8_t kWrite[] = {0x89, 0xF8, 0xC1, 0xEA, 0x18, 0xB9, 0x74, 0x07, 0x00, 0x00, 0x0F, 0x30};
static constexpr size_t kWriteAt = 0x168, kKnownOff = 0x1190, kScan = 0x4000;

static bool siteAt(const uint8_t *p)
{
    return !memcmp(p, kPrologue, sizeof(kPrologue)) && !memcmp(p + kWriteAt, kWrite, sizeof(kWrite));
}

static mach_vm_address_t findSite(mach_vm_address_t base)
{
    auto *b = reinterpret_cast<const uint8_t *>(base);
    if (siteAt(b + kKnownOff)) { gRouteOff = kKnownOff; return base + kKnownOff; }
    size_t found = 0, at = 0;
    for (size_t i = 0; i + kWriteAt + sizeof(kWrite) < kScan; i++)
        if (siteAt(b + i)) { found++; at = i; }
    if (found != 1) return 0;
    gRouteOff = at;
    return base + at;
}

// XCPM's idle table for the spoofed CPU: 24-byte entries, MWAIT hint at +4, enable at +8.  On the FLMH spoof the
// entries 0/2/6 are expected to be C10 (0x60), C8 (0x40) and C3 (0x10); anything else is left alone.
static int cstSet(bool on)
{
    uint8_t *tab = gCstTablePtr ? *reinterpret_cast<uint8_t **>(gCstTablePtr) : nullptr;
    if (!tab) return 2;
    auto hint = [&](int i) { return *reinterpret_cast<volatile uint32_t *>(tab + i * 24 + 4); };
    auto en = [&](int i) { return reinterpret_cast<volatile uint32_t *>(tab + i * 24 + 8); };
    if (hint(0) != 0x60 || hint(2) != 0x40 || hint(6) != 0x10) return 3;
    const uint32_t want = on ? 1 : 0;
    if (*en(0) == want && *en(2) == want && *en(6) == !want) return on ? 1 : 0;
    if (MachInfo::setKernelWriting(true, KernelPatcher::kernelWriteLock) != KERN_SUCCESS) return 4;
    *en(0) = want; *en(2) = want; *en(6) = !want;
    MachInfo::setKernelWriting(false, KernelPatcher::kernelWriteLock);
    return on ? 1 : 0;
}

static char gCstHints[96];
static void cstDescribe()
{
    uint8_t *tab = gCstTablePtr ? *reinterpret_cast<uint8_t **>(gCstTablePtr) : nullptr;
    if (!tab) { snprintf(gCstHints, sizeof(gCstHints), "no table"); return; }
    size_t n = 0;
    for (int i = 0; i < 8 && n < sizeof(gCstHints); i++) {
        const int w = snprintf(gCstHints + n, sizeof(gCstHints) - n, "%s%x:%u", i ? " " : "",
                               *reinterpret_cast<uint32_t *>(tab + i * 24 + 4), *reinterpret_cast<uint32_t *>(tab + i * 24 + 8));
        if (w <= 0) break;
        n += (size_t)w;
    }
}

static void applyProfile(thread_call_param_t, thread_call_param_t)
{
    cstDescribe();
    if (gCstWant) gCst = cstSet(true);
    if (gOrgSetReq) gOn = 1;   // takes effect at XCPM's next request on each CPU
    SYSLOG("flmhpm", "profile: route %d (+0x%llx), rescale %d, EPP %d, C8/C10 %d, idle table [%s]",
           gRoute, gRouteOff, gOn, gEpp, gCst, gCstHints);
}

static int sysctlCst SYSCTL_HANDLER_ARGS
{
    int v = gCst;
    int err = SYSCTL_OUT(req, &v, sizeof(v));
    if (err || !req->newptr) return err;
    if ((err = SYSCTL_IN(req, &v, sizeof(v)))) return err;
    gCstWant = v != 0;
    gCst = cstSet(gCstWant);
    return gCst >= 2 ? EIO : 0;
}

SYSCTL_NODE(_debug, OID_AUTO, flmhpm, CTLFLAG_RW, 0, "FLMH hybrid P-core HWP rescale");
SYSCTL_INT(_debug_flmhpm, OID_AUTO, on, CTLFLAG_RW, &gOn, 0, "1 = rescale P-core HWP requests (root, live)");
SYSCTL_INT(_debug_flmhpm, OID_AUTO, epp, CTLFLAG_RW, &gEpp, 0, "EPP override 0..255, -1 = XCPM's (root, live)");
SYSCTL_INT(_debug_flmhpm, OID_AUTO, route, CTLFLAG_RD, &gRoute, 0, "1 routed, 2 symbol missing, 3 site not found, 4 route failed");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, route_off, CTLFLAG_RD, &gRouteOff, "routed site offset from _xcpm_enable_pstate_ctrs");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, rescaled, CTLFLAG_RD, &gRescaled, "HWP requests rewritten");
SYSCTL_INT(_debug_flmhpm, OID_AUTO, highest, CTLFLAG_RD, &gHighestSeen, 0, "largest P-core HWP highest applied");
SYSCTL_PROC(_debug_flmhpm, OID_AUTO, cst, CTLTYPE_INT | CTLFLAG_RW, nullptr, 0, sysctlCst, "I", "1 = C8/C10 on (root, live)");
static int gHwpCaps = 0;
SYSCTL_INT(_debug_flmhpm, OID_AUTO, hwp_caps, CTLFLAG_RD, &gHwpCaps, 0, "bit0 HWP, bit1 HWP package request (CPUID 06H)");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, calls, CTLFLAG_RD, &gCalls, "XCPM request routine calls");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, skip_nohwp, CTLFLAG_RD, &gSkipNoHwp, "calls with IA32_PM_ENABLE.HWP = 0");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, skip_pkg, CTLFLAG_RD, &gSkipPkg, "requests under package control (bit 42)");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, skip_nothigher, CTLFLAG_RD, &gSkipNotHigher, "cores whose highest <= requested max (E-cores)");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, last_pm_enable, CTLFLAG_RD, &gLastPmEnable, "MSR 0x770 at the last call");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, last_req, CTLFLAG_RD, &gLastReq, "MSR 0x774 at the last call (after Apple's write)");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, last_cap, CTLFLAG_RD, &gLastCap, "MSR 0x771 at the last call");
SYSCTL_QUAD(_debug_flmhpm, OID_AUTO, last_pkg_req, CTLFLAG_RD, &gLastPkgReq, "MSR 0x772 at the last call");
static int sysctlPercpu SYSCTL_HANDLER_ARGS
{
    char buf[kMaxCpu * 80];
    size_t n = 0;
    const uint64_t now = mach_absolute_time();
    for (int c = 0; c < kMaxCpu && n < sizeof(buf); c++) {
        if (!gCpuCalls[c]) continue;
        uint64_t gapNs = 0, agoNs = 0;
        absolutetime_to_nanoseconds(gCpuMaxGapAbs[c], &gapNs);
        if (gCpuMaxGapAt[c] && now > gCpuMaxGapAt[c]) absolutetime_to_nanoseconds(now - gCpuMaxGapAt[c], &agoNs);
        const int w = snprintf(buf + n, sizeof(buf) - n, "cpu%d smi=%llu calls=%llu maxgap_ms=%llu (%llu s ago)\n", c,
                               gCpuSmi[c], gCpuCalls[c], gapNs / 1000000ULL, agoNs / 1000000000ULL);
        if (w <= 0) break;
        n += (size_t)w;
    }
    if (n >= sizeof(buf)) n = sizeof(buf) - 1;
    buf[n] = 0;
    return SYSCTL_OUT(req, buf, n + 1);
}
static int sysctlPercpuReset SYSCTL_HANDLER_ARGS
{
    int v = 0;
    int err = SYSCTL_OUT(req, &v, sizeof(v));
    if (err || !req->newptr) return err;
    if ((err = SYSCTL_IN(req, &v, sizeof(v)))) return err;
    for (int c = 0; c < kMaxCpu; c++) { gCpuMaxGapAbs[c] = 0; gCpuMaxGapAt[c] = 0; }
    return 0;
}
SYSCTL_PROC(_debug_flmhpm, OID_AUTO, percpu, CTLTYPE_STRING | CTLFLAG_RD, nullptr, 0, sysctlPercpu, "A",
            "per CPU: SMI count, XCPM calls, longest gap between calls");
SYSCTL_PROC(_debug_flmhpm, OID_AUTO, percpu_reset, CTLTYPE_INT | CTLFLAG_RW, nullptr, 0, sysctlPercpuReset, "I",
            "write anything to clear the per-CPU longest gaps (root)");
SYSCTL_STRING(_debug_flmhpm, OID_AUTO, idle_table, CTLFLAG_RD, gCstHints, sizeof(gCstHints), "XCPM idle table hint:enable");

static void onPatcherLoad(void *, KernelPatcher &patcher)
{
    uint32_t a, b, c, d;
    asm volatile("cpuid" : "=a"(a), "=b"(b), "=c"(c), "=d"(d) : "a"(6), "c"(0));
    gHasHwp = (a >> 7) & 1; gHasHwpPkg = (a >> 11) & 1;
    gHwpCaps = (gHasHwp ? 1 : 0) | (gHasHwpPkg ? 2 : 0);
    gCstTablePtr = patcher.solveSymbol(KernelPatcher::KernelID, "_xcpm_cstate_table");
    patcher.clearError();
    const mach_vm_address_t base = patcher.solveSymbol(KernelPatcher::KernelID, "_xcpm_enable_pstate_ctrs");
    patcher.clearError();
    if (!base) gRoute = 2;
    else if (const mach_vm_address_t site = findSite(base)) {
        // the site is a static routine with no symbol, so routeMultiple (symbol based) cannot name it
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        gOrgSetReq = patcher.routeFunction(site, reinterpret_cast<mach_vm_address_t>(flmhSetReq), true);
#pragma clang diagnostic pop
        if (patcher.getError() != KernelPatcher::Error::NoError) { gOrgSetReq = 0; patcher.clearError(); }
        gRoute = gOrgSetReq ? 1 : 4;
    } else gRoute = 3;

    sysctl_register_oid(&sysctl__debug_flmhpm);
    sysctl_register_oid(&sysctl__debug_flmhpm_on);
    sysctl_register_oid(&sysctl__debug_flmhpm_epp);
    sysctl_register_oid(&sysctl__debug_flmhpm_route);
    sysctl_register_oid(&sysctl__debug_flmhpm_route_off);
    sysctl_register_oid(&sysctl__debug_flmhpm_rescaled);
    sysctl_register_oid(&sysctl__debug_flmhpm_highest);
    sysctl_register_oid(&sysctl__debug_flmhpm_cst);
    sysctl_register_oid(&sysctl__debug_flmhpm_idle_table);
    sysctl_register_oid(&sysctl__debug_flmhpm_hwp_caps);
    sysctl_register_oid(&sysctl__debug_flmhpm_calls);
    sysctl_register_oid(&sysctl__debug_flmhpm_percpu);
    sysctl_register_oid(&sysctl__debug_flmhpm_percpu_reset);
    sysctl_register_oid(&sysctl__debug_flmhpm_skip_nohwp);
    sysctl_register_oid(&sysctl__debug_flmhpm_skip_pkg);
    sysctl_register_oid(&sysctl__debug_flmhpm_skip_nothigher);
    sysctl_register_oid(&sysctl__debug_flmhpm_last_pm_enable);
    sysctl_register_oid(&sysctl__debug_flmhpm_last_req);
    sysctl_register_oid(&sysctl__debug_flmhpm_last_cap);
    sysctl_register_oid(&sysctl__debug_flmhpm_last_pkg_req);

    uint64_t dl = 0;
    if (thread_call_t t = thread_call_allocate(applyProfile, nullptr)) {
        clock_interval_to_deadline(20, kSecondScale, &dl);
        thread_call_enter_delayed(t, dl);
    }
    SYSLOG("flmhpm", "route %d (+0x%llx), HWP %d pkg %d, idle table %s; profile in 20 s", gRoute, gRouteOff, gHasHwp, gHasHwpPkg,
           gCstTablePtr ? "found" : "missing");
}

static void pluginStart()
{
    if (!checkKernelArgument("-flmhpm")) { SYSLOG("flmhpm", "inactive (add -flmhpm)"); return; }
    int v = -1;
    if (PE_parse_boot_argn("flmhpmepp", &v, sizeof(v)) && v >= 0 && v <= 255) gEpp = v;
    v = 0;
    if (PE_parse_boot_argn("flmhpmcst", &v, sizeof(v))) gCstWant = v != 0;
    lilu.onPatcherLoadForce(onPatcherLoad);
}

static const char *bootargOff[] = {"-flmhpmoff"};
static const char *bootargDebug[] = {"-flmhpmdbg"};
static const char *bootargBeta[] = {"-flmhpmbeta"};

PluginConfiguration ADDPR(config) {
    xStringify(PRODUCT_NAME),
    parseModuleVersion(xStringify(MODULE_VERSION)),
    LiluAPI::AllowNormal,
    bootargOff, arrsize(bootargOff),
    bootargDebug, arrsize(bootargDebug),
    bootargBeta, arrsize(bootargBeta),
    KernelVersion::Tahoe, KernelVersion::Tahoe,
    pluginStart
};

// The kernel (and OpenCore's injector) only take a kext with a _kmod_info symbol; Xcode generates it, this build does not.
extern "C" kern_return_t FLMHHybridPM_kern_start(kmod_info_t *, void *);
extern "C" kern_return_t FLMHHybridPM_kern_stop(kmod_info_t *, void *);
extern "C" { KMOD_EXPLICIT_DECL(com.flmh.FLMHHybridPM, "0.1.0", FLMHHybridPM_kern_start, FLMHHybridPM_kern_stop) }
