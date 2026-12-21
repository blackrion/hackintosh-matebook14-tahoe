#!/usr/bin/env python3
"""Check topic order, routed paths and kernel contracts without upstream checkouts."""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from _paths import REPO
from _native import run_native, headers, ARC

import slice_index
import stack_build as stack
import upstream_canary as canary

CPP_FLAGS = ["-std=c++17", "-Wall", "-Werror"]
SLICES = Path("subsystems/display-kms/patches/slices")
ROUTES = {
    "kms_core": (stack.CORE_INCLUDES, [1, 2, 3, 4, 5, 14, 15, 16, 25, 28, 32, 37, 42, 43, 44, 47, 49, 54]),
    "kms_drm": (stack.DRM_INCLUDES, [3]),
    "kms_plugin": (stack.PLUGIN_INCLUDES, [1, 6, 7, 8, 9, 10, 11, 12, 13, 17, 18, 19, 20, 21, 22, 23, 24, 26, 27, 29, 30, 31, 33, 34, 35, 36, 38, 39, 40, 41, 45, 46, 47, 48, 50, 51, 52, 53, 55, 56]),
}

def additions(name, directory=SLICES, markers="+"):
    lines = (REPO / directory / name).read_text().splitlines()
    return "\n".join(l[1:] for l in lines if l and l[0] in markers and not l.startswith("+++ "))

def patched(name):
    return additions(name, markers="+ ")

def section(code, start, end):
    i = code.index(start)
    return code[i:code.index(end, i)]

