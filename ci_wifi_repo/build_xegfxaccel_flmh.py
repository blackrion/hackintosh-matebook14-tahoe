#!/usr/bin/env python3
"""
Build XeGfxAccel.kext 0.9.7-flmh-xgdr for HUAWEI MateBook 14 2024 (FLMH-XX-PCB, 8086:7D55, macOS 26 Tahoe).

Reproduces our verified live XeGfxAccel 0.9.6 stack (WTLIntelGfx v0.0.48 972d75a3 + samwu07/xeflip
wtl-worktree/xeflip/gpufb/wsmark/backlight, compiled without -DNM_TAHOE to match our verified 900-symbol
Tahoe 26.7.3 AuxKC ABI), adds Fromnowon 0013 (IOAccelXeGfxDRMClient sel=20/21 xgDrmOpen/xgDrmClose with
per-client minor cleanup on clientClose/free) for App Sandbox / Chromium gpu.sb hardware Metal acceleration,
and adds ArrowWhatever 0036 (XGDR sel=13 per-CB numbered surface marks, 64-entry queue, snapshot-bounded
nvSurfWaitReady) to eliminate overlapping-CB timeouts and unpainted late frames while preserving sel=1.
"""
from pathlib import Path
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import tarfile
import urllib.request

from _ci_lib import (
    codesign_bundle,
    find_sdk,
    git_shallow_clone,
    macho_uuid,
    nm_undef_symbols,
    run,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_xegfxaccel"
WTL_DIR = WORK / "WTLIntelGfx"
SAMWU_DIR = WORK / "samwu07"
OGKM_DIR = WORK / "open-gpu-615.78.08"
OUTROOT = WORK / "out"
DIST = ROOT / "dist"
BASELINE_JSON = ROOT / "baseline_xegfxaccel_symbols.json"

VER = "0.9.7"
BUNDLE_ID = "org.watchthelight.XeGfxAccel"
WTL_V048_REV = "972d75a30c1bc95c6b68987190072840de1d6b02"
SAMWU_REV = "d7e7ec7dea8ce13d08e03e760c397a3461e6952c"
OGKM_TAG = "615.78.08"
OGKM_URL = f"https://github.com/NVIDIA/open-gpu-kernel-modules/archive/refs/tags/{OGKM_TAG}.tar.gz"

REQUIRED_STRINGS = [
    b"xeflip: frame #",
    b"xegfxaccel_gpufb",
    b"per mille of the PWM period",
    b"nvaccel_surface_gpu_ready_late",
    b"nvaccel_surface_gpu_seq_marks",
    b"xgDrmIoctl",
    b"xgDrmOpen",
    b"xgDrmClose",
    b"xgSurfTicket",
]

# Superclass virtual calls (IOUserClient::initWithTask/free) under -fapple-kext
# emit a reference to IOUserClient's vtable. Verified exported in live Tahoe
# /System/Library/Kernels/kernel and imported by Apple's HighPointIOP/RR kexts.
ALLOWED_NEW_KERNEL_KPI_SYMBOLS = {
    "__ZTV12IOUserClient",
}


def patch_sandbox_xgdr_accel(accel_cpp: Path):
    """Port Fromnowon 0013 to IOAccelXeGfxDRMClient: sel=20 (xgDrmOpen), sel=21 (xgDrmClose), clientClose/free cleanup."""
    txt = accel_cpp.read_text(encoding="utf-8")
    old = (
        "class IOAccelXeGfxDRMClient : public IOUserClient {\n"
        "    OSDeclareDefaultStructors(IOAccelXeGfxDRMClient)\n"
        "public:\n"
        "    IOReturn clientClose() APPLE_KEXT_OVERRIDE { terminate(); return kIOReturnSuccess; }\n"
        "    IOReturn externalMethod(uint32_t sel, IOExternalMethodArguments *a, IOExternalMethodDispatch *,\n"
        "                            OSObject *, void *) APPLE_KEXT_OVERRIDE {\n"
        "        static IOService *res;\n"
        "        if (sel == 1) return nvXeWsMark(a);   // <wsmark>\n"
    )
    new = (
        "class IOAccelXeGfxDRMClient : public IOUserClient {\n"
        "    OSDeclareDefaultStructors(IOAccelXeGfxDRMClient)\n"
        "    IOLock *fDrmLock = nullptr;\n"
        "    IOService *fRes = nullptr;\n"
        "    int fDrmMinors[32];\n"
        "    int fDrmOwnerPid = 0;\n"
        "    task_t fOwningTask = nullptr;\n"
        "    bool ensureDrmInit() {\n"
        "        if (!fDrmLock) {\n"
        "            fDrmLock = IOLockAlloc();\n"
        "            if (!fDrmLock) return false;\n"
        "            for (int i = 0; i < 32; i++) fDrmMinors[i] = -1;\n"
        "            fDrmOwnerPid = 0;\n"
        "            fRes = nullptr;\n"
        "        }\n"
        "        return true;\n"
        "    }\n"
        "    void dropRemoteDrmMinors() {\n"
        "        if (!fDrmLock) return;\n"
        "        int toClose[32];\n"
        "        int n = 0;\n"
        "        int owner = 0;\n"
        "        IOService *res = nullptr;\n"
        "        IOLockLock(fDrmLock);\n"
        "        owner = fDrmOwnerPid;\n"
        "        res = fRes;\n"
        "        if (res) res->retain();\n"
        "        for (int i = 0; i < 32; i++) {\n"
        "            if (fDrmMinors[i] >= 0) {\n"
        "                toClose[n++] = fDrmMinors[i];\n"
        "                fDrmMinors[i] = -1;\n"
        "            }\n"
        "        }\n"
        "        IOLockUnlock(fDrmLock);\n"
        "        if (!n || !res || owner <= 0) {\n"
        "            if (res) res->release();\n"
        "            return;\n"
        "        }\n"
        "        const OSSymbol *fn = OSSymbol::withCStringNoCopy(\"xgDrmClose\");\n"
        "        for (int i = 0; i < n; i++) {\n"
        "            int err = 0;\n"
        "            res->callPlatformFunction(fn, false, (void *)(uintptr_t)toClose[i], (void *)(uintptr_t)owner, &err, nullptr);\n"
        "        }\n"
        "        if (fn) fn->release();\n"
        "        res->release();\n"
        "    }\n"
        "public:\n"
        "    bool initWithTask(task_t owningTask, void *securityToken, UInt32 type) APPLE_KEXT_OVERRIDE {\n"
        "        if (!IOUserClient::initWithTask(owningTask, securityToken, type)) return false;\n"
        "        if (!ensureDrmInit()) return false;\n"
        "        fDrmOwnerPid = proc_selfpid();\n"
        "        fOwningTask = owningTask;\n"
        "        return true;\n"
        "    }\n"
        "    bool start(IOService *provider) APPLE_KEXT_OVERRIDE {\n"
        "        if (!IOUserClient::start(provider)) return false;\n"
        "        return ensureDrmInit();\n"
        "    }\n"
        "    void free() APPLE_KEXT_OVERRIDE {\n"
        "        dropRemoteDrmMinors();\n"
        "        if (fRes) { fRes->release(); fRes = nullptr; }\n"
        "        if (fDrmLock) { IOLockFree(fDrmLock); fDrmLock = nullptr; }\n"
        "        IOUserClient::free();\n"
        "    }\n"
        "    IOReturn clientClose() APPLE_KEXT_OVERRIDE { dropRemoteDrmMinors(); terminate(); return kIOReturnSuccess; }\n"
        "    IOReturn externalMethod(uint32_t sel, IOExternalMethodArguments *a, IOExternalMethodDispatch *,\n"
        "                            OSObject *, void *) APPLE_KEXT_OVERRIDE {\n"
        "        static IOService *res;\n"
        "        if (sel == 20) {\n"
        "            if (a->scalarInputCount != 0 || a->scalarOutputCount != 2) return kIOReturnBadArgument;\n"
        "            if (!fDrmLock) return kIOReturnNotReady;\n"
        "            if (!res) { OSDictionary *m = IOService::serviceMatching(\"XeGfxResident\"); if (m) { res = waitForMatchingService(m, 1000ULL * 1000 * 1000); m->release(); } }\n"
        "            if (!res) return kIOReturnNotAttached;\n"
        "            int minor = -1, err = EIO;\n"
        "            const OSSymbol *fn = OSSymbol::withCStringNoCopy(\"xgDrmOpen\");\n"
        "            IOReturn r = res->callPlatformFunction(fn, false, &minor, &err, nullptr, nullptr);\n"
        "            if (fn) fn->release();\n"
        "            if (r == kIOReturnSuccess && err == 0 && minor >= 0) {\n"
        "                int slot = -1;\n"
        "                int caller = proc_selfpid();\n"
        "                IOLockLock(fDrmLock);\n"
        "                if (!fRes) { fRes = res; fRes->retain(); }\n"
        "                if (fDrmOwnerPid <= 0) fDrmOwnerPid = caller;\n"
        "                for (int i = 0; i < 32; i++) {\n"
        "                    if (fDrmMinors[i] < 0) { fDrmMinors[i] = minor; slot = i; break; }\n"
        "                }\n"
        "                IOLockUnlock(fDrmLock);\n"
        "                if (slot < 0) {\n"
        "                    int cerr = 0;\n"
        "                    const OSSymbol *cfn = OSSymbol::withCStringNoCopy(\"xgDrmClose\");\n"
        "                    res->callPlatformFunction(cfn, false, (void *)(uintptr_t)minor, (void *)(uintptr_t)caller, &cerr, nullptr);\n"
        "                    if (cfn) cfn->release();\n"
        "                    err = EMFILE;\n"
        "                    minor = -1;\n"
        "                }\n"
        "            }\n"
        "            a->scalarOutput[0] = (uint64_t)err;\n"
        "            a->scalarOutput[1] = (minor >= 0) ? (uint64_t)minor : ~0ULL;\n"
        "            return r;\n"
        "        }\n"
        "        if (sel == 21) {\n"
        "            if (a->scalarInputCount != 1 || a->scalarOutputCount != 1) return kIOReturnBadArgument;\n"
        "            if (!fDrmLock) return kIOReturnNotReady;\n"
        "            if (!res) { OSDictionary *m = IOService::serviceMatching(\"XeGfxResident\"); if (m) { res = waitForMatchingService(m, 1000ULL * 1000 * 1000); m->release(); } }\n"
        "            if (!res) return kIOReturnNotAttached;\n"
        "            int minor = (int)a->scalarInput[0];\n"
        "            bool owned = false;\n"
        "            int owner = proc_selfpid();\n"
        "            IOLockLock(fDrmLock);\n"
        "            for (int i = 0; i < 32; i++) {\n"
        "                if (fDrmMinors[i] == minor) { fDrmMinors[i] = -1; owned = true; break; }\n"
        "            }\n"
        "            if (fDrmOwnerPid > 0) owner = fDrmOwnerPid;\n"
        "            IOLockUnlock(fDrmLock);\n"
        "            if (!owned || owner <= 0) { a->scalarOutput[0] = (uint64_t)EBADF; return kIOReturnSuccess; }\n"
        "            int err = EIO;\n"
        "            const OSSymbol *fn = OSSymbol::withCStringNoCopy(\"xgDrmClose\");\n"
        "            IOReturn r = res->callPlatformFunction(fn, false, (void *)(uintptr_t)minor, (void *)(uintptr_t)owner, &err, nullptr);\n"
        "            if (fn) fn->release();\n"
        "            a->scalarOutput[0] = (uint64_t)err;\n"
        "            return r;\n"
        "        }\n"
        "        if (sel == 1) return nvXeWsMark(a);   // <wsmark>\n"
    )
    assert old in txt, f"Expected IOAccelXeGfxDRMClient block not found in {accel_cpp}"
    accel_cpp.write_text(txt.replace(old, new, 1), encoding="utf-8")
    print("Applied Fromnowon 0013 IOAccelXeGfxDRMClient sel=20/21 sandbox XGDR hooks.", flush=True)


def patch_numbered_marks_accel(accel_cpp: Path):
    """Port ArrowWhatever 0036 per-CB numbered surface marks (XGDR sel=13, 64-slot queue) onto XeGfxAccel."""
    txt = accel_cpp.read_text(encoding="utf-8")

    old_fwd = "static IOReturn nvXeWsMark(IOExternalMethodArguments *a);   // <wsmark> selector 1 below\n"
    new_fwd = (
        old_fwd
        + "static IOReturn nvXeWsMarkSeq(IOExternalMethodArguments *a);   // <seqmark> selector 13 below\n"
    )
    assert old_fwd in txt, f"Expected nvXeWsMark forward decl not found in {accel_cpp}"
    txt = txt.replace(old_fwd, new_fwd, 1)

    old_sel = "        if (sel == 1) return nvXeWsMark(a);   // <wsmark>\n"
    new_sel = (
        old_sel
        + "        if (sel == 13) return nvXeWsMarkSeq(a);   // <seqmark>\n"
    )
    assert old_sel in txt, f"Expected sel==1 dispatch not found in {accel_cpp}"
    txt = txt.replace(old_sel, new_sel, 1)

    old_tbl = (
        "static const unsigned kSurfGpuWaitMs = 100;   // a GPU that has not finished a composite in 100 ms is hung; flip anyway\n"
        "struct NVSurfPending { unsigned int id; unsigned int seq; };\n"
        "static NVSurfPending gSurfPend[32];\n"
        "static unsigned int gSurfPendSeq;\n"
        "static IOLock *gSurfPendLock;\n"
        "static IOLock *nvSurfLock()\n"
        "{\n"
        "    if (!gSurfPendLock) { IOLock *l = IOLockAlloc(); if (l && !OSCompareAndSwapPtr(nullptr, l, (void *volatile *)&gSurfPendLock)) IOLockFree(l); }\n"
        "    return gSurfPendLock;\n"
        "}\n"
        "static void nvSurfMark(unsigned int id, bool pending)\n"
        "{\n"
        "    IOLock *l = nvSurfLock();\n"
        "    if (!l || !id) return;\n"
        "    IOLockLock(l);\n"
        "    unsigned slot = 32, oldest = 0;\n"
        "    for (unsigned i = 0; i < 32; i++) {\n"
        "        if (gSurfPend[i].id == id) { slot = i; break; }\n"
        "        if (slot == 32 && !gSurfPend[i].id) slot = i;\n"
        "        if (gSurfPend[i].seq < gSurfPend[oldest].seq) oldest = i;\n"
        "    }\n"
        "    bool late = false;\n"
        "    if (pending) {\n"
        "        if (slot == 32) slot = oldest;   // 32 surfaces in flight at once is not a compositor; the oldest mark goes\n"
        "        gSurfPend[slot].id = id; gSurfPend[slot].seq = ++gSurfPendSeq;\n"
        "    } else if (slot < 32 && gSurfPend[slot].id == id) {\n"
        "        gSurfPend[slot].id = 0;\n"
        "        IOLockWakeup(l, gSurfPend, false);\n"
        "    } else late = true;   // <wsmark> ready for a surface not pending: its timeout cleared it first (or a second ready)\n"
        "    IOLockUnlock(l);\n"
        "    OSAddAtomic64(1, &gCntSurfMarks);\n"
        "    OSAddAtomic64(1, pending ? &gCntSurfPend : late ? &gCntSurfReadyLate : &gCntSurfReady);\n"
        "    if (late && gSurfLateLogged < 16) { gSurfLateLogged++; ALOG(\"surface marks: ready for surface %#x, which was not pending (after its timeout?) [%u/16]\", id, gSurfLateLogged); }\n"
        "}\n"
        "static bool nvSurfWaitReady(unsigned int id)\n"
        "{\n"
        "    IOLock *l = gSurfPendLock;\n"
        "    if (!l || !id || !gSurfGpuOn) return true;   // switched off: marks left from before never hold a swap\n"
        "    uint64_t start = mach_absolute_time(), deadline = 0;\n"
        "    clock_interval_to_deadline(kSurfGpuWaitMs, kMillisecondScale, &deadline);\n"
        "    bool waited = false, ready = true;\n"
        "    IOLockLock(l);\n"
        "    for (;;) {\n"
        "        unsigned i = 0;\n"
        "        while (i < 32 && gSurfPend[i].id != id) i++;\n"
        "        if (i == 32) break;\n"
        "        if (mach_absolute_time() >= deadline) { gSurfPend[i].id = 0; ready = false; nvSurfToNote(id); break; }\n"
        "        waited = true;\n"
        "        IOLockSleepDeadline(l, gSurfPend, deadline, THREAD_UNINT);\n"
        "    }\n"
        "    IOLockUnlock(l);\n"
        "    if (waited) {\n"
        "        uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time() - start, &ns);\n"
        "        if ((int)(ns / 1000) > gSurfWaitMaxUs) gSurfWaitMaxUs = (int)(ns / 1000);\n"
        "        OSAddAtomic64(1, ready ? &gCntSurfWaits : &gCntSurfTimeouts);\n"
        "    }\n"
        "    if (!ready && gSurfToLogged < 32) {\n"
        "        gSurfToLogged++;\n"
        "        ALOG(\"surface marks: no ready mark for surface %#x in %u ms, swapped anyway (pending %lld, ready %lld, late %lld) [%u/32]\",\n"
        "             id, kSurfGpuWaitMs, (long long)gCntSurfPend, (long long)gCntSurfReady, (long long)gCntSurfReadyLate, gSurfToLogged);\n"
        "    }\n"
        "    return ready;\n"
        "}\n"
    )
    new_tbl = (
        "static const unsigned kSurfGpuWaitMs = 100;   // a GPU that has not finished a composite in 100 ms is hung; flip anyway\n"
        "#define NV_SURF_PEND 64\n"
        "struct NVSurfPending { unsigned int id; unsigned int seq; };\n"
        "static NVSurfPending gSurfPend[NV_SURF_PEND];\n"
        "static unsigned int gSurfPendSeq;\n"
        "static volatile unsigned int gSurfPendSeqNow;\n"
        "static SInt64 gCntSurfSeqMarks;\n"
        "static IOLock *gSurfPendLock;\n"
        "static IOLock *nvSurfLock()\n"
        "{\n"
        "    if (!gSurfPendLock) { IOLock *l = IOLockAlloc(); if (l && !OSCompareAndSwapPtr(nullptr, l, (void *volatile *)&gSurfPendLock)) IOLockFree(l); }\n"
        "    return gSurfPendLock;\n"
        "}\n"
        "static inline bool nvSurfSeqLe(unsigned int a, unsigned int b) { return (int)(a - b) <= 0; }\n"
        "static unsigned int nvSurfMarkSeq(unsigned int id, bool pending, unsigned int seq)\n"
        "{\n"
        "    IOLock *l = nvSurfLock();\n"
        "    if (!l || !id) return 0;\n"
        "    unsigned int got = 0;\n"
        "    bool late = false, woke = false;\n"
        "    IOLockLock(l);\n"
        "    if (pending) {\n"
        "        unsigned slot = NV_SURF_PEND, oldest = 0;\n"
        "        for (unsigned i = 0; i < NV_SURF_PEND; i++) {\n"
        "            if (slot == NV_SURF_PEND && !gSurfPend[i].id) slot = i;\n"
        "            if (nvSurfSeqLe(gSurfPend[i].seq, gSurfPend[oldest].seq)) oldest = i;\n"
        "        }\n"
        "        if (slot == NV_SURF_PEND) { slot = oldest; woke = true; }\n"
        "        got = ++gSurfPendSeq;\n"
        "        if (!got) got = ++gSurfPendSeq;\n"
        "        gSurfPend[slot].id = id; gSurfPend[slot].seq = got;\n"
        "        __atomic_store_n(&gSurfPendSeqNow, got, __ATOMIC_RELEASE);\n"
        "    } else {\n"
        "        for (unsigned i = 0; i < NV_SURF_PEND; i++) {\n"
        "            if (gSurfPend[i].id == id && (!seq || gSurfPend[i].seq == seq)) {\n"
        "                gSurfPend[i].id = 0;\n"
        "                woke = true;\n"
        "            }\n"
        "        }\n"
        "        if (!woke) late = true;\n"
        "    }\n"
        "    if (woke) IOLockWakeup(l, gSurfPend, false);\n"
        "    IOLockUnlock(l);\n"
        "    OSAddAtomic64(1, &gCntSurfMarks);\n"
        "    OSAddAtomic64(1, pending ? &gCntSurfPend : late ? &gCntSurfReadyLate : &gCntSurfReady);\n"
        "    if (late && gSurfLateLogged < 16) { gSurfLateLogged++; ALOG(\"surface marks: ready for surface %#x (seq %u), which was not pending (after its timeout?) [%u/16]\", id, seq, gSurfLateLogged); }\n"
        "    return got;\n"
        "}\n"
        "static void nvSurfMark(unsigned int id, bool pending)\n"
        "{\n"
        "    if (pending) {\n"
        "        IOLock *l = nvSurfLock();\n"
        "        if (!l || !id) return;\n"
        "        bool have = false;\n"
        "        IOLockLock(l);\n"
        "        for (unsigned i = 0; i < NV_SURF_PEND && !have; i++) have = (gSurfPend[i].id == id);\n"
        "        IOLockUnlock(l);\n"
        "        if (have) { OSAddAtomic64(1, &gCntSurfMarks); OSAddAtomic64(1, &gCntSurfPend); return; }\n"
        "    }\n"
        "    (void)nvSurfMarkSeq(id, pending, 0);\n"
        "}\n"
        "static bool nvSurfWaitReadyEx(unsigned int id, unsigned int timeoutMs, unsigned int maxSeq, bool boundSeq)\n"
        "{\n"
        "    IOLock *l = gSurfPendLock;\n"
        "    if (!l || !id || !gSurfGpuOn) return true;   // switched off: marks left from before never hold a swap\n"
        "    uint64_t start = mach_absolute_time(), deadline = 0;\n"
        "    clock_interval_to_deadline(timeoutMs ? timeoutMs : 1, kMillisecondScale, &deadline);\n"
        "    bool waited = false, ready = true;\n"
        "    IOLockLock(l);\n"
        "    for (;;) {\n"
        "        unsigned i = 0;\n"
        "        while (i < NV_SURF_PEND && !(gSurfPend[i].id == id && (!boundSeq || nvSurfSeqLe(gSurfPend[i].seq, maxSeq)))) i++;\n"
        "        if (i == NV_SURF_PEND) break;\n"
        "        if (mach_absolute_time() >= deadline) {\n"
        "            for (unsigned j = 0; j < NV_SURF_PEND; j++)\n"
        "                if (gSurfPend[j].id == id && (!boundSeq || nvSurfSeqLe(gSurfPend[j].seq, maxSeq))) gSurfPend[j].id = 0;\n"
        "            ready = false; nvSurfToNote(id); break;\n"
        "        }\n"
        "        waited = true;\n"
        "        IOLockSleepDeadline(l, gSurfPend, deadline, THREAD_UNINT);\n"
        "    }\n"
        "    IOLockUnlock(l);\n"
        "    if (waited) {\n"
        "        uint64_t ns = 0; absolutetime_to_nanoseconds(mach_absolute_time() - start, &ns);\n"
        "        if ((int)(ns / 1000) > gSurfWaitMaxUs) gSurfWaitMaxUs = (int)(ns / 1000);\n"
        "        OSAddAtomic64(1, ready ? &gCntSurfWaits : &gCntSurfTimeouts);\n"
        "    }\n"
        "    if (!ready && gSurfToLogged < 32) {\n"
        "        gSurfToLogged++;\n"
        "        ALOG(\"surface marks: no ready mark for surface %#x in %u ms, swapped anyway (pending %lld, ready %lld, late %lld) [%u/32]\",\n"
        "             id, timeoutMs, (long long)gCntSurfPend, (long long)gCntSurfReady, (long long)gCntSurfReadyLate, gSurfToLogged);\n"
        "    }\n"
        "    return ready;\n"
        "}\n"
        "static bool nvSurfWaitReady(unsigned int id)\n"
        "{\n"
        "    const unsigned int snapSeq = __atomic_load_n(&gSurfPendSeqNow, __ATOMIC_ACQUIRE);\n"
        "    return nvSurfWaitReadyEx(id, kSurfGpuWaitMs, snapSeq, snapSeq != 0);\n"
        "}\n"
    )
    assert old_tbl in txt, f"Expected gSurfPend/nvSurfMark/nvSurfWaitReady block not found in {accel_cpp}"
    txt = txt.replace(old_tbl, new_tbl, 1)

    old_sys_decl = (
        "NVACCEL_CNT(nvaccel_surface_gpu_ready_late, gCntSurfReadyLate, \"ready marks for a surface no longer pending (after its timeout)\");\n"
    )
    new_sys_decl = (
        old_sys_decl
        + "NVACCEL_CNT(nvaccel_surface_gpu_seq_marks, gCntSurfSeqMarks, \"numbered per-CB marks received on XGDR selector 13\");\n"
    )
    assert old_sys_decl in txt, f"Expected nvaccel_surface_gpu_ready_late sysctl decl not found in {accel_cpp}"
    txt = txt.replace(old_sys_decl, new_sys_decl, 1)

    old_sys_reg = (
        "    sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_ready_late); sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_timeout_ids);\n"
    )
    new_sys_reg = (
        old_sys_reg
        + "    sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_seq_marks);\n"
    )
    assert old_sys_reg in txt, f"Expected sysctl_register_oid for ready_late not found in {accel_cpp}"
    txt = txt.replace(old_sys_reg, new_sys_reg, 1)

    old_wsmark = (
        "static IOReturn nvXeWsMark(IOExternalMethodArguments *a)\n"
        "{\n"
        "    if (a->scalarInputCount != 2 || a->scalarOutputCount != 1) return kIOReturnBadArgument;\n"
        "    struct NVRMSurfShareEsc e; bzero(&e, sizeof e);\n"
        "    e.version = NVRM_SURFSHARE_VERSION;\n"
        "    e.surfaceID = (unsigned int)a->scalarInput[0];\n"
        "    e.plane = NVRM_SS_PLANE_GPU_MARK | (a->scalarInput[1] ? 1u : 0u);\n"
        "    a->scalarOutput[0] = nvSurfGpuEscape(&e);\n"
        "    return kIOReturnSuccess;\n"
        "}\n"
    )
    new_wsmark = (
        old_wsmark
        + "// <seqmark> ArrowWhatever 0036: XGDR selector 13 per-CB numbered surface marks.\n"
        "// Inputs: (surfaceID, op [1=pending, 0=ready], flags, seq). Outputs: (status [0=ok], out_seq).\n"
        "static IOReturn nvXeWsMarkSeq(IOExternalMethodArguments *a)\n"
        "{\n"
        "    if (a->scalarInputCount != 4 || a->scalarOutputCount != 2) return kIOReturnBadArgument;\n"
        "    if (!gSurfGpuOn) return kIOReturnUnsupported;\n"
        "    char nm[32] = { 0 };\n"
        "    proc_selfname(nm, sizeof nm);\n"
        "    if (strcmp(nm, \"WindowServer\")) return kIOReturnNotPermitted;\n"
        "    const unsigned int id = (unsigned int)a->scalarInput[0];\n"
        "    const unsigned int op = (unsigned int)a->scalarInput[1];\n"
        "    unsigned int outSeq = 0;\n"
        "    if (id) {\n"
        "        if (op == 1) { outSeq = nvSurfMarkSeq(id, true, 0); OSAddAtomic64(1, &gCntSurfSeqMarks); }\n"
        "        else if (op == 0) { (void)nvSurfMarkSeq(id, false, (unsigned int)a->scalarInput[3]); }\n"
        "    }\n"
        "    a->scalarOutput[0] = 0;\n"
        "    a->scalarOutput[1] = outSeq;\n"
        "    return kIOReturnSuccess;\n"
        "}\n"
    )
    assert old_wsmark in txt, f"Expected nvXeWsMark definition not found in {accel_cpp}"
    txt = txt.replace(old_wsmark, new_wsmark, 1)

    accel_cpp.write_text(txt, encoding="utf-8")
    print("Applied ArrowWhatever 0036 XGDR sel=13 per-CB numbered surface marks to XeGfxAccel.", flush=True)


def patch_surf_ticket_accel(accel_cpp: Path):
    """Port ArrowWhatever 0029 + Fromnowon 0022: XGDR sel=11 task-scoped IOSurface ticket handoff (nvXeSurfTicket)."""
    txt = accel_cpp.read_text(encoding="utf-8")

    old_fwd = "static IOReturn nvXeWsMarkSeq(IOExternalMethodArguments *a);   // <seqmark> selector 13 below\n"
    new_fwd = (
        old_fwd
        + "static IOReturn nvXeSurfTicket(unsigned int id, uint64_t *ticket, uint64_t *size, IOService *res, task_t task);   // <surfticket> selector 11 below\n"
    )
    assert old_fwd in txt, f"Expected nvXeWsMarkSeq forward decl not found in {accel_cpp}"
    txt = txt.replace(old_fwd, new_fwd, 1)

    old_sel = "        if (sel == 13) return nvXeWsMarkSeq(a);   // <seqmark>\n"
    new_sel = (
        old_sel
        + "        if (sel == 11) {   // <surfticket> ArrowWhatever 0029 + Fromnowon 0022 (task-scoped client IOSurface ticket)\n"
        + "            if (a->scalarInputCount != 1 || a->scalarOutputCount != 2) return kIOReturnBadArgument;\n"
        + "            if (!res) { OSDictionary *m = IOService::serviceMatching(\"XeGfxResident\"); if (m) { res = waitForMatchingService(m, 1000ULL * 1000 * 1000); m->release(); } }\n"
        + "            if (!res) return kIOReturnNotAttached;\n"
        + "            return nvXeSurfTicket((unsigned int)a->scalarInput[0], &a->scalarOutput[0], &a->scalarOutput[1], res, fOwningTask);\n"
        + "        }\n"
    )
    assert old_sel in txt, f"Expected sel==13 dispatch not found in {accel_cpp}"
    txt = txt.replace(old_sel, new_sel, 1)

    old_tail = (
        "    a->scalarOutput[0] = 0;\n"
        "    a->scalarOutput[1] = outSeq;\n"
        "    return kIOReturnSuccess;\n"
        "}\n"
    )
    new_tail = (
        old_tail
        + "// <surfticket> ArrowWhatever 0029 + Fromnowon 0022: selector 11 -- look up caller task's IOSurface and hand its\n"
        + "// existing IOMemoryDescriptor to XeGfx core ('xgSurfTicket'), avoiding IOMemoryDescriptor::withAddressRange() leaks.\n"
        + "static IOReturn nvXeSurfTicket(unsigned int id, uint64_t *ticket, uint64_t *size, IOService *res, task_t task)\n"
        + "{\n"
        + "    if (!id || !ticket || !size || !res || !task) return kIOReturnBadArgument;\n"
        + "    if (!gNVSVRoot) {\n"
        + "        OSDictionary *m = IOService::serviceMatching(\"IOSurfaceRoot\");\n"
        + "        if (m) { gNVSVRoot = IOService::waitForMatchingService(m, 5ULL * 1000 * 1000 * 1000); m->release(); }\n"
        + "    }\n"
        + "    if (!gNVSVRoot) return kIOReturnNotReady;\n"
        + "    void *surf = _ZN13IOSurfaceRoot13lookupSurfaceEjP4task(gNVSVRoot, id, task);\n"
        + "    if (!surf) return kIOReturnNotFound;\n"
        + "    void *md = _ZNK9IOSurface19getMemoryDescriptorEv(surf);\n"
        + "    unsigned int t = 0;\n"
        + "    unsigned long long sz = 0;\n"
        + "    IOReturn rc = kIOReturnNotFound;\n"
        + "    if (md) {\n"
        + "        const OSSymbol *fn = OSSymbol::withCStringNoCopy(\"xgSurfTicket\");\n"
        + "        if (fn) {\n"
        + "            rc = res->callPlatformFunction(fn, false, md, (void *)task, &t, &sz);\n"
        + "            fn->release();\n"
        + "        } else {\n"
        + "            rc = kIOReturnNoMemory;\n"
        + "        }\n"
        + "    }\n"
        + "    ((OSObject *)surf)->release();\n"
        + "    if (rc != kIOReturnSuccess) return rc;\n"
        + "    *ticket = (uint64_t)t;\n"
        + "    *size = (uint64_t)sz;\n"
        + "    return kIOReturnSuccess;\n"
        + "}\n"
    )
    assert old_tail in txt, f"Expected nvXeWsMarkSeq tail not found in {accel_cpp}"
    txt = txt.replace(old_tail, new_tail, 1)

    accel_cpp.write_text(txt, encoding="utf-8")
    print("Applied ArrowWhatever 0029 + Fromnowon 0022 XGDR sel=11 nvXeSurfTicket to XeGfxAccel.", flush=True)


def fetch_ogkm(dst: Path):
    tgz = WORK / f"ogkm-{OGKM_TAG}.tar.gz"
    req = urllib.request.Request(OGKM_URL, headers={"User-Agent": "flmh-xegfxaccel-ci"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        tgz.write_bytes(resp.read())
    with tarfile.open(tgz, "r:gz") as tf:
        tf.extractall(WORK)
    extracted = WORK / f"open-gpu-kernel-modules-{OGKM_TAG}"
    assert (extracted / "src" / "nvidia" / "generated").is_dir(), f"Missing generated headers in {extracted}"
    if dst.exists():
        shutil.rmtree(dst)
    extracted.rename(dst)
    tgz.unlink()
    print(f"Unpacked NVIDIA open-gpu-kernel-modules {OGKM_TAG} -> {dst}", flush=True)


def main():
    baseline = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    wtl_sha = git_shallow_clone(WTL_DIR, "https://github.com/watchthelight-labs/WTLIntelGfx.git", WTL_V048_REV)
    samwu_sha = git_shallow_clone(SAMWU_DIR, "https://github.com/samwu07/xegfx-thinkbook14plus-mtl.git", SAMWU_REV)
    fetch_ogkm(OGKM_DIR)

    xeflip_dir = SAMWU_DIR / "metal-stack" / "xeflip"
    # 1. Apply only XeGfxAccel hunks from samwu07 wtl-worktree.patch (adds xegfxaccel_gpufb + nvXeIsFirmwareDisplay)
    run(
        [
            "git",
            "-C",
            str(WTL_DIR),
            "apply",
            "--include=kexts/XeGfxAccel/*",
            str(xeflip_dir / "wtl-worktree.patch"),
        ]
    )

    # 2. Prepare patched XeGfxAccel working tree matching samwu07 7-xeflip.sh
    stage = WORK / "XeGfxAccel-stage"
    shutil.copytree(WTL_DIR / "kexts" / "XeGfxAccel", stage / "XeGfxAccel")
    for pname in ("xeflip.patch", "gpufb.patch", "wsmark.patch", "backlight.patch"):
        run(["patch", "--batch", "-N", "-p1", "-i", str(xeflip_dir / pname)], cwd=stage)
    for helper in ("xeflip_core.h", "xeflip_glue.inc"):
        shutil.copy2(xeflip_dir / helper, stage / "XeGfxAccel" / "accel" / helper)

    accel_cpp = stage / "XeGfxAccel" / "accel" / "nvrm-accel.cpp"
    body = accel_cpp.read_text(encoding="utf-8")
    lines = body.splitlines()
    assert sum(1 for ln in lines if "<xeflip>" in ln) == 5, f"Unexpected <xeflip> line count"
    assert sum(1 for ln in lines if "XEFLIP_TRY" in ln) == 3, f"Unexpected XEFLIP_TRY line count"
    assert sum(1 for ln in lines if "nvXeHasPanel" in ln) == 3, f"Unexpected nvXeHasPanel line count"
    assert sum(1 for ln in lines if "nvXeWsMark" in ln) == 3, f"Unexpected nvXeWsMark line count"

    # 3. Apply Fromnowon 0013 sandbox XGDR sel=20/21 + ArrowWhatever 0036 sel=13 numbered marks + 0029/0022 sel=11 ticket
    patch_sandbox_xgdr_accel(accel_cpp)
    patch_numbered_marks_accel(accel_cpp)
    patch_surf_ticket_accel(accel_cpp)

    # 4. Build without -DNM_TAHOE (matches verified Tahoe 26.7.3 live 0.9.6 900-symbol ABI)
    build_sh_orig = (WTL_DIR / "build" / "build_xegfxaccel.sh").read_text(encoding="utf-8")
    build_sh_mod = (
        build_sh_orig.replace(" -DNM_TAHOE", "")
        .replace('SRC="$REPO/kexts/XeGfxAccel"', f'SRC="{stage / "XeGfxAccel"}"')
        .replace('out="$OUTROOT/$name/26"', 'out="$OUTROOT/$name/xeflip"')
        .replace("printf '26  '", "printf 'xeflip  '")
    )
    assert "-DNM_TAHOE" not in build_sh_mod, "Failed to strip -DNM_TAHOE"
    build_script = WTL_DIR / "build" / "build_xegfxaccel_flmh.sh"
    build_script.write_text(build_sh_mod, encoding="utf-8")

    sdk = find_sdk()
    env = os.environ.copy()
    env.update(SDKROOT=str(sdk), OGKM=str(OGKM_DIR), OUTROOT=str(OUTROOT))
    run(["bash", str(build_script)], env=env)

    kext_dir = OUTROOT / "XeGfxAccel" / "xeflip" / "XeGfxAccel.kext"
    binary = kext_dir / "Contents" / "MacOS" / "XeGfxAccel"
    plist_path = kext_dir / "Contents" / "Info.plist"
    assert binary.is_file(), f"Missing built binary: {binary}"
    assert plist_path.is_file(), f"Missing Info.plist: {plist_path}"

    info = plistlib.loads(plist_path.read_bytes())
    info["CFBundleVersion"] = VER
    info["CFBundleShortVersionString"] = VER
    plist_path.write_bytes(plistlib.dumps(info))

    codesign_bundle(kext_dir)

    archs = subprocess.check_output(["lipo", "-archs", str(binary)], text=True).strip()
    assert archs == "x86_64", f"Expected x86_64 XeGfxAccel binary, got {archs!r}"

    bin_bytes = binary.read_bytes()
    missing = [s.decode("utf-8") for s in REQUIRED_STRINGS if s not in bin_bytes]
    assert not missing, f"Built XeGfxAccel missing required strings: {missing}"

    undef = nm_undef_symbols(binary)
    base_undef = set(baseline["accel_undefined_symbols"])
    allowed_new = sorted((set(undef) - base_undef) & ALLOWED_NEW_KERNEL_KPI_SYMBOLS)
    extra_undef = sorted(set(undef) - base_undef - ALLOWED_NEW_KERNEL_KPI_SYMBOLS)

    zip_sha = zip_and_sha256(kext_dir, DIST / f"XeGfxAccel-{VER}-flmh-xgdr.zip", sequester=True)
    write_report(
        DIST / "XEGFXACCEL-REPORT.json",
        {
            "bundle_id": BUNDLE_ID,
            "version": VER,
            "wtl_v048_sha": wtl_sha,
            "samwu07_sha": samwu_sha,
            "ogkm_tag": OGKM_TAG,
            "sdk_used": str(sdk),
            "toolchain": toolchain_info(sdk),
            "binary_size": len(bin_bytes),
            "binary_uuid": macho_uuid(binary),
            "binary_sha256": hashlib.sha256(bin_bytes).hexdigest(),
            "zip_sha256": zip_sha,
            "undefined_symbol_count": len(undef),
            "baseline_undefined_count": len(base_undef),
            "allowed_new_kpi_symbols": allowed_new,
            "extra_undefined_symbols": extra_undef,
            "required_strings_verified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
        },
        banner="=== XEGFXACCEL-REPORT.json ===",
    )
    assert not extra_undef, f"ABI gate failed: unexpected undefined symbols: {extra_undef}"


if __name__ == "__main__":
    main()