class PatchSlices(unittest.TestCase):
    def test_descriptor_refill_policy(self):
        code = patched("51-xemtl-adaptive-descriptor-batches.patch")
        policy = section(code, "#define NVMTL_DESC_BATCH_MAX", "static VkDescriptorSet nvmtl_snapshot_set_m")
        self.assertEqual(code.count("nvmtl_desc_batch(c->nsets)"), 2)
        for proc, override, expected in (
            ("app", "", "8,8,16,16,32,32,64,64"),
            ("WindowServer", "", "64,64,64,64,64,64,64,64"),
            ("WindowServer", "13", "13,13,13,13,13,13,13,13"),
            ("app", "99", "64,64,64,64,64,64,64,64"),
        ):
            src = headers("assert.h stdlib.h string.h") + f"""
#define getprogname() "{proc}"
#define getenv(key) "{override}"
""" + policy + """
int main(void) {
    const unsigned used[] = {0,7,8,23,24,55,56,2000};
    const unsigned expected[] = {""" + expected + """};
    for (unsigned i = 0; i < sizeof used / sizeof used[0]; ++i)
        assert(nvmtl_desc_batch(used[i]) == expected[i]);
}
"""
            run_native("desc_refill", src, "c", ["-std=gnu11", "-Wall", "-Werror"])

    def test_vt_xpc_registration_guards(self):
        code = patched("08-xemtl-safety-video-qos.patch")
        for role, opposite in (("dec", "Encoder"), ("enc", "Decoder")):
            with self.subTest(role=role):
                body = section(code, f"static void xemtl_intelxe_{role}_register(void)",
                               f'if (getenv("XEMTL_NO_VIDEO{role.upper()}"))')
                self.assertIn('if (!me || !strcmp(me, "WindowServer") || '
                              f'!strcmp(me, "VT{opposite}XPCService")) return;', body)

    def test_mps_presubmit_and_heap_aliasing(self):
        code = patched("48-xemtl-mps-correctness-and-qos.patch")
        self.assertIn("nvmtl_managed_snapshot(&dirty) || nvmtl_zero_flush() || nvmtl_managed_flush(dirty)", code)
        self.assertIn("nvmtl_qos_take(&g_utility, 16, 240)", code)
        barrier = section(code, "void nvmtl_vk_cmd_barrier_c2c", "VkMemoryBarrier mb")
        self.assertIn("nvmtl_vk_vendor() == 0x8086", barrier)
        self.assertIn("nvmtl_vk_cmd_barrier(c);", barrier)
        self.assertIn("ici->flags |= VK_IMAGE_CREATE_ALIAS_BIT;", code)

    def test_late_frame_floor_expires(self):
        code = patched("14-kernel-flip-timeout.patch")
        streak = section(code, "static int gIopXeBoostStreak", "struct NVXeFlipMapping")
        wait = section(code, "const uint64_t tm = mach_absolute_time();", "const SInt64 spent =")
        wait = wait[:wait.rindex("if (status == kSurfTimeout)")]
        # Fill only the unchanged gaps between slice 14 hunks from nvrm-accel.cpp.
        # Both timer registration and callbacks run through the driver functions.
        state = section(code, "static int gXeBoostFloor;", "static volatile unsigned int gSurfLateId")
        expire = section(code, "        int now = 0;", "    if (!gXeBoostCall)")
        late = section(code, "    uint64_t hold = 0;", "static bool nvAccelXeFlipArm(")
        log_end = late.index("\n", late.index('ALOG("iop: late frame')) + 1
        src = r"""
#include <stdint.h>
#include <assert.h>
using IOLock = bool; using thread_call_t = void (*)(void *, void *); using SInt64 = int64_t;
static IOLock locked; static uint64_t tick, armed; static int mhz = 350, raises, restores;
static SInt64 gCntXeBoosts; enum { kIOReturnSuccess = 0, gIopXeBoostUs = 5800 };
#define ALOG(...) ((void)0)
#define OSAddAtomic64(n,p) (*(p) += (n))
static IOLock *IOLockAlloc() { return &locked; }
static void IOLockFree(IOLock *) { assert(false); }
static bool OSCompareAndSwapPtr(void *old, void *value, void *volatile *slot) {
    if (*slot != old) return false;
    *slot = value; return true;
}
static void IOLockLock(IOLock *l) { assert(l && !*l); *l = true; }
static void IOLockUnlock(IOLock *l) { assert(l && *l); *l = false; }
static thread_call_t thread_call_allocate(thread_call_t fn, void *) { return fn; }
static void thread_call_enter_delayed(thread_call_t fn, uint64_t deadline) {
    assert(locked && fn && !armed && deadline > tick); armed = deadline;
}
static uint64_t mach_absolute_time() { return tick; }
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *out) { *out = ns / 1000000; }
static SInt64 nvIopUsBetween(uint64_t a, uint64_t b) { return (SInt64)((b - a) * 1000ull); }
static int nvAccelResidentCall(const char *, void *want, int *actual, int *max, void *) {
    assert(locked);
    if (want) {
        mhz = (intptr_t)want;
        if (mhz == 2200) ++raises;
        else { assert(mhz == 350); ++restores; }
    }
    if (max) *max = 2200;
    *actual = mhz; return 0;
}
""" + state + section(code, "static int gIopXeBoostHoldMs", "static int gIopXeMarkMs") + r"""
static void nvXeBoostExpire(void *, void *) {
    if (!gXeBoostLock) return;
    IOLockLock(gXeBoostLock);
    if (gXeBoostFloor && mach_absolute_time() < gXeBoostUntil) {
        thread_call_enter_delayed(gXeBoostCall, gXeBoostUntil); IOLockUnlock(gXeBoostLock); return;
    }
    if (gXeBoostFloor) {
""" + expire + r"""
static void nvXeBoostLate(void) {
    if (gIopXeBoostUs <= 0) return;
    if (!gXeBoostLock) {
        IOLock *l = IOLockAlloc();
        if (l && !OSCompareAndSwapPtr(nullptr, l, (void *volatile *)&gXeBoostLock)) IOLockFree(l);
        if (!gXeBoostLock) return;
    }
    if (!gXeBoostCall) gXeBoostCall = thread_call_allocate(nvXeBoostExpire, nullptr);
    if (!gXeBoostCall) return;
""" + late[:log_end] + r"""
                                gIopXeBoostHoldMs);
                thread_call_enter_delayed(gXeBoostCall, gXeBoostUntil);
            }
        }
""" + late[log_end:] + streak + r"""
enum NVSurfResult { kSurfReady, kSurfTimeout, kSurfFailed }; static SInt64 gCntXeLate;
static NVSurfResult result;
static NVSurfResult nvSurfWaitReadyEx(unsigned, unsigned us, bool, uint64_t) {
    assert(us == 5800); return result;
}
struct FakeSurf { unsigned getSurfaceID() const { return 1; } }; static FakeSurf fakeSurf;
static void frame(NVSurfResult next) {
    result = next; FakeSurf *s = &fakeSurf; unsigned gXeArmSeq = 1;
""" + wait + r"""
}
static void fire(uint64_t when) {
    assert(!locked && armed && armed <= when && tick <= when); tick = when; armed = 0;
    assert(gXeBoostCall == nvXeBoostExpire); gXeBoostCall(nullptr, nullptr); assert(!locked);
}
static void advance(uint64_t ms) {
    assert(!locked && ms >= tick);
    while (armed && armed <= ms) fire(armed);
    tick = ms;
}
static void capped_run(uint64_t start, uint64_t delay, int hold) {
    const int before = raises;
    const uint64_t cap = start + 15000, restored = cap + delay, previousCooldown = gXeBoostCooldownTil;
    gIopXeBoostHoldMs = hold;
    for (uint64_t t = start; t < cap; t += 10) {
        advance(t); nvXeBoostLate(); assert(!locked && raises == before+1 && mhz == 2200);
        assert(gXeBoostSince == start && gXeBoostUntil == (t+hold < cap ? t+hold : cap));
        assert(gXeBoostCapped == (t+hold >= cap)); assert(gXeBoostCooldownTil == previousCooldown);
    }
    advance(cap-1); assert(armed == cap && gXeBoostCapped && mhz == 2200);
    for (tick = cap; tick < restored; ++tick) {
        nvXeBoostLate(); assert(!locked && armed == cap && gXeBoostUntil == cap && gXeBoostCapped);
        assert(mhz == 2200 && raises == before+1 && restores == before);
        assert(gXeBoostCooldownTil == previousCooldown);
    }
    fire(restored); assert(mhz == 350 && !gXeBoostFloor && !gXeBoostCapped && restores == before+1);
    assert(gXeBoostCooldownTil == restored+250);
    for (uint64_t t = restored; t < restored+250; ++t) {
        advance(t); nvXeBoostLate(); assert(!locked && !armed && mhz == 350 && raises == before+1);
    }
    gIopXeBoostHoldMs = 250; advance(restored+250); nvXeBoostLate();
    assert(mhz == 2200 && raises == before+2 && armed == restored+500); advance(restored+500);
    assert(mhz == 350 && restores == raises && gXeBoostCooldownTil == restored+250);
}
int main() {
    // 1. Solitary 10 Hz idle ticks (100 ms gap >= 25 ms) never trigger boost.
    for (uint64_t t = 1000; t <= 1500; t += 100) {
        advance(t); frame(kSurfTimeout); assert(!raises && mhz == 350);
    }
    // 2. Active animation cadence (< 25 ms gap) boosts immediately on 1 slow frame.
    advance(1516); frame(kSurfTimeout); assert(raises == 1 && mhz == 2200);
    // 3. Fast 120 Hz frames (< 5.8 ms) keep boost alive for 5 s with zero sawtooth drop.
    for (uint64_t t = 1524; t <= 6500; t += 8) {
        advance(t); frame(kSurfReady); assert(mhz == 2200 && raises == 1 && restores == 0);
    }
    // 4. Going idle expires and restores base clock after hold_ms (250 ms).
    advance(6749); assert(mhz == 2200); advance(6750); assert(mhz == 350 && restores == 1 && !gXeBoostFloor);
    // 5. Runaway continuous boost hits 15 s cap + 250 ms cooldown.
    capped_run(10000, 0, 250); capped_run(30000, 50, 250); capped_run(50000, 350, 250);
    capped_run(70000, 350, 60000);
}
"""
        run_native("late_floor", src, "cpp", CPP_FLAGS)

    def test_ccs_demote_window_recovery(self):
        code = patched("13-xemtl-surface-lifetime.patch")
        demote = section(code, "    if (wasCcs && nvmtl_vk_ccs_on()) {", "    nvmtl_vk_po_detach(sid);")
        src = r"""
#include <assert.h>
#include <stdint.h>
#define BOOL bool
#define YES true
#define NO false
#define CLOCK_UPTIME_RAW 0
static uint64_t now_ns = 1000000000ull;
static uint64_t clock_gettime_nsec_np(int) { return now_ns; }
static int nvmtl_vk_ccs_on(void) { return 1; }
static int diag22 = 0;
extern "C" void nvmtl_po_diag_inc(unsigned idx) { if (idx == 22) ++diag22; }
struct Tex {
    uint8_t _ccsDemotes = 0; uint16_t _ccsDefer = 0; BOOL _ccsTried = YES;
    uint64_t _ccsRetryAfter = 0, _ccsLastDemoteNs = 0;
};
static void on_demote(Tex *r, BOOL wasCcs) {
""" + demote + r"""
}
static bool can_promote(Tex *r) {
    return !r->_ccsTried && (!r->_ccsRetryAfter || clock_gettime_nsec_np(CLOCK_UPTIME_RAW) >= r->_ccsRetryAfter);
}
int main() {
    Tex t;
    // 1. Occasional screenshots spaced 35 s apart never permanently kill CCS.
    for (int i = 0; i < 10; ++i) {
        t._ccsTried = YES; on_demote(&t, YES); assert(can_promote(&t));
        assert(t._ccsRetryAfter == 0); now_ns += 35000000000ull;
    }
    // 2. Rapid thrash (>= 5 demotes within 30 s) enters 30 s cooldown, then recovers.
    t = Tex{};
    for (int i = 0; i < 4; ++i) {
        now_ns += 1000000000ull; on_demote(&t, YES); assert(can_promote(&t));
    }
    now_ns += 1000000000ull; on_demote(&t, YES); assert(!can_promote(&t));
    assert(t._ccsRetryAfter == now_ns + 30000000000ull); now_ns += 29000000000ull; assert(!can_promote(&t));
    now_ns += 1000000000ull; assert(can_promote(&t)); assert(diag22 == 15);
    return 0;
}
"""
        run_native("ccs_demote_window", src, "cpp", CPP_FLAGS)

    def test_sleep_gate_and_flip_cache(self):
        code = patched("14-kernel-flip-timeout.patch")
        state = section(code, "static unsigned int gXeFlipSlots", "static IOSurface *gXeFlipFront")
        gate = section(code, "IOService *resident = nvAccelResident();", "if (!gDispMmio")
        mapping = section(code, "const uint32_t sid = s->getSurfaceID();", "if (useAtomic)")
        live = section(code, "static inline bool nvXeSurfLive", "static inline void nvXeSurfWrite")
        latch = section(code, "if (!atomicArmed)", "nvXeScanoutNote")
        # Supply IOKit, one physical page and display registers. Exercise the
        # ordinary arm path including its real wait, timeout and pin retirement.
        src = headers("assert.h stdint.h string.h") + r"""
using SInt64 = int64_t; using IOReturn = int;
enum { kIOReturnSuccess, kIOReturnUnsupported, kIOReturnBusy, kIOReturnNoSpace };
constexpr int kIODirectionNone = 0;
#define OSAddAtomic64(n,p) (*(p) += (n))
static bool locked; static int kicks; using IOLock = bool;
IOLock *IOLockAlloc() { return &locked; }
void IOLockFree(IOLock *) { assert(false); }
void IOLockLock(IOLock *l) { assert(!*l); *l = true; }
void IOLockUnlock(IOLock *l) { assert(*l); *l = false; }
struct OSObject {
    int refs = 0;
    void retain() { ++refs; }
    void release() { assert(refs > 0); --refs; }
};
struct IOMemoryDescriptor : OSObject {
    int pins = 0;
    unsigned getLength() { return 4096; }
    int prepare(int) { ++pins; return kIOReturnSuccess; }
    void complete(int) { assert(pins > 0); --pins; }
};
struct IOSurface : OSObject {
    unsigned id; IOMemoryDescriptor md;
    IOSurface(unsigned n): id(n) {}
    unsigned getSurfaceID() { return id; }
    IOMemoryDescriptor *getMemoryDescriptor() { return &md; }
    void check(int n) { assert(refs == n && md.refs == n && md.pins == n); }
}; static int admission, leaves, symbols, maps, mapRc; static uint64_t gXeFlipEpoch = 1;
struct OSSymbol {
    static const OSSymbol *withCStringNoCopy(const char *name) {
        static OSSymbol sym; assert(!strcmp(name, "xgSleepGateLeave") && !symbols); ++symbols;
        return &sym;
    }
    void release() const { assert(symbols == 1); --symbols; }
};
struct IOService {
    void callPlatformFunction(const OSSymbol *sym, bool, void*, void*, void*, void*) {
        assert(locked && sym && symbols && admission == kIOReturnSuccess); ++leaves;
    }
};
IOService *nvAccelResident() { static IOService service; return &service; }
int nvAccelResidentCall(const char *name, void*, void*, void*, void*) {
    assert(locked);
    if (!strcmp(name, "xgSleepGateEnter")) return admission;
    if (!strcmp(name, "xgFlipKick")) { ++kicks; return kIOReturnUnsupported; }
    assert(!strcmp(name, "xgFlipMap")); ++maps; return mapRc;
}
""" + state + r"""
static int gCntXeFlipMiss, gCntXeCcsFail, gCntXeFlipFail;
enum { NV_PLANE_SURF_A, NV_PLANE_SURFLIVE_A, NV_PLANE_SURFLIVE_B, NV_DISP_FRAME_COUNTER };
static uint32_t regs[4], gXeFlipGgtt[] = {0x1000, 0x2000, 0x3000};
static unsigned gXeJoined, gXeJoinerDelta, gXeCcsUncertainTok, gXeCcsFrontTok, gXeCcsPrevTok;
static IOSurface *gXeFlipUncertain, *gXeFlipPrev, *gXeFlipFront; static int gIopXeFlip, gIopXeDefer;
static uint64_t tick;
static uint64_t mach_absolute_time() { return tick; }
static uint64_t nvIopUsBetween(uint64_t start, uint64_t end) { return end - start; }
#define nvXeTlNote(...) ((void)0)
static void nvAccelXeFlipDrop(IOSurface **p) { if (*p) (*p)->release(); *p = nullptr; }
static uint32_t nvXeRd(unsigned reg) { return regs[reg]; }
static void (*onDelay)();
static void nvXeSurfWrite(uint32_t address) {
    ++regs[NV_DISP_FRAME_COUNTER]; // vblank just before the arm write
    regs[NV_PLANE_SURF_A] = address;
    if (!onDelay) regs[NV_PLANE_SURFLIVE_A] = address;
}
static void IODelay(unsigned us) {
    tick += us; assert(onDelay && tick <= 25000); onDelay();
}
""" + live + r"""
static bool arm(IOSurface *s, bool *kept, unsigned bytes, bool useCcs, uint64_t epoch) {
    void (*armed)(void *) = nullptr; void *armedArg = nullptr;
    struct { void *phys; unsigned npages, token; } ccs = {nullptr, 1, 0};
    void *phys = nullptr; unsigned npages = 1, need = 1;
""" + gate + mapping + latch + r"""
    return true;
}
static bool flip(IOSurface *s, bool *kept, unsigned bytes = 4096, bool useCcs = false,
                 uint64_t epoch = 1) {
    bool ok = arm(s, kept, bytes, useCcs, epoch);
    nvAccelXeFlipDrop(&gXeFlipFront); // count mapping references separately
    return ok;
}
static unsigned f0, oldSlot;
static void checkPending() {
    assert(nvXeRd(NV_DISP_FRAME_COUNTER) != f0); assert(nvXeRd(NV_PLANE_SURF_A) == gXeFlipGgtt[gXeFlipNext]);
    assert(nvXeRd(NV_PLANE_SURFLIVE_A) == gXeFlipGgtt[oldSlot]);
    assert(gXeFlipLive == oldSlot && gXeHeldLive.valid); gXeHeldLive.surf->check(1);
    assert(gXeFlipCache[gXeFlipNext].valid); gXeFlipCache[gXeFlipNext].surf->check(1);
}
int main() {
    static_assert(NV_XE_FLIP_SLOTS == 3); gXeFlipSlots = NV_XE_FLIP_SLOTS; IOSurface a(1), b(2), alias(1);
    bool kept = true; admission = kIOReturnUnsupported;
    assert(flip(&a, &kept) && !kept && !leaves && !symbols && !locked); admission = kIOReturnSuccess;
    assert(!flip(&b, &kept, 4096, false, 2) && kept && leaves == 1 && !symbols);
    assert(flip(&b, &kept) && flip(&a, &kept)); assert(!kept && leaves == 3 && maps == 2 && gXeFlipLive == 0);
    assert(kicks == 1 && gCntXeFlipMapHits == 1 && gCntXeFlipMapMisses == 2); a.check(1); b.check(1);
    assert(flip(&a, &kept) && maps == 3 && gXeFlipLive == 1); // live slot excluded
    b.check(0); a.check(2); assert(flip(&alias, &kept) && maps == 4);
    assert(flip(&a, &kept, 2048) && maps == 5); a.id = 3; assert(flip(&a, &kept) && maps == 6);
    a.id = 1; assert(flip(&a, &kept, 2048, true) && maps == 7); alias.check(0);
    mapRc = kIOReturnNoSpace; assert(!flip(&b, &kept) && !kept && !gXeFlipCache[0].valid);
    b.check(0); a.check(1); mapRc = 0;
    assert(flip(&a, &kept)); assert(flip(&b, &kept)); unsigned previous = gXeFlipLive;
    assert(flip(&alias, &kept)); gXeUncertainSlot = previous; a.check(1); b.check(1); alias.check(1);
    gXeLateStreak = 2; admission = kIOReturnBusy; int before = leaves;
    assert(!flip(&a, &kept) && kept && leaves == before && !symbols && !locked);
    for (auto &m : gXeFlipCache) assert(!m.valid);
    assert(!gXeLateStreak && gXeHeldLive.surf == &alias && gXeHeldUncertain.surf == &b);
    a.check(0); b.check(1); alias.check(1);
    admission = kIOReturnSuccess; oldSlot = gXeFlipLive; f0 = nvXeRd(NV_DISP_FRAME_COUNTER);
    unsigned target = gXeFlipNext;
    onDelay = [] {
        checkPending(); regs[NV_PLANE_SURFLIVE_A] = regs[NV_PLANE_SURF_A];
    }; assert(flip(&a, &kept)); assert(tick > 0 && gXeFlipLive == target && !gXeHeldLive.valid);
    assert(gXeFlipCache[target].surf == &a); alias.check(0); b.check(1); a.check(1);
    // A second pre-arm vblank with no subsequent latch must time out safely.
    nvXeFlipCacheClearAll(); oldSlot = gXeFlipLive; f0 = nvXeRd(NV_DISP_FRAME_COUNTER);
    tick = 0; onDelay = checkPending; assert(!flip(&alias, &kept) && tick == 25000);
    assert(gXeFlipLive == oldSlot && gXeHeldLive.surf == &a);
    assert(nvXeRd(NV_PLANE_SURF_A) == gXeFlipGgtt[oldSlot]);
    assert(gXeUncertainSlot < NV_XE_FLIP_SLOTS && gXeFlipCache[gXeUncertainSlot].surf == &alias);
    a.check(1); b.check(1);
}
"""
        run_native("flip_cache", src, "cpp", ["-std=c++17"])

    def test_submitter_buckets(self):
        code = patched("16-kernel-rq-stats.patch")
        table = section(code, "extern void xg_fd_xnu_proc_name", "static inline unsigned int xg_rq_slot")
        track = section(code, "r->proc_idx =", "r->guc_seen")
        finish = section(code, "const u64 dep =", "xg_duration_add(c, XG_TOTAL")
        report = section(code[code.index("if (n < max)", code.index("r->proc_idx =")):],
                         "if (n < max)", "\n};")
        src = headers("assert.h stdio.h string.h") + r"""
typedef unsigned char u8; typedef unsigned long long u64; typedef long long s64, atomic64_t;
#define NSEC_PER_MSEC 1000000ULL
#define atomic64_add(v,p) (*(p) += (v))
#define atomic64_inc(p) (++*(p))
#define atomic64_read(p) (*(p))
#define DEFINE_SPINLOCK(name) int name
#define spin_lock_irqsave(p,f) ((f) = ++*(p))
#define spin_unlock_irqrestore(p,f) do { assert((f) == 1); --*(p); } while (0)
static const char *caller;
void xg_fd_xnu_proc_name(char *out, int size) { snprintf(out, size, "%s", caller); }
""" + table + r"""
struct record { u8 proc_idx; u64 t_add, t_ready; };
static void submit(struct record *r, const char *name) {
    caller = name;
""" + track + r"""
}
static void complete(struct record *r, u64 now) {
""" + finish + r"""
}
static int dump(char *out, int max) {
    int n = 0;
""" + report + r"""
int main(void) {
    _Static_assert(XG_RQ_PROCS == 16, "process slots"); struct record a = {0, 0, 10000000}, b = {0}, next = {0};
    submit(&a, "A"); submit(&b, "B"); submit(&next, "A");
    assert(a.proc_idx == next.proc_idx && a.proc_idx != b.proc_idx); char buf[2048];
    for (int i = 2; i < 15; ++i) {
        snprintf(buf, sizeof(buf), "job%d", i); submit(&next, buf); assert(next.proc_idx == i);
    }
    submit(&next, "overflow"); assert(next.proc_idx == 15); complete(&next, 2000);
    submit(&next, ""); assert(next.proc_idx == 15); complete(&next, 4000);
    complete(&a, 50000000); complete(&b, 1000); submit(&next, "A");
    assert(next.proc_idx == a.proc_idx); complete(&next, 50000001); const int n = dump(buf, sizeof(buf));
    assert(n == strlen(buf));
    assert(!strcmp(buf, "by proc:\nA n=2 run_avg=45000us >50ms=1\n"
                        "B n=1 run_avg=1us >50ms=0\n<other> n=2 run_avg=3us >50ms=0\n"));
    assert(dump(buf, 12) == 11 && !buf[11]);
}
"""
        run_native("submitter_buckets", src, "c", ["-std=c11"])

    def test_submit_epoch_retry_and_tail(self):
        code = patched("12-xemtl-submit-tickets.patch")
        self.assertRegex(code, r"_surfOverwrites = nil;\s*nvmtl_res2_cb_done\(self\);\s*"
                               r"\[self nvmtlReleaseCapacity\];\s*return YES;")
        done = section(code, "_surfOverwrites = nil;", "[self nvmtlReleaseCapacity];")
        enter = section(code, "static uint64_t nvmtl_ep_enter(void)", "static _Atomic unsigned gGraveN")
        tail = section(code, "gRes2InPass = 1;", "os_unfair_lock_unlock(&gRes2PassLock);")
        src = headers("assert.h stdint.h stdatomic.h os/lock.h stdlib.h") + r"""
#define NVMTL_EPN 256
#define nil NULL
#define nvlog(...) ((void)0)
typedef int BOOL; typedef struct { uint64_t _rep; } NVMTLCommandBuffer;
typedef struct { uint64_t alloc; int sysmem; } nvk_image;
static _Atomic uint64_t gRes2Epoch = 255, gRes2Drained = 254;
static _Atomic int gRes2EpLive[NVMTL_EPN], gRes2Scan; static int moves = 2, kicks, freed, gRes2InPass;
static void nvmtl_res2_kick(int scan) { assert(!scan); ++kicks; }
static void nvmtl_vk_image_free_backing(nvk_image *img) {
    assert(gRes2InPass && img->alloc == 4096); ++freed;
}
// Force two concurrent epoch changes between reservation and validation, across wrap.
static void reserve(_Atomic int *slot, int n) {
    assert(n == 1); atomic_fetch_add(slot, n);
    if (moves) { --moves; ++gRes2Epoch; }
}
#pragma push_macro("atomic_fetch_add")
#undef atomic_fetch_add
#define atomic_fetch_add reserve
""" + enter + r"""
#pragma pop_macro("atomic_fetch_add")
// Unchanged WTLIntelGfx/plugin/NVMTLObjects.m excerpt, absent from slice 12.
// Keep the offline test runnable without a separate upstream checkout.
static _Atomic unsigned gGraveN;
static void nvmtl_res2_cb_done(NVMTLCommandBuffer *cb) {
    const uint64_t e = __atomic_exchange_n(&cb->_rep, 0, __ATOMIC_ACQ_REL);
    if (!e) return;
    atomic_fetch_sub(&gRes2EpLive[e % NVMTL_EPN], 1);
    if (atomic_load(&gGraveN) || atomic_load(&gRes2Scan)) nvmtl_res2_kick(0);
}
static void nvmtl_ep_drain(void) {
    const uint64_t cur = atomic_load(&gRes2Epoch); uint64_t d = atomic_load(&gRes2Drained);
    while (d + 1 < cur && atomic_load(&gRes2EpLive[(d + 1) % NVMTL_EPN]) == 0) d++;
    atomic_store(&gRes2Drained, d);
}
static uint64_t nvmtl_ep_now(void) { return atomic_load(&gRes2Epoch); }
static BOOL nvmtl_ep_room(void) { return atomic_load(&gRes2Epoch) + 2 - atomic_load(&gRes2Drained) < NVMTL_EPN; }
typedef struct { nvk_image img; uint64_t ep; } nvmtl_grave;
static os_unfair_lock gGraveLock = OS_UNFAIR_LOCK_INIT;
static nvmtl_grave *gGrave; static unsigned gGraveCap; static uint64_t gGraveBytes, gGraveVram, gGraveFreed;
static void nvmtl_res2_reap(void) {
    nvmtl_ep_drain(); const uint64_t d = atomic_load(&gRes2Drained); os_unfair_lock_lock(&gGraveLock);
    unsigned n = atomic_load(&gGraveN), k = 0;
    for (unsigned j = 0; j < n; j++) {
        if (gGrave[j].ep <= d) {
            gGraveBytes -= gGrave[j].img.alloc; if (!gGrave[j].img.sysmem) gGraveVram -= gGrave[j].img.alloc;
            nvmtl_vk_image_free_backing(&gGrave[j].img); gGraveFreed++;
        } else gGrave[k++] = gGrave[j];
    }
    atomic_store(&gGraveN, k); os_unfair_lock_unlock(&gGraveLock);
}
static void nvmtl_grave_put(const nvk_image *old) {
    os_unfair_lock_lock(&gGraveLock); unsigned n = atomic_load(&gGraveN);
    if (n == gGraveCap) { unsigned c = gGraveCap ? gGraveCap * 2 : 64; nvmtl_grave *g = realloc(gGrave, c * sizeof *g); if (g) { gGrave = g; gGraveCap = c; } }
    if (n < gGraveCap) {
        gGrave[n].img = *old; gGrave[n].ep = atomic_load(&gRes2Epoch);
        gGraveBytes += old->alloc; if (!old->sysmem) gGraveVram += old->alloc; atomic_store(&gGraveN, n + 1);
    } else { nvk_image leak = *old; (void)leak;
        nvlog("residency (res2): graveyard realloc FAILED - an old %llu MB backing is LEAKED, not freed in use", (unsigned long long)(old->alloc >> 20)); }
    os_unfair_lock_unlock(&gGraveLock);
}
static void complete(NVMTLCommandBuffer *self, int error) {
    void *_surfOverwrites;
""" + done + r"""
    assert(!_surfOverwrites && error);
}
static void nvmtl_res2_pass(void) {
    nvmtl_res2_reap();
    if (!atomic_exchange(&gRes2Scan, 0)) return;
    // Model a migration that already advanced the epoch.
    ++gRes2Epoch;
}
static os_unfair_lock gRes2PassLock = OS_UNFAIR_LOCK_INIT;
static void guarded(void) {
    os_unfair_lock_lock(&gRes2PassLock);
""" + tail + r"""
    os_unfair_lock_unlock(&gRes2PassLock); assert(!gRes2InPass);
}
int main(void) {
    NVMTLCommandBuffer cb = { nvmtl_ep_enter() }; assert(cb._rep == 257 && !moves);
    for (int i = 0; i < NVMTL_EPN; ++i) assert(gRes2EpLive[i] == (i == 1));
    guarded(); assert(gRes2Epoch == 257 && gRes2Drained == 256); nvk_image old = {4096, 0};
    nvmtl_grave_put(&old); complete(&cb, 1); assert(!cb._rep && !gRes2EpLive[1] && kicks == 1);
    nvmtl_res2_cb_done(&cb); // dealloc after failed completion
    for (int i = 0; i < NVMTL_EPN; ++i) assert(!gRes2EpLive[i]);
    assert(kicks == 1 && gGraveN == 1 && gGraveBytes == 4096 && !freed); guarded();
    assert(gRes2Epoch == 258 && gRes2Drained == 257 && !gGraveN);
    assert(!gGraveBytes && !gGraveVram && gGraveFreed == 1 && freed == 1); cb._rep = nvmtl_ep_enter();
    nvmtl_grave_put(&old); gRes2Scan = 1; guarded(); assert(gRes2Epoch == 259 && gGraveN == 1 && freed == 1);
    for (int i = 0; i < 252; ++i) guarded();
    assert(gRes2Epoch == 511 && gRes2Drained == 257 && !nvmtl_ep_room());
    guarded(); assert(gRes2Epoch == 511 && gGraveN == 1 && freed == 1); complete(&cb, 1); guarded();
    assert(!gGraveN && freed == 2 && gGraveFreed == 2 && gRes2Epoch == 511); free(gGrave);
}
"""
        run_native("submit_epoch", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_mip_alias_and_surface_seed(self):
        pool = patched("06-xemtl-buffer-pool.patch")
        life = patched("13-xemtl-surface-lifetime.patch")
        snapshot = section(pool, "static XeMTLBuffer *nvmtl_mip_snapshot(", "- (id<MTLTexture>)newTexture")
        alias = section(pool, "XeMTLBuffer *srcBuf = self;", "static int noRecycle")
        backing = section(pool, "t->_backBuf = srcBuf;", "t->_bparkable =")
        record = section(life, "static void nvmtl_record_texture(", "if (root->_surf &&")
        seed_start = life.index("{ uint32_t now = IOSurfaceGetSeed(r->_surf);")
        seed = life[seed_start:life.index("} }", seed_start) + 3]
        self.assertIn("&srcBuf->_b, srcOff, bpr, &t->_i)", pool)
        self.assertIn("@synchronized (cb)", record)
        seal = section(life, "if (_mipUploads.count)", "memset(&_c, 0, sizeof(_c));")
        encode = section(life, "static int nvmtl_encode_mips(", "static void nvmtl_recording_done(")
        submit = patched("18-xemtl-selfsnap-opt.patch")
        prepare = section(submit, "static int nvmtl_prepare_layouts(", "for (unsigned i = 0; i < c->nimages;")
        self.assertIn("if (!failed) failed = nvmtl_prepare_layouts(c, pre);", submit)
        self.assertIn("nvmtl_record_texture(cb, resource);", life)
        src = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#define nvlog(...) ((void)0)
enum { MTLResourceStorageModeShared = 0, MTLStorageModeManaged = 1, MTLStorageModePrivate = 2,
       MTLCommandBufferErrorInternal = 1 };
#define MTLCommandBufferErrorDomain @"test"
typedef struct { uint8_t *map; size_t size; } nvk_buffer;
typedef struct { void *mip_uploads; int encoding_error, barrier_error, counter_error; } nvk_cmdbuf;
typedef struct { nvk_cmdbuf cb; unsigned begun; } nvmtl_prologue;
typedef struct { nvk_cmdbuf commands; } Part;
@interface XeMTLCommandBuffer : NSObject {
@public
    NSMapTable *_mipUploads; NSMutableArray *_scratch; NSError *failure;
}
@end
@implementation XeMTLCommandBuffer
- (void)nvmtlRecordEncodingError:(NSError *)error { failure = error; }
- (void)seal:(Part *)part {
""" + seal + r"""
}
@end
@interface XeMTLBuffer : NSObject {
@public
    nvk_buffer _b; int _storage, accesses; BOOL deferredZero;
    uint8_t *external;
}
- (void *)contents; - (instancetype)device;
- (instancetype)newBufferWithLength:(NSUInteger)n options:(NSUInteger)options;
@end
@interface XeMTLTexture : NSObject {
@public
    XeMTLBuffer *_mipSource, *_backBuf; NSUInteger _mipOffset, _mipPitch, _mipRow, _backBPR, _backOff;
    XeMTLTexture *_parent, *_viewParent; struct { size_t h; } _i;
    int _surf, _plane, _vramOn, _surfSynced; uint32_t _surfSeed;
}
@end
@implementation XeMTLTexture
@end
""" + snapshot + r"""
@implementation XeMTLBuffer
- (void *)contents {
    ++accesses; assert(_storage != MTLStorageModePrivate);
    if (deferredZero) { memset(_b.map, 0, _b.size); deferredZero = NO; }
    return external ?: _b.map;
}
- (void)dealloc { free(_b.map); }
- (instancetype)device { return self; }
- (instancetype)newBufferWithLength:(NSUInteger)n options:(NSUInteger)options {
    assert(options == 0); XeMTLBuffer *b = [XeMTLBuffer new]; b->_b.size = n;
    b->_b.map = malloc(n); memset(b->_b.map, 0xa5, n); return b;
}
- (XeMTLTexture *)view:(size_t)w height:(size_t)h offset:(size_t)offset pitch:(size_t)bpr {
    BOOL roMipView = YES; size_t bpp = 4;
""" + alias + """
    t->_i.h = h;
""" + backing + r"""
    return t;
}
@end
""" + record + r"""
}
static int imports, transfers, failCopy;
static int nvmtl_vk_cmd_begin(void *unused, nvk_cmdbuf *pre) { return 0; }
static void nvmtl_vk_cmd_use_import(nvk_cmdbuf *pre, nvk_buffer *b) { assert(b->map); ++imports; }
static int nvmtl_vk_cmd_copy_buffer(nvk_cmdbuf *pre, nvk_buffer *src, size_t so,
                                    nvk_buffer *dst, size_t off, size_t size) {
    assert(!so && !off && size == src->size && size == dst->size); assert(imports == 2); imports = 0;
    if (failCopy) return -1;
    memcpy(dst->map, src->map, size); ++transfers; return 0;
}
""" + encode + prepare + r"""
    return 0;
}
static int reads, tag, g_surfin_skip, copies; static uint32_t second;
static uint32_t IOSurfaceGetSeed(int surf) {
    assert(surf == 1 && reads < 2); return reads++ ? second : 17;
}
static int nvmtl_vram_tag_current(int surf, int plane, uint32_t now) {
    assert(reads == 1 && surf == 1 && plane == 2 && now == 17); return tag;
}
static void surface(XeMTLTexture *r) {
""" + seed + r"""
    ++copies;
}
static void verify(size_t w, size_t pitch, size_t avail) {
    size_t row = 4*w, stride = (row + 31) / 32 * 32;
    XeMTLBuffer *src = [[XeMTLBuffer new] newBufferWithLength:7+avail options:0];
    for (size_t i = 0; i < avail; ++i) src->_b.map[7+i] = 1 + i%251;
    assert(![src view:w height:w offset:7 pitch:row-1]);
    XeMTLTexture *t = [src view:w height:w offset:7 pitch:pitch];
    assert(t && t->_backBuf != src && !t->_backOff && t->_backBPR == stride);
    assert(t->_backBuf->_b.size == stride*w); uint8_t *dst = t->_backBuf->_b.map;
    for (size_t y = 0; y < w; ++y) {
        for (size_t x = 0; x < stride; ++x) {
            size_t i = y*pitch+x; assert(dst[y*stride+x] == (x < row && i < avail ? 1+i%251 : 0));
        }
    }
    if (avail <= pitch) return;
    XeMTLTexture *view = [XeMTLTexture new]; view->_viewParent = t;
    XeMTLCommandBuffer *a = [XeMTLCommandBuffer new], *b = [XeMTLCommandBuffer new];
    Part first = {0}, other = {0}, again = {0}; uint8_t original = dst[stride]; src->_b.map[7+pitch] = 253;
    nvmtl_record_texture(a, view); [a seal:&first]; XeMTLBuffer *stageA = [a->_mipUploads objectForKey:t];
    assert(stageA->_b.map[stride] == 253 && dst[stride] == original); src->_b.map[7+pitch] = 254;
    nvmtl_record_texture(b, t); [b seal:&other]; XeMTLBuffer *stageB = [b->_mipUploads objectForKey:t];
    assert(stageB != stageA && stageB->_b.map[stride] == 254 && stageA->_b.map[stride] == 253);
    src->_b.map[7+pitch] = 255; nvmtl_record_texture(a, t); [a seal:&again];
    assert([a->_mipUploads objectForKey:t] == stageA && src->accesses == 3);
    assert(dst[stride] == original && a->_scratch.count == 2 && b->_scratch.count == 1);
    [a->_mipUploads removeAllObjects]; [b->_mipUploads removeAllObjects]; nvmtl_prologue pre = {0};
    transfers = 0; first.commands.encoding_error = 1;
    assert(nvmtl_prepare_layouts(&first.commands, &pre) == -1 && !pre.begun); first.commands.encoding_error = 0;
    failCopy = 1; assert(nvmtl_prepare_layouts(&first.commands, &pre) == -1 && !transfers); failCopy = 0;
    assert(!nvmtl_prepare_layouts(&first.commands, &pre) && pre.begun && dst[stride] == 253);
    assert(!nvmtl_prepare_layouts(&other.commands, &pre) && dst[stride] == 254);
    assert(!nvmtl_prepare_layouts(&again.commands, &pre) && dst[stride] == 253);
    assert(transfers == 3 && !dst[row] && !dst[stride+row]);
    if (avail == pitch+13) assert(!dst[stride+13]);
}
int main(void) {
    @autoreleasepool {
        verify(500, 2000, 1000000); verify(300, 1200, 360000); verify(140, 560, 78400);
        verify(140, 565, 565+13); verify(140, 576, 559); verify(140, 560, 0);
        XeMTLBuffer *src = [[XeMTLBuffer new] newBufferWithLength:64 options:0];
        XeMTLTexture *alias = [src view:8 height:2 offset:0 pitch:32];
        assert(alias->_backBuf == src && !alias->_mipSource);
        assert(![src view:SIZE_MAX/4 height:1 offset:0 pitch:SIZE_MAX]);
        assert(![src view:UINT32_MAX height:UINT32_MAX offset:0 pitch:SIZE_MAX]);
        assert(!nvmtl_mip_snapshot(src, 0, 4, 4, 0, 1) && !src->accesses); src->_storage = MTLStorageModePrivate;
        assert(![src view:3 height:2 offset:0 pitch:12] && !src->accesses);
        src->_storage = MTLStorageModeManaged; src->deferredZero = YES;
        XeMTLTexture *managed = [src view:3 height:2 offset:0 pitch:12];
        assert(!src->deferredZero && src->accesses == 1);
        for (int i = 0; i < 64; ++i) assert(!managed->_backBuf->_b.map[i]);
        uint8_t bytes[64] = { [0]=73, [12]=84 }; src->_storage = 0; src->external = bytes;
        XeMTLTexture *external = [src view:3 height:2 offset:0 pitch:12];
        assert(external->_backBuf->_b.map[0] == 73 && external->_backBuf->_b.map[32] == 84);
        XeMTLTexture *r = [XeMTLTexture new]; r->_surf = r->_vramOn = 1; r->_plane = 2;
        second = 17; surface(r); assert(copies == 1 && reads == 1 && !r->_surfSynced && !g_surfin_skip);
        reads = 0; tag = 1; second = 18; surface(r);
        assert(copies == 2 && reads == 2 && !r->_surfSynced && !r->_surfSeed && !g_surfin_skip);
        reads = 0; second = 17; surface(r);
        assert(copies == 2 && reads == 2 && r->_surfSynced && r->_surfSeed == 17 && g_surfin_skip == 1);
    }
}
"""
        run_native("mip_seed", src, "m", [*ARC,
                                          "-fsanitize=address,undefined", "-Wall", "-Werror"])

    def test_ccs_padded_pitch_2880(self):
        c03 = patched("03-boot-display-handoff.patch")
        c13 = patched("13-xemtl-surface-lifetime.patch")
        c14 = patched("14-kernel-flip-timeout.patch")

        xg_helper = section(c03, "static inline int\nxg_ccs_pitch_ok", "extern int")
        xg_check = section(c03, "\tbase_pitch = gXgKmsBasePitch", "\tif (!geom_changed")
        xg_ccs_sz = section(c03, "\t\tconst u64 main_bytes =", "\t\tif (gXgKmsCcsObj == NULL")
        nv_helper = section(c14, "static inline bool nvXeCcsPitchOk", "static IOReturn nvXePlaneConfigCommit")
        nv_match = section(c14, "        const bool pitchMatchesCur =", "        if (!geomMatchesCur")
        pm_gate = section(c13, "    const uint32_t surfRow =", "        if (ccs_rc == -2)")
        vk_layout = section(c13, "    const uint64_t tile4_min =", "    VkMemoryGetFdInfoKHR")
        t4_cond = section(c13, "                if (!r->_ccsTried", "                    if ((r->_ccsDefer")
        self.assertIn("(rrow & 127u) == 0", t4_cond)
        self.assertIn("(to->_i.ccs_pitch & 511u) != 0", pm_gate)

        src = headers("assert.h stdint.h stdbool.h stdio.h algorithm") + f"""
using u64 = uint64_t;
#define EINVAL 22
#define DIV_ROUND_UP(n, d) (((n) + (d) - 1) / (d))
#define PAGE_ALIGN(x) (((x) + 4095ULL) & ~4095ULL)
#define max(a, b) std::max((u64)(a), (u64)(b))
static unsigned int gXgPendingW, gXgPendingH, gXgPendingPitch, gXgKmsBasePitch;
struct fb {{ unsigned int width, height, pitches[1]; int layout; }};
struct req_s {{ int cur_layout; unsigned int cur_w, cur_h, cur_pitch, pend_w, pend_h, pend_pitch, ccs_off, ccs_pitch; }};
struct cmd_s {{ unsigned int width, height, pitches[1]; }};
static int xg_kms_layout_of(struct fb *f) {{ return f->layout; }}
static int mutex_unlock(void *m) {{ (void)m; return 0; }}
static void xg_disp_line(void *d, const char *s) {{ (void)d; (void)s; }}
static void *gXgKmsDisplay; static int gXgKmsModeLock;
{xg_helper}
{nv_helper}
static int test_xg_ccs_size(unsigned int w, unsigned int h, unsigned int pitch,
                            unsigned int ccs_off, unsigned int ccs_pitch, u64 *need_out) {{
    struct cmd_s cmd = {{ w, h, {{pitch}} }}; struct req_s rq = {{0}}, *req = &rq;
    req->ccs_off = ccs_off; req->ccs_pitch = ccs_pitch; char line[220];
{xg_ccs_sz}
    *need_out = need; return 0;
}}
static int test_vk_layout(uint32_t w, uint32_t h, uint32_t bpp,
                          uint64_t l0_off, uint64_t l0_pitch, uint64_t l0_size,
                          uint64_t l1_off, uint64_t l1_pitch, uint64_t l1_size, uint64_t mr_size) {{
    struct {{ uint32_t bpp; }} out_s = {{ bpp }}, *out = &out_s;
    struct {{ uint64_t offset, rowPitch, size; }} l0 = {{ l0_off, l0_pitch, l0_size }}, l1 = {{ l1_off, l1_pitch, l1_size }};
    struct {{ uint64_t size; }} mr = {{ mr_size }};
    const char *why = nullptr; int vr = 0; const int VK_ERROR_UNKNOWN = -13;
{vk_layout}
    return 0;
fail:
    (void)why; return vr;
}}
static int test_xg_config(struct fb *old, unsigned int w, unsigned int h, unsigned int pitch, int want) {{
    struct req_s rq = {{0}}, *req = &rq; unsigned int base_pitch;
    int geom_changed, ccs_pitch_swap, matched_pending;
{xg_check}
    if (want == 2 ? (pitch % 512U) != 0 : (want && (pitch % 128U) != 0)) return -EINVAL;
    if (matched_pending) {{ gXgKmsBasePitch = gXgPendingPitch; gXgPendingW = gXgPendingH = gXgPendingPitch = 0; }}
    else if (want != 2) {{ gXgKmsBasePitch = pitch; }}
    old->width = w; old->height = h; old->pitches[0] = pitch; old->layout = want;
    return 0;
}}
static bool test_nv_match(unsigned int w, unsigned int h, unsigned int pitch, unsigned int scanPitch,
                          bool useCcs, unsigned int gXePlaneW, unsigned int gXePlaneH,
                          unsigned int gXePlanePitch, int gXePlaneTile4,
                          unsigned int gXePendingW, unsigned int gXePendingH, unsigned int gXePendingPitch) {{
    bool geomMatchesPend = false;
{nv_match}
    return geomMatchesCur || geomMatchesPend;
}}
int main() {{
    // 1. Native 2880x1920 (1440x960@2x): IOSurface pitch 11520 -> ANV CCS pitch 11776 (512B aligned)
    assert(xg_ccs_pitch_ok(11776, 11520)); assert(nvXeCcsPitchOk(11776, 11520));
    // 3072x2048 (1536x1024@2x): already 512B aligned (12288)
    assert(xg_ccs_pitch_ok(12288, 12288)); assert(nvXeCcsPitchOk(12288, 12288));
    // Reject unaligned, smaller, or absurdly over-padded pitches
    assert(!xg_ccs_pitch_ok(11520, 11520)); assert(!nvXeCcsPitchOk(11520, 11520));
    assert(!xg_ccs_pitch_ok(11264, 11520)); assert(!nvXeCcsPitchOk(11264, 11520));
    assert(!xg_ccs_pitch_ok(11520 + 8192, 11520)); assert(!nvXeCcsPitchOk(11520 + 8192, 11520));
    // 2. Full XeGfx plane state transitions on 2880x1920
    struct fb cur = {{ 2880, 1920, {{11520}}, 1 }}; gXgKmsBasePitch = 11520;
    // Promote Tile4(11520) -> Tile4+CCS(11776) without pending resize
    assert(test_xg_config(&cur, 2880, 1920, 11776, 2) == 0);
    assert(cur.pitches[0] == 11776 && cur.layout == 2 && gXgKmsBasePitch == 11520);
    // Steady state CCS(11776) -> CCS(11776)
    assert(test_xg_config(&cur, 2880, 1920, 11776, 2) == 0);
    // Reject arbitrary non-base pitch when leaving CCS
    assert(test_xg_config(&cur, 2880, 1920, 11648, 1) == -EINVAL);
    // Demote Tile4+CCS(11776) -> Tile4(11520) cleanly
    assert(test_xg_config(&cur, 2880, 1920, 11520, 1) == 0);
    assert(cur.pitches[0] == 11520 && cur.layout == 1 && gXgKmsBasePitch == 11520);
    // 3. Pending resize 3072x2048 -> 2880x1920 directly into CCS(11776)
    cur = (struct fb){{ 3072, 2048, {{12288}}, 2 }}; gXgKmsBasePitch = 12288;
    gXgPendingW = 2880; gXgPendingH = 1920; gXgPendingPitch = 11520;
    assert(test_xg_config(&cur, 2880, 1920, 11776, 2) == 0);
    assert(cur.width == 2880 && cur.pitches[0] == 11776 && gXgKmsBasePitch == 11520 && gXgPendingW == 0);
    // 4. XeGfxAccel flip matcher across Tile4 <-> CCS pitch swap
    assert(test_nv_match(2880, 1920, 11520, 11776, true,  2880, 1920, 11520, 1, 0, 0, 0));
    assert(test_nv_match(2880, 1920, 11520, 11776, true,  2880, 1920, 11776, 2, 0, 0, 0));
    assert(test_nv_match(2880, 1920, 11520, 11520, false, 2880, 1920, 11776, 2, 0, 0, 0));
    assert(!test_nv_match(2880, 1920, 11520, 11648, false, 2880, 1920, 11520, 1, 0, 0, 0));
    // 5. Real ANV MTL_RC_CCS subresource layouts (2880x1920 omits 2 trailing pad tiles on last row!)
    u64 need = 0;
    assert(test_vk_layout(2880, 1920, 4, 0, 11776, 22601728, 22601728, 1472, 88288, 22690016) == 0);
    assert(test_xg_ccs_size(2880, 1920, 11776, 22601728, 1472, &need) == 0);
    assert(need == 22695936ULL); // matches intel_fill_fb_info max(5520, 5518+23) * 4096
    // 3072x2048 layout continues to pass
    assert(test_vk_layout(3072, 2048, 4, 0, 12288, 25165824, 25165824, 1536, 98304, 25264128) == 0);
    assert(test_xg_ccs_size(3072, 2048, 12288, 25165824, 1536, &need) == 0); assert(need == 25264128ULL);
    // Reject overlapping plane 1 below tile4_min
    assert(test_vk_layout(2880, 1920, 4, 0, 11776, 22601728, 22597632, 1472, 88288, 22690016) != 0);
    assert(test_xg_ccs_size(2880, 1920, 11776, 22597632, 1472, &need) == -EINVAL); return 0;
}}
"""
        run_native("ccs_padded_pitch_2880", src, "cpp", ["-std=c++17", "-fsanitize=address,undefined", "-Wall", "-Werror"])

    def test_slice26_vk_conformance(self):
        added = additions("26-xemtl-vk-conformance.patch")
        # 1. Extract and compile the real early-return + dynamic-state reset sequence from slice 26
        reset_lines = [l for l in added.splitlines()
                       if any(k in l for k in ("return e;", "defaultBlend", "nvmtl_vk_cmd_set_", "_c.restart_off"))]
        self.assertEqual(reset_lines[0].strip(), "return e;")
        # 2. Extract and compile the real init_layout and feature gating logic from slice 26
        init_line = next(l.strip() for l in added.splitlines() if "const VkImageLayout init_layout =" in l)
        feat_lines = [l.strip() for l in added.splitlines() if l.strip().startswith("enabled.") and "= supported." in l]
        self.assertEqual(len(feat_lines), 12)
        reset_body = "\n".join("    " + l.strip() for l in reset_lines[1:])
        src = f"""
#include <assert.h>
typedef enum {{ VK_IMAGE_LAYOUT_UNDEFINED = 0, VK_IMAGE_LAYOUT_PREINITIALIZED = 8 }} VkImageLayout;
typedef struct {{
    int shaderInt16, fragmentStoresAndAtomics, depthClamp, depthBiasClamp, fillModeNonSolid;
    int textureCompressionBC, multiDrawIndirect, drawIndirectFirstInstance;
    int shaderImageGatherExtended, shaderStorageImageExtendedFormats;
    int shaderStorageImageReadWithoutFormat, shaderStorageImageWriteWithoutFormat;
}} VkPhysicalDeviceFeatures;
struct buf {{ int imported; }};
struct cmd {{ int restart_off; unsigned emitted; }};
static void nvmtl_vk_cmd_set_blend_color(struct cmd *c, const float *b) {{ (void)b; c->emitted |= 1u << 0; }}
static void nvmtl_vk_cmd_set_line_width(struct cmd *c, float w) {{ (void)w; c->emitted |= 1u << 1; }}
static int nvmtl_vk_cmd_set_polygon_mode(struct cmd *c, int m) {{ (void)m; c->emitted |= 1u << 2; return 0; }}
static void nvmtl_vk_cmd_set_depth_bias(struct cmd *c, float a, float b, float d) {{ (void)a; (void)b; (void)d; c->emitted |= 1u << 3; }}
static void nvmtl_vk_cmd_set_provoking_last(struct cmd *c, int v) {{ (void)v; c->emitted |= 1u << 4; }}
static int nvmtl_vk_cmd_set_depth_clip(struct cmd *c, int v) {{ (void)v; c->emitted |= 1u << 5; return 0; }}
static int run_encoder_init(struct cmd *cp, int build_pass_ok) {{
    struct cmd _c = *cp;
    int e = 1;
    if (!build_pass_ok) {{
        {reset_lines[0].strip()}
    }}
    _c.emitted = 0; // models xeSplitMS() wiping dynamic state inside nvmtlBuildPass:
{reset_body}
    *cp = _c;
    return e;
}}
static VkImageLayout pick_layout(int g_linmod, int imported) {{
    struct buf bv = {{ imported }}, *b = &bv;
    {init_line}
    return init_layout;
}}
int main(void) {{
    struct cmd fail_c = {{ 1, 0 }};
    assert(run_encoder_init(&fail_c, 0) == 1 && fail_c.emitted == 0 && fail_c.restart_off == 1);
    struct cmd ok_c = {{ 1, 0 }};
    assert(run_encoder_init(&ok_c, 1) == 1 && ok_c.emitted == 0x3fu && ok_c.restart_off == 0);
    assert(pick_layout(1, 0) == VK_IMAGE_LAYOUT_UNDEFINED);
    assert(pick_layout(0, 1) == VK_IMAGE_LAYOUT_UNDEFINED);
    assert(pick_layout(1, 1) == VK_IMAGE_LAYOUT_UNDEFINED);
    assert(pick_layout(0, 0) == VK_IMAGE_LAYOUT_PREINITIALIZED);
    VkPhysicalDeviceFeatures supported = {{ 1, 0, 1, 0, 1, 1, 0, 1, 1, 0, 1, 0 }};
    VkPhysicalDeviceFeatures enabled = {{ 0 }};
    {chr(10).join("    " + l for l in feat_lines)}
    assert(enabled.shaderInt16 == 1 && enabled.fragmentStoresAndAtomics == 0);
    assert(enabled.depthClamp == 1 && enabled.depthBiasClamp == 0 && enabled.fillModeNonSolid == 1);
    assert(enabled.textureCompressionBC == 1 && enabled.multiDrawIndirect == 0 && enabled.drawIndirectFirstInstance == 1);
    assert(enabled.shaderImageGatherExtended == 1 && enabled.shaderStorageImageExtendedFormats == 0);
    assert(enabled.shaderStorageImageReadWithoutFormat == 1 && enabled.shaderStorageImageWriteWithoutFormat == 0);
    return 0;
}}
"""
        run_native("slice26_vk_conformance", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice27_drawable_blit_refl(self):
        code = patched("27-xemtl-drawable-blit-refl.patch")
        added = additions("27-xemtl-drawable-blit-refl.patch")
        # Extract and compile real nvmtl_matching_mip + nvmtl_copy_image_dim from slice 27
        dim_fn = section(code, "static int nvmtl_copy_image_dim(", "- (void)copyFromTexture:")
        mip_fn = section(code, "static NSUInteger nvmtl_matching_mip(", "static int nvmtl_copy_image_dim(")
        self.assertIn("- (BOOL)isDrawable { return _isDrawable; }", added)
        self.assertIn("alias->_isDrawable = t->_isDrawable;", added)
        self.assertIn("if (vr) vs->_refl = vr;", added)
        self.assertIn("VK_REMAINING_ARRAY_LAYERS", added)
        src = f"""
#import <Foundation/Foundation.h>
#include <assert.h>
@interface XeMTLTexture : NSObject
@property NSUInteger width, height, depth, mipmapLevelCount;
@end
@implementation XeMTLTexture @end
{mip_fn}
{dim_fn}
static XeMTLTexture *mk(NSUInteger w, NSUInteger h, NSUInteger d, NSUInteger m) {{
    XeMTLTexture *t = [XeMTLTexture new];
    t.width = w; t.height = h; t.depth = d; t.mipmapLevelCount = m;
    return t;
}}
int main(void) {{
    @autoreleasepool {{
        assert(nvmtl_copy_image_dim(0) == 1 && nvmtl_copy_image_dim(1) == 1);
        assert(nvmtl_copy_image_dim(2) == 2 && nvmtl_copy_image_dim(3) == 2 && nvmtl_copy_image_dim(5) == 2 && nvmtl_copy_image_dim(6) == 2);
        assert(nvmtl_copy_image_dim(7) == 3 && nvmtl_copy_image_dim(9) == 0);
        assert(nvmtl_matching_mip(mk(64, 64, 1, 4), mk(32, 32, 1, 3)) == 1);
        assert(nvmtl_matching_mip(mk(32, 32, 1, 3), mk(64, 64, 1, 4)) == NSNotFound);
        assert(nvmtl_matching_mip(mk(48, 32, 1, 3), mk(24, 16, 1, 2)) == 1);
        assert(nvmtl_matching_mip(mk(16, 16, 4, 3), mk(4, 4, 1, 1)) == 2);
        assert(nvmtl_matching_mip(mk(48, 32, 1, 3), mk(32, 32, 1, 3)) == NSNotFound);
    }}
    return 0;
}}
"""
        run_native("slice27_drawable_blit_refl", src, "m", ARC + ["-Wall", "-Werror", "-framework", "Foundation"])

    def test_slice28_kernel_irq_boost_restore(self):
        code = patched("28-kernel-irq-boost-restore.patch")
        added = additions("28-kernel-irq-boost-restore.patch")
        self.assertIn("extern void lck_spin_free(xg_lck_spin_t *lck, xg_lck_grp_t *grp);", added)
        self.assertIn("lck_spin_free", added)
        self.assertIn("xg_irqoff[c].td = xg_curthread_lookup();", added)
        self.assertIn("if (!xg_sleep_gate_enter())", added)
        self.assertIn("xg_sleep_gate_leave();", added)
        lookup_fn = section(code, "static inline u_int", "struct thread *\nxg_curthread(void)")
        gt_min_blk = section(code, 'if (name && name->isEqualTo("xgGtMin") && p2) {', "if (name && name->isEqualTo(\"xgFlipSnapFree\")) {")
        expire_blk = section(code, "const IOReturn rc = nvAccelResidentCall", "if (gXeBoostCapped) {")
        src = f"""
#include <cassert>
#include <cstdint>
#include <cstring>
#include <sys/types.h>
struct thread {{ int id; }};
enum {{ XG_TD_SLOTS = 16 }};
struct {{ void *key; struct thread *td; }} xg_td[XG_TD_SLOTS];
static void *cur_key;
static int alloc_calls;
static void *current_thread() {{ return cur_key; }}
static uintptr_t atomic_load_acq_ptr(volatile uintptr_t *p) {{ return __atomic_load_n(p, __ATOMIC_ACQUIRE); }}
{lookup_fn}
using IOReturn = int;
constexpr IOReturn kIOReturnSuccess = 0, kIOReturnError = -1, kIOReturnNotReady = -2;
struct Symbol {{ bool isEqualTo(const char *s) const {{ return !std::strcmp(s, "xgGtMin"); }} }};
static bool gate_closed, slpc_fail;
static int gate_depth, gt_min = 2200;
static bool xg_sleep_gate_enter() {{ if (gate_closed) return false; ++gate_depth; return true; }}
static void xg_sleep_gate_leave() {{ assert(gate_depth > 0); --gate_depth; }}
static int xg_i915_gt_min_mhz(int v) {{ assert(gate_depth == 1); if (slpc_fail) return -1; if (v) gt_min = v; return gt_min; }}
static int xg_i915_gt_max_mhz() {{ assert(gate_depth == 1); return 2200; }}
static IOReturn resident_gt_min(const Symbol *name, void *p1, void *p2, void *p3) {{
    {gt_min_blk}
    return kIOReturnError;
}}
struct IOLock {{ bool held; }} lock_obj;
static IOLock *gXeBoostLock = &lock_obj;
using thread_call_t = void (*)(void *, void *);
static void dummy_cb(void *, void *) {{}}
static thread_call_t gXeBoostCall = dummy_cb;
static int gXeBoostFloor = 2200, gXeBoostSaved = 650;
static bool gXeBoostRestorePending = false;
static uint64_t ticks = 1000, gXeBoostUntil = 0, armed_deadline = 0;
static uint64_t mach_absolute_time() {{ return ticks; }}
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *out) {{ *out = ns / 1000000ull; }}
static void IOLockUnlock(IOLock *l) {{ assert(l->held); l->held = false; }}
static void thread_call_enter_delayed(thread_call_t fn, uint64_t d) {{ assert(lock_obj.held && fn == gXeBoostCall); armed_deadline = d; }}
static IOReturn nvAccelResidentCall(const char *fn, void *p1, void *p2, void *p3, void *) {{
    assert(lock_obj.held && !std::strcmp(fn, "xgGtMin"));
    Symbol sym;
    return resident_gt_min(&sym, p1, p2, p3);
}}
static void run_expire() {{
    lock_obj.held = true;
    int now = 0;
    {expire_blk}
    lock_obj.held = false;
}}
int main() {{
    // 1. Lock-free lookup misses cleanly without allocation, hits after publication
    alignas(16) char k1[32], k2[32];
    cur_key = k1;
    assert(xg_curthread_lookup() == nullptr && alloc_calls == 0);
    struct thread t1 = {{ 42 }};
    u_int h = xg_td_hash(k1);
    xg_td[h].td = &t1;
    xg_td[h].key = k1;
    assert(xg_curthread_lookup() == &t1);
    cur_key = k2;
    assert(xg_curthread_lookup() == nullptr);
    // 2. Sleep-closed retry (500 ms), SLPC transient retry (1000 ms), then exact restore
    gate_closed = true;
    run_expire();
    assert(!lock_obj.held && gate_depth == 0 && gXeBoostRestorePending && gXeBoostFloor == 2200 && armed_deadline == ticks + 500);
    gate_closed = false;
    slpc_fail = true;
    ticks = armed_deadline;
    run_expire();
    assert(!lock_obj.held && gate_depth == 0 && gXeBoostRestorePending && gXeBoostFloor == 2200 && armed_deadline == ticks + 1000);
    slpc_fail = false;
    ticks = armed_deadline;
    run_expire();
    assert(!lock_obj.held && gate_depth == 0 && !gXeBoostRestorePending && gXeBoostFloor == 0 && gt_min == 650);
    return 0;
}}
"""
        run_native("slice28_kernel_irq_boost_restore", src, "cpp", CPP_FLAGS + ["-fsanitize=address,undefined"])

    def test_slice29_unbind_lod_resolve(self):
        code = patched("29-xemtl-unbind-lod-resolve.patch")
        added = additions("29-xemtl-unbind-lod-resolve.patch")
        lod_fn = section(code, "static XeMTLSamplerState *nvmtl_lod_sampler(", "- (void)setFragmentSamplerState:")
        self.assertIn("memset(g_dummyBuf.map, 0, 256);", added)
        self.assertIn("if (ref->owned_pass) pvkDestroyRenderPass(g_dev, ref->owned_pass, NULL);", added)
        self.assertIn("if (sa == MTLStoreActionUnknown) _pendingResolve[i] = r;", added)
        self.assertIn("dynamic ? sl->size - sl->off : VK_WHOLE_SIZE", added)
        self.assertIn("if (_ps->_samplerVariants.count >= 32) [_ps->_samplerVariants removeAllObjects];", added)
        src = f"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <float.h>
#include <string.h>
typedef struct {{ int min_filter, mag_filter, mip_filter, address_s, address_t, address_r, max_anisotropy; float lod_min, lod_max; }} nvmtl_sampler_desc;
typedef struct {{ int full_state, linear, repeat; nvmtl_sampler_desc desc; }} nvk_sampler;
static NSString *const MTLCommandBufferErrorDomain = @"MTL";
enum {{ MTLCommandBufferErrorInternal = 1 }};
@protocol MTLSamplerState <NSObject> @end
@interface XeMTLCommandBuffer : NSObject {{ @public int errors; }}
- (void)nvmtlRecordEncodingError:(NSError *)e;
@end
@implementation XeMTLCommandBuffer
- (void)nvmtlRecordEncodingError:(NSError *)e {{ (void)e; errors++; }}
@end
@interface XeMTLSamplerState : NSObject {{
    @public nvk_sampler _s; NSDictionary *_pixelState; NSMutableDictionary<NSNumber *, XeMTLSamplerState *> *_lodVariants;
}}
@end
@implementation XeMTLSamplerState @end
static int created_count = 0;
static int nvmtl_vk_sampler_create_desc(const nvmtl_sampler_desc *d, nvk_sampler *out) {{
    created_count++; out->full_state = 1; out->desc = *d; return 0;
}}
{lod_fn}
int main(void) {{
    @autoreleasepool {{
        XeMTLCommandBuffer *cb = [XeMTLCommandBuffer new];
        // 1. Default base sampler [0, FLT_MAX]: [0, FLT_MAX] reuses base; [1, 1] creates cached variant
        XeMTLSamplerState *samA = [XeMTLSamplerState new];
        assert(nvmtl_lod_sampler(cb, (id)samA, 0.f, FLT_MAX) == samA && created_count == 0);
        XeMTLSamplerState *v1 = nvmtl_lod_sampler(cb, (id)samA, 1.f, 1.f);
        assert(v1 && v1 != samA && v1->_s.desc.lod_min == 1.f && v1->_s.desc.lod_max == 1.f && created_count == 1);
        assert(nvmtl_lod_sampler(cb, (id)samA, 1.f, 1.f) == v1 && created_count == 1);
        // 2. Non-default base sampler [1, 1]: [0, FLT_MAX] MUST override (not return samB)
        XeMTLSamplerState *samB = [XeMTLSamplerState new];
        samB->_s.full_state = 1; samB->_s.desc.lod_min = 1.f; samB->_s.desc.lod_max = 1.f;
        XeMTLSamplerState *v0 = nvmtl_lod_sampler(cb, (id)samB, 0.f, FLT_MAX);
        assert(v0 && v0 != samB && v0->_s.desc.lod_min == 0.f && v0->_s.desc.lod_max == FLT_MAX);
        assert(nvmtl_lod_sampler(cb, (id)samB, 1.f, 1.f) == samB);
        // 3. Non-mip pixel sampler ignores dynamic LOD without creating variants
        XeMTLSamplerState *pix = [XeMTLSamplerState new];
        pix->_pixelState = @{{@"mip_filter": @"None", @"lod_min_clamp": @(0.f), @"lod_max_clamp": @(FLT_MAX)}};
        int before = created_count;
        assert(nvmtl_lod_sampler(cb, (id)pix, 2.f, 4.f) == pix && created_count == before);
        // 4. Cache caps at 32 entries
        for (int k = 0; k < 40; k++) {{
            XeMTLSamplerState *vk = nvmtl_lod_sampler(cb, (id)samA, (float)k * 0.25f, (float)k * 0.25f + 0.5f);
            assert(vk != nil);
        }}
        assert(samA->_lodVariants.count <= 32 && cb->errors == 0);
    }}
    return 0;
}}
"""
        run_native("slice29_unbind_lod_resolve", src, "m", ARC + ["-Wall", "-Werror", "-framework", "Foundation"])

    def test_slice30_heap_depth_cmdbuf_desc(self):
        code = patched("30-xemtl-heap-depth-cmdbuf-desc.patch")
        added = additions("30-xemtl-heap-depth-cmdbuf-desc.patch")
        a8_fn = section(code, "static inline int nvmtl_heap_invalid_a8(", "int  nvmtl_vk_image_size_align(")
        info_cls = section(code, "@interface XeMTLEncoderInfo", "@implementation XeMTLRenderCommandEncoder")
        self.assertIn("uint32_t key[9];", added)
        self.assertIn("if (offset > heap->size || mr->size > heap->size - offset)", added)
        self.assertIn("details[MTLCommandBufferEncoderInfoErrorKey] = [snapshot copy];", added)
        self.assertIn("nvmtl_vk_depth_create_full_placed(", added)
        src = f"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <os/lock.h>
{a8_fn}
@class XeMTLEncoderInfo;
@interface XeMTLCommandBuffer : NSObject {{
@public
    os_unfair_lock _infoLock;
    NSMutableArray<XeMTLEncoderInfo *> *_encoderInfos;
}}
@end
@implementation XeMTLCommandBuffer
- (instancetype)init {{
    if ((self = [super init])) {{
        _infoLock = OS_UNFAIR_LOCK_INIT;
        _encoderInfos = [NSMutableArray new];
    }}
    return self;
}}
@end
{info_cls}
int main(void) {{
    @autoreleasepool {{
        // 1. A8 invalid placement guard: 2D 1x non-storage allowed; MSAA or storage refused
        assert(nvmtl_heap_invalid_a8(2, 1, 0) == 0);
        assert(nvmtl_heap_invalid_a8(3, 1, 0) == 0);
        assert(nvmtl_heap_invalid_a8(4, 4, 0) != 0);
        assert(nvmtl_heap_invalid_a8(8, 4, 0) != 0);
        assert(nvmtl_heap_invalid_a8(2, 2, 0) != 0);
        assert(nvmtl_heap_invalid_a8(2, 1, 1) != 0);
        // 2. Encoder info + signpost + MTLLogContainer fast enumeration
        XeMTLCommandBuffer *cb = [XeMTLCommandBuffer new];
        XeMTLEncoderInfo *inf = nvmtl_begin_info(cb);
        assert(cb->_encoderInfos.count == 1 && [inf.label isEqualToString:@""]);
        nvmtl_set_label(inf, @"ShadowPass");
        assert([nvmtl_get_label(inf) isEqualToString:@"ShadowPass"]);
        nvmtl_signpost(inf, @"Cascade0");
        nvmtl_signpost(inf, @"Cascade1");
        assert(inf.debugSignposts.count == 2 && [inf.debugSignposts[1] isEqualToString:@"Cascade1"]);
        XeMTLLogs *logs = [XeMTLLogs new];
        logs->_entries = @[inf];
        int seen = 0;
        for (id<MTLFunctionLog> e in logs) {{
            assert([e.encoderLabel isEqualToString:@"ShadowPass"]);
            seen++;
        }}
        assert(seen == 1);
    }}
    return 0;
}}
"""
        run_native("slice30_heap_depth_cmdbuf_desc", src, "m", ARC + ["-Wall", "-Werror", "-framework", "Foundation", "-framework", "Metal"])

    def test_slice31_3d_attachment_view(self):
        code = patched("31-xemtl-3d-attachment-view.patch")
        body = code[code.index("const uint32_t mips ="):]
        src = f"""
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#define nvlog(...) ((void)0)
enum {{ VK_IMAGE_CREATE_2D_ARRAY_COMPATIBLE_BIT = 0x20 }};
typedef struct {{ int dummy; }} nvk_cmdbuf;
typedef struct {{ uint32_t w, h, mips, layers, mtl_type, vkflags, fmt; void *view; }} nvk_image;
static int created_2d = 0, retired = 0;
static uint32_t last_vt = 99, last_level = 99, last_slice = 99;
static char fake_view_img, fake_view_2d;
static int nvmtl_vk_image_view_create_range(nvk_image *img, uint32_t fmt, int a8, uint32_t lv, uint32_t nl, uint32_t sl, uint32_t ns, uint32_t vt, void **out) {{
    (void)img; (void)fmt; (void)a8; assert(nl == 1 && ns == 1);
    created_2d++; last_vt = vt; last_level = lv; last_slice = sl; *out = &fake_view_2d; return 0;
}}
static int nvmtl_vk_cmd_retire_view(nvk_cmdbuf *c, void *v) {{ (void)c; assert(v == &fake_view_2d); retired++; return 0; }}
static int nvmtl_vk_cmd_attachment_view(nvk_cmdbuf *c, nvk_image *img, int depth, uint32_t level, uint32_t slice, void **out, uint32_t *w, uint32_t *h)
{{
    {body}
    if (nvmtl_vk_cmd_retire_view(c, v)) return -1;
    *out = v; return 0;
}}
int main(void) {{
    nvk_cmdbuf cb = {{ 0 }};
    void *out = NULL; uint32_t w = 0, h = 0;
    // 1. 3D volume (16x16x4, 3 mips) at level 0 slice 0 MUST NOT return img->view (3D); must create 2D view (vt=2)
    nvk_image vol = {{ 16, 16, 3, 4, 7, VK_IMAGE_CREATE_2D_ARRAY_COMPATIBLE_BIT, 37, &fake_view_img }};
    assert(nvmtl_vk_cmd_attachment_view(&cb, &vol, 0, 0, 0, &out, &w, &h) == 0);
    assert(out == &fake_view_2d && created_2d == 1 && retired == 1 && last_vt == 2 && w == 16 && h == 16);
    // 2. 3D volume mip 1 has depth 2 -> slice 1 ok, slice 2 refused; out-of-range level 100 refused without UB
    assert(nvmtl_vk_cmd_attachment_view(&cb, &vol, 0, 1, 1, &out, &w, &h) == 0 && w == 8 && h == 8);
    assert(nvmtl_vk_cmd_attachment_view(&cb, &vol, 0, 1, 2, &out, &w, &h) == -1);
    assert(nvmtl_vk_cmd_attachment_view(&cb, &vol, 0, 100, 0, &out, &w, &h) == -1);
    // 3. 3D 1-slice 1-mip volume STILL creates 2D view instead of returning 3D img->view
    nvk_image vol1 = {{ 8, 8, 1, 1, 7, VK_IMAGE_CREATE_2D_ARRAY_COMPATIBLE_BIT, 37, &fake_view_img }};
    assert(nvmtl_vk_cmd_attachment_view(&cb, &vol1, 0, 0, 0, &out, &w, &h) == 0 && out == &fake_view_2d);
    // 4. Plain 2D 1-mip 1-layer still takes zero-overhead img->view fastpath
    nvk_image tex2d = {{ 16, 16, 1, 1, 2, 0, 37, &fake_view_img }};
    assert(nvmtl_vk_cmd_attachment_view(&cb, &tex2d, 0, 0, 0, &out, &w, &h) == 0 && out == &fake_view_img);
    return 0;
}}
"""
        run_native("slice31_3d_attachment_view", src, "c", ["-std=c11", "-Wall", "-Werror", "-fsanitize=address,undefined"])

    def test_slice32_kernel_ccs_ggtt_cache(self):
        added = additions("32-kernel-ccs-ggtt-cache.patch")
        self.assertIn("xg_scanout_bo_pin", added)
        self.assertIn('"xgScanoutPin"', added)
        self.assertIn("if (pinRc != kIOReturnSuccess)", added)
        self.assertNotIn("pinRc != kIOReturnUnsupported", added)
        self.assertIn("nvXeFlipCacheDropCcsLocked", added)
        self.assertIn("nvXeCcsDropClient(this); dropRemoteDrmMinors();", added)
        self.assertIn('nvAccelResidentCall("xgFlipKick", nullptr, nullptr, nullptr, nullptr) == kIOReturnSuccess', added)
        # Verify monotonic generation + fail-closed pin refcount model
        src = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef struct { uint32_t token; unsigned accel_refs; bool drm_dead; bool freed; } Scan;
static void drm_close(Scan *s) { s->drm_dead = true; if (s->accel_refs == 0) s->freed = true; }
static int pin_op(Scan *s, int acq) {
    if (acq) { if (s->drm_dead) return -2; s->accel_refs++; return 0; }
    if (s->accel_refs > 0) s->accel_refs--;
    if (s->drm_dead && s->accel_refs == 0) s->freed = true;
    return 0;
}
int main(void) {
    Scan s = { 7, 0, false, false };
    assert(pin_op(&s, 1) == 0 && s.accel_refs == 1 && !s.freed);
    drm_close(&s);
    assert(s.drm_dead && !s.freed);          // pages stay pinned while scanout holds accel_refs
    assert(pin_op(&s, 1) == -2);             // cannot re-pin dead token
    assert(pin_op(&s, 0) == 0 && s.freed);   // freed only once accel drops its ref
    return 0;
}
"""
        run_native("slice32_ccs_pin_model", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice33_multiqueue_fence_retire(self):
        added = additions("33-xemtl-multiqueue-fence-retire.patch")
        self.assertIn("nvmtl_vk_inflight_ready", added)
        self.assertIn("nvmtl_vk_inflight_wait_age_ns", added)
        self.assertIn("nvmtl_vk_inflight_wait_any", added)
        self.assertIn("VK_FALSE, timeout_ns", added)
        self.assertIn("oldestStalledCb", added)
        # Verify per-inflight wait age is NEVER reset by progress on another queue
        src = r"""
#include <assert.h>
#include <stdint.h>
typedef struct { uint64_t wait_first_ns; } Inf;
static uint64_t wait_age(Inf *f, uint64_t now_ns) {
    if (!f->wait_first_ns) f->wait_first_ns = now_ns ? now_ns : 1;
    return now_ns > f->wait_first_ns ? now_ns - f->wait_first_ns : 0;
}
int main(void) {
    Inf hungA = { 0 }, fastB = { 0 };
    uint64_t t = 1000000000ULL;
    assert(wait_age(&hungA, t) == 0);
    // Queue B finishes 6 fast submissions every 100 ms; hungA's age MUST still reach >= 500 ms!
    for (int i = 1; i <= 6; i++) {
        t += 100000000ULL;
        fastB.wait_first_ns = 0;
        (void)wait_age(&fastB, t);
        if (i < 5) assert(wait_age(&hungA, t) < 500000000ULL);
        else assert(wait_age(&hungA, t) >= 500000000ULL);
    }
    return 0;
}
"""
        run_native("slice33_wait_age_model", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice34_ahead_fallback_nonblocking(self):
        added = additions("34-xemtl-ahead-fallback-nonblocking.patch")
        self.assertIn("nvmtl_inflight_host_copies", added)
        self.assertIn("nvmtl_host_buffers_overlap", added)
        self.assertIn("nvmtl_host_copies_conflict_locked", added)
        self.assertIn("nvmtl_release_inflight_host_copies", added)
        self.assertIn("nvmtl_vk_submit_begin(&part->commands, f)", added)
        self.assertIn("nvmtl_gsub_cap()", added)
        # Verify host-buffer overlap model handles same pointer, disjoint ranges, partial overlap, and UINTPTR_MAX
        src = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef struct { uintptr_t hostPtr; size_t hostLen; } Buf;
static bool overlap(const Buf *a, const Buf *b) {
    if (a == b) return true;
    if (!a->hostPtr || !b->hostPtr || !a->hostLen || !b->hostLen) return false;
    uintptr_t a0 = a->hostPtr, b0 = b->hostPtr;
    uintptr_t a1 = (a0 <= UINTPTR_MAX - a->hostLen) ? a0 + a->hostLen : UINTPTR_MAX;
    uintptr_t b1 = (b0 <= UINTPTR_MAX - b->hostLen) ? b0 + b->hostLen : UINTPTR_MAX;
    return a0 < b1 && b0 < a1;
}
int main(void) {
    Buf a = { 0x1000, 4096 }, b = { 0x2000, 4096 }, c = { 0x1800, 256 }, hi = { UINTPTR_MAX - 16, 64 };
    assert(overlap(&a, &a));
    assert(!overlap(&a, &b));
    assert(overlap(&a, &c));
    assert(overlap(&c, &a));
    assert(!overlap(&b, &c));
    assert(overlap(&hi, &(Buf){ UINTPTR_MAX - 8, 8 }));
    assert(!overlap(&a, &(Buf){ 0, 4096 }));
    return 0;
}
"""
        run_native("slice34_host_overlap_model", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice35_iosurface_intra_encoder_selfsnap(self):
        added = additions("35-xemtl-iosurface-intra-encoder-selfsnap.patch")
        self.assertIn("nvmtl_snap_surf_isolated", added)
        self.assertIn("nvmtl_roots_others(root->_surf, root) == 0", added)
        self.assertIn("_writeAliasBound", added)
        self.assertIn("XEMTL_NO_SURF_SNAP_PARTIAL", added)
        self.assertIn("__attribute__((weak))", added)
        # Cross-encoder nvmtl_snap_tracked must remain closed to IOSurfaces
        self.assertNotIn("return root->_surf", added)

    def test_slice36_pass_sample_final_layout(self):
        added = additions("36-xemtl-pass-sample-final-layout.patch")
        self.assertIn("NVMTL_RP_READ_ONLY", added)
        self.assertIn("NVMTL_RP_GENERAL", added)
        self.assertIn("NVMTL_RP_KEEP_READ", added)
        self.assertIn("sample_after_pass", added)
        self.assertIn("!colour->ccs_token", added)
        self.assertIn("c->in_rp && c->sample_after_pass == img", added)

    def test_slice37_kernel_boot_handoff_seamless(self):
        added = additions("37-kernel-boot-handoff-seamless.patch")
        self.assertIn("xg_boot_arg_boot_mode", added)
        self.assertIn('PE_parse_boot_argn("xegfx_bootmode"', added)
        self.assertIn("gXgBootSaved = 1;", added)
        self.assertIn("nvXeBootSurfaceIsAllBlack", added)
        self.assertIn("nvaccel_boot_hold_frames", added)
        self.assertIn("isTile4", added)
        # Verify bootmode parser rejects malformed, truncated, or out-of-range strings and accepts 2880x1920@120
        src = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
static bool parse_bootmode(const char *arg, uint32_t *mhz, uint32_t *w, uint32_t *h) {
    if (!arg) return false;
    const char *p = arg;
    uint64_t pw = 0, ph = 0, phz = 0;
    if (*p < '0' || *p > '9') return false;
    while (*p >= '0' && *p <= '9') { pw = pw * 10u + (uint64_t)(*p++ - '0'); if (pw > 3840u) return false; }
    if (*p != 'x' && *p != 'X') return false;
    p++;
    if (*p < '0' || *p > '9') return false;
    while (*p >= '0' && *p <= '9') { ph = ph * 10u + (uint64_t)(*p++ - '0'); if (ph > 2400u) return false; }
    if (*p != '@') return false;
    p++;
    if (*p < '0' || *p > '9') return false;
    while (*p >= '0' && *p <= '9') { phz = phz * 10u + (uint64_t)(*p++ - '0'); if (phz > 300u) return false; }
    if (*p != '\0' || pw < 640u || ph < 400u || (pw & 15u) != 0 || phz < 30u) return false;
    *w = (uint32_t)pw; *h = (uint32_t)ph; *mhz = (uint32_t)(phz * 1000u);
    return true;
}
int main(void) {
    uint32_t mhz = 0, w = 0, h = 0;
    assert(parse_bootmode("2880x1920@120", &mhz, &w, &h) && w == 2880 && h == 1920 && mhz == 120000);
    assert(parse_bootmode("3072X2048@60", &mhz, &w, &h) && w == 3072 && h == 2048 && mhz == 60000);
    assert(!parse_bootmode("2881x1920@120", &mhz, &w, &h));
    assert(!parse_bootmode("4096x2160@120", &mhz, &w, &h));
    assert(!parse_bootmode("2880x1920@120.5", &mhz, &w, &h));
    assert(!parse_bootmode("2880x1920@15", &mhz, &w, &h));
    assert(!parse_bootmode("", &mhz, &w, &h));
    return 0;
}
"""
        run_native("slice37_bootmode_parser", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice38_qos_priority_and_ws_telemetry(self):
        added = additions("38-xemtl-qos-priority-and-ws-telemetry.patch")
        self.assertIn("corespotlightd", added)
        self.assertIn("spotlightknowledged", added)
        self.assertIn("nvmtl_qos_commit_queue", added)
        self.assertIn("nvmtl_set_fg_priority", added)
        self.assertIn("nvmtl_set_bg_priority", added)
        self.assertIn("surfin_copy=%llu host_in=%llu snap=%llu", added)
        src = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
static bool fg_ok(unsigned p) { return p <= 5u && p != 3u; }
static bool bg_ok(unsigned p) { return p == 2u || p == 3u; }
int main(void) {
    assert(fg_ok(0) && fg_ok(1) && fg_ok(2) && !fg_ok(3) && fg_ok(4) && fg_ok(5) && !fg_ok(6));
    assert(!bg_ok(0) && !bg_ok(1) && bg_ok(2) && bg_ok(3) && !bg_ok(4) && !bg_ok(5));
    return 0;
}
"""
        run_native("slice38_priority_rules", src, "c", ["-std=c11", "-Wall", "-Werror"])

    def test_slice39_attachment_feedback_loop(self):
        added = additions("39-xemtl-attachment-feedback-loop.patch")
        self.assertIn("VK_EXT_ATTACHMENT_FEEDBACK_LOOP_LAYOUT_EXTENSION_NAME", added)
        self.assertIn("VK_IMAGE_LAYOUT_ATTACHMENT_FEEDBACK_LOOP_OPTIMAL_EXT", added)
        self.assertIn("VK_DEPENDENCY_FEEDBACK_LOOP_BIT_EXT", added)
        self.assertIn("XEMTL_NO_FEEDBACK_LOOP", added)
        self.assertIn("nvmtlLoopFallbackRebind", added)
        self.assertIn("g_bl_kind", added)
        self.assertIn("NVMTL_TC_HEAP", added)
        self.assertIn("loopMultiMip", added)
        self.assertIn("scope == MTLBarrierScopeRenderTargets", added)

    def test_order_and_routing(self):
        manifest = stack.load_manifest()
        files = sorted(p.relative_to(REPO) for p in (REPO / SLICES).glob("*.patch"))
        self.assertEqual([int(p.name[:2]) for p in files], list(range(1, 57)))
        docs = (REPO / SLICES.parent / "README.md").read_text()
        self.assertEqual([line for line in docs.splitlines() if line.startswith("| `")],
                         slice_index.render(manifest["patches"]).splitlines()[2:])
        targets = {t["groups"][0]: t for t in canary.TARGETS}
        for group, (includes, numbers) in ROUTES.items():
            self.assertEqual(list(includes), targets[group]["includes"])
            routed = [Path(p) for p in manifest["patches"][group] if Path(p).parent == SLICES]
            self.assertEqual(routed, [files[n - 1] for n in numbers])
        for path in files:
            with self.subTest(slice=path.name):
                self.assertIn(f"| `{path.stem}` |", docs)
                stats = subprocess.check_output(["git", "apply", "--numstat", "--", str(path)],
                                                cwd=REPO, text=True)
                actual = set()
                for line in stats.splitlines():
                    name = line.split("\t")[-1]
                    owners = [group for group, (patterns, _) in ROUTES.items()
                              if any(fnmatchcase(name, pattern) for pattern in patterns)]
                    self.assertEqual(len(owners), 1, name)
                    actual.update(owners)
                expected = {g for g, paths in manifest["patches"].items() if str(path) in paths}
                self.assertEqual(actual, expected)
                if int(path.name[:2]) > 10:
                    self.assertNotRegex(additions(path.name), r"/(?:private/)?tmp/|/LaunchDaemons/|/\.xemtl-")

    def test_vblank_wake_all(self):
        path = SLICES.parent / "kernel/xegfx-drm-vblank-wake-all.patch"
        self.assertIn(str(path), stack.load_manifest()["patches"]["kms_drm"])
        stats = subprocess.check_output(["git", "apply", "--numstat", "--", str(path)], cwd=REPO, text=True)
        self.assertIn("drivers/gpu/drm/drm_vblank.c", stats)
        self.assertIn("wake_up_all(&vblank->queue);", additions(path.name, path.parent))

    def test_filtered_translator_patch_is_an_error(self):
        target = next(t for t in canary.load_targets(stack.load_manifest())
                      if t["upstream"] == "wtl_nvidia_gfx_plugin")
        patches = [p for p in target["patches"] if "/translator/" in p]
        self.assertEqual(patches, stack.patch_files(stack.load_manifest(), ["kms_translator"]))
        self.assertEqual([Path(p).name for p in patches],
                         ["01-air-inline-splat.patch", "02-air-singleton-sampler.patch",
                          "03-air-intersect-cull.patch", "04-air-descriptor-helper-inline.patch",
                          "05-air-bda-aggregate-pointer-provenance.patch",
                          "06-air-inline-device-handle-heap-loads.patch",
                         "07-air-single-pass-translate-and-reflect.patch",
                         "08-air-hotpath-cfg-inline-opt.patch",
                         "09-air-batch-subst-and-inline-reuse.patch"])
        self.assertEqual(target["patches"], stack.patch_files(stack.load_manifest(), stack.XEMTL_GROUPS))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.object(canary, "prepare_pinned", return_value=root):
                result = canary.run_target(dict(target, patches=patches, includes=["plugin/**"]),
                                           root, REPO, pins=root)
            self.assertEqual([p["status"] for p in result["patches"]], ["conflict"] * len(patches))
            with self.assertRaisesRegex(SystemExit, "no paths matched"):
                stack._apply(root, patches, ("plugin/**",))

    def test_offline_canary_fails_closed(self):
        target = canary.load_targets(stack.load_manifest())[0]
        with tempfile.TemporaryDirectory() as td, mock.patch.object(canary, "_run") as remote:
            root = Path(td)
            with mock.patch.object(canary, "export_pin", side_effect=ValueError("missing pin")) as export:
                result = canary.run_target(target, root, REPO, pins=root / "pins")
                export.assert_called_once_with(root / "pins", "wtl_nvidia_gfx_core",
                                               target["rev"], root / target["name"])
            self.assertEqual(result["error"], "missing pin")
            self.assertFalse(result["patches"])
            remote.assert_not_called()

if __name__ == "__main__":
    unittest.main()
