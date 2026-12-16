#!/usr/bin/env python3
"""Slice 24 regression: mixed legacy/numbered IOSurface hold release (offline).

Runs the exact slice-24 plugin release path against the kernel pending-mark state
machine. Kernel side: slice 14 carries the whole rewritten block verbatim (context
lines are unchanged upstream text). Plugin side: nvmtl_ws_release is rebuilt as
slice-13 frame + contiguous slice-24 body; the unchanged helpers (mark_pending,
part_landed, mark_ready) are the upstream text checked at selected anchors against the
context lines of the slice hunks that touch them. A legacy registration is injected
only at the selector boundary (the kernel refusing a numbered mark); WindowServer
is never impersonated."""
from __future__ import annotations

import unittest

from _native import run_native, ARC
from _paths import REPO, postimage

SLICES = REPO / "subsystems/display-kms/patches/slices"


def _post(patch: str, path: str) -> str:
    return postimage((SLICES / patch).read_text(), path)


def kernel_core() -> str:
    """Slice 14's rewrite hunk is one contiguous block holding the exact machine."""
    code = _post("14-kernel-flip-timeout.patch", "kexts/NVRM/accel/nvrm-accel.cpp")
    start = code.index("static SInt64 gCntSurfMarks")
    end = code.index("\n}", code.index("static NVSurfResult nvSurfWaitReadyEx(", start)) + 2
    core = code[start:end]
    for token in ("struct NVSurfPending", "nvSurfProofLocked", "nvSurfRejectLocked",
                  "nvSurfRetryLocked", "nvSurfRejectedLocked", "nvSurfCompleteLocked",
                  "static IOReturn nvSurfMark(", "nvSurfClose(NVSurfOwner *owner)",
                  "gSurfPendSeqNow"):
        assert token in core, f"slice 14 kernel core missing {token}"
    return core


def legacy_decl() -> str:
    s24 = _post("24-xemtl-mixed-hold-release.patch", "plugin/NVMTLEventSync.m")
    at = s24.index("static NSMutableSet<NSNumber *> *nvmtl_ws_legacy_holds;")
    return s24[at : s24.index("\n", at)]


def plugin_release() -> str:
    """Join the two real hunk ranges around the unchanged upstream removal."""
    s13 = _post("13-xemtl-surface-lifetime.patch", "plugin/NVMTLEventSync.m")
    s24 = _post("24-xemtl-mixed-hold-release.patch", "plugin/NVMTLEventSync.m")
    anchor = "        [nvmtl_ws_pending_holds removeObject:n];"
    start = s13.index("static void nvmtl_ws_release(")
    frame = s13[start:s13.index(anchor, start)]
    body = s24[s24.index(anchor):]
    end = body.index("\n    }", body.index("[settled addObjectsFromArray:waiting]"))
    # The one-line gap between slice 13's hunks and the outer closing
    # brace after slice 24's final context line are unchanged upstream.
    return frame + "        [holds->ids removeObject:n];\n" + body[:end + len("\n    }")] + "\n}"


# Unchanged upstream helpers. Check the overlapping slice context below.
MARK_PENDING = r"""static void nvmtl_ws_mark_pending(XeMTLCommandBuffer *cb) {
    if (!nvmtl_ws_kernel_waits()) return;
    NSMutableSet *ids = nil, *tile4 = nil;
    for (XeMTLSubmissionPart *part in cb->_parts) {
        if (![part isKindOfClass:[XeMTLSubmissionPart class]]) continue;
        for (XeMTLTexture *t in part->surfaces) if (t->_surf) {
            const uint32_t sid = (uint32_t)IOSurfaceGetID(t->_surf);
            if (IOSurfaceGetPlaneCount(t->_surf) <= 1) {
                nvmtl_vk_tile4_note_dim(sid, (uint32_t)IOSurfaceGetWidth(t->_surf),
                                        (uint32_t)IOSurfaceGetHeight(t->_surf),
                                        (uint32_t)IOSurfaceGetBytesPerRow(t->_surf));
            }
            if (!ids) ids = [NSMutableSet new];
            [ids addObject:@(sid)];
            const XeMTLTexture *root = t->_parent ? t->_parent : t;   // a view's flag is a copy; the root's is current
            if (root->_tile4) { if (!tile4) tile4 = [NSMutableSet new]; [tile4 addObject:@(sid)]; }
        }
    }
    if (!ids) return;
    XeMTLSurfaceHolds *holds = [XeMTLSurfaceHolds new];
    holds->ids = ids; holds->early = nvmtl_ws_surface_wait();
    holds->t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW); holds->nparts = (unsigned)cb->_parts.count;   // §37.29
    for (XeMTLSubmissionPart *part in cb->_parts) if ([part isKindOfClass:[XeMTLSubmissionPart class]] && part->waitEvent) holds->nwaits++;
    if (holds->early) {
        // nullmoth b7e8013 (#566): one kernel mark per (surfaceID, plane) per commit to cut redundant accel lock ioctls.
        NSMutableSet *dirtied = [NSMutableSet new];
        NSMutableDictionary<NSNumber *, NSNumber *> *marked = [NSMutableDictionary new];
        for (XeMTLSubmissionPart *part in cb->_parts) {
            if (![part isKindOfClass:[XeMTLSubmissionPart class]]) continue;
            for (XeMTLTexture *t in part->surfaces) {
                if (!t->_surf || !t->_vramOn) continue;
                const uint32_t sid = (uint32_t)IOSurfaceGetID(t->_surf), plane = (uint32_t)t->_plane;
                NSNumber *key = @(((uint64_t)sid << 8) | (plane & 0xffu)), *done = marked[key];
                if (!done) { done = @(nvmtl_vk_surface_dirty(sid, plane)); marked[key] = done; }
                if (!done.intValue) [dirtied addObject:t];
            }
        }
        holds->dirtied = dirtied;
    }
    @synchronized (nvmtl_ws_lock()) {
        if (!nvmtl_ws_pending_holds) nvmtl_ws_pending_holds = [NSCountedSet new];
        for (NSNumber *n in ids) {
            [nvmtl_ws_pending_holds addObject:n];
            uint32_t seq = 0;   // §37.30
            if (nvmtl_vk_surface_gpu_mark3(n.unsignedIntValue, 1, [tile4 containsObject:n], 0, &seq) && seq) {
                if (!holds->seqs) holds->seqs = [NSMutableDictionary new];
                holds->seqs[n] = @(seq);
            } else nvmtl_ws_mark(n.unsignedIntValue, YES, [tile4 containsObject:n]);
        }
    }
    objc_setAssociatedObject(cb, nvmtl_ws_marks_key, holds, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}"""

PART_LANDED = r"""static NSArray *nvmtl_ws_part_landed(XeMTLCommandBuffer *cb, NSUInteger index, NSMutableArray *settled) {
    XeMTLSubmissionPart *part = cb->_parts[index];
    XeMTLSurfaceHolds *holds = objc_getAssociatedObject(cb, nvmtl_ws_marks_key);
    if (holds) holds->tDone = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);   // §37.29
    NSMutableArray *publish = [NSMutableArray new];
    if (!holds || !holds->early) {
        NSMutableArray *releaseNow = nil;
        for (XeMTLTexture *t in part->surfaces) {
            if (![t nvmtlTryPoCurrent]) [publish addObject:t];
            if (!holds) continue;
            XeMTLTexture *r = t->_parent ? t->_parent : t;
            if (!r->_surf) continue;
            const uint32_t sid = (uint32_t)IOSurfaceGetID(r->_surf);
            BOOL later = NO;
            for (NSUInteger i = index + 1; i < cb->_parts.count && !later; i++) {
                XeMTLSubmissionPart *next = cb->_parts[i];
                if (![next isKindOfClass:[XeMTLSubmissionPart class]]) continue;
                for (XeMTLTexture *other in next->surfaces)
                    if (other->_surf && (uint32_t)IOSurfaceGetID(other->_surf) == sid) { later = YES; break; }
            }
            if (!later) {
                if (!releaseNow) releaseNow = [NSMutableArray new];
                [releaseNow addObject:@(sid)];
            }
        }
        for (NSNumber *n in releaseNow) nvmtl_ws_release(holds, n.unsignedIntValue, settled, NO);
        return publish;
    }
    NSMutableArray *last = [NSMutableArray new];
    for (XeMTLTexture *t in part->surfaces) {
        if (!t->_surf) { [publish addObject:t]; continue; }
        const uint32_t sid = (uint32_t)IOSurfaceGetID(t->_surf);
        // deferred before the release below, so the release that turns out to be the last one publishes it
        nvmtl_ws_defer(cb, t, [holds->dirtied containsObject:t], sid);
        BOOL later = NO;
        for (NSUInteger i = index + 1; i < cb->_parts.count && !later; i++) {
            XeMTLSubmissionPart *next = cb->_parts[i];
            if (![next isKindOfClass:[XeMTLSubmissionPart class]]) continue;
            for (XeMTLTexture *other in next->surfaces) if (other->_surf && (uint32_t)IOSurfaceGetID(other->_surf) == sid) { later = YES; break; }
        }
        if (!later) [last addObject:@(sid)];
    }
    for (NSNumber *n in last) nvmtl_ws_release(holds, n.unsignedIntValue, settled, NO);
    return publish;
}"""

MARK_READY = r"""static void nvmtl_ws_mark_ready(XeMTLCommandBuffer *cb) {
    XeMTLSurfaceHolds *holds = objc_getAssociatedObject(cb, nvmtl_ws_marks_key);
    if (!holds) return;
    NSArray *ids; @synchronized (nvmtl_ws_lock()) { ids = holds->ids.allObjects; }
    NSMutableArray *settled = [NSMutableArray new];
    for (NSNumber *n in ids) nvmtl_ws_release(holds, n.unsignedIntValue, settled, cb->_submissionFailed);
    objc_setAssociatedObject(cb, nvmtl_ws_marks_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    (void)nvmtl_ws_publish_settled(settled, nil);
}"""


def pin_helpers() -> None:
    """Check the helper context present in the slices."""
    s6 = _post("06-xemtl-buffer-pool.patch", "plugin/NVMTLEventSync.m")
    s13 = _post("13-xemtl-surface-lifetime.patch", "plugin/NVMTLEventSync.m")
    for line in MARK_PENDING.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if any(k in stripped for k in ("IOSurfaceGetID", "IOSurfaceGetPlaneCount",
                                       "nvmtl_vk_tile4_note_dim", "ids addObject",
                                       "tile4 addObject", "_tile4", "_vramOn",
                                       "nvmtl_vk_surface_dirty", "marked[key]",
                                       "dirtied addObject", "holds->dirtied",
                                       "holds->t0", "holds->nparts", "nwaits")):
            assert line.strip() in s6, f"slice 06 drift: {line!r}"
    assert "for (NSNumber *n in releaseNow) nvmtl_ws_release(holds, n.unsignedIntValue, settled, NO);" in s13
    assert "for (NSNumber *n in last) nvmtl_ws_release(holds, n.unsignedIntValue, settled, NO);" in s13
    assert "for (NSNumber *n in ids) nvmtl_ws_release(holds, n.unsignedIntValue, settled, cb->_submissionFailed);" in s13
    assert "NSArray *ids; @synchronized (nvmtl_ws_lock()) { ids = holds->ids.allObjects; }" in s13


HARNESS = r"""
#import <Foundation/Foundation.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <pthread.h>
#include <objc/runtime.h>
#import <IOKit/IOReturn.h>

typedef int64_t SInt64;
#define THREAD_UNINT 0
#define NMX_XEGFX 1
enum NVSurfResult { kSurfReady=0, kSurfTimeout=1, kSurfFailed=2 };
static uint64_t abs_now() { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec*1000000000ull+ts.tv_nsec; }
#define mach_absolute_time abs_now
static void clock_interval_to_deadline(unsigned us, int, uint64_t *d){ *d = abs_now() + us*1000ull; }
#define kMicrosecondScale 0
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns){ *ns=t; }
static void OSAddAtomic64(int64_t n, volatile SInt64 *p){ __atomic_add_fetch((volatile int64_t*)p, n, __ATOMIC_SEQ_CST); }
struct IOLock { pthread_mutex_t m; pthread_cond_t c; };
static IOLock* IOLockAlloc(){ IOLock*l=new IOLock; pthread_mutex_init(&l->m,0); pthread_cond_init(&l->c,0); return l; }
static void IOLockFree(IOLock*l){ delete l; }
static void IOLockLock(IOLock*l){ pthread_mutex_lock(&l->m); }
static void IOLockUnlock(IOLock*l){ pthread_mutex_unlock(&l->m); }
static void IOLockWakeup(IOLock*l, void*, bool){ pthread_cond_broadcast(&l->c); }
static void IOLockSleepDeadline(IOLock*l, void*, uint64_t deadline, int){
  uint64_t now=abs_now();
  if(now>=deadline)return;
  uint64_t remaining=deadline-now;
  struct timespec ts={(time_t)(remaining/1000000000ull),(long)(remaining%1000000000ull)};
  pthread_cond_timedwait_relative_np(&l->c, &l->m, &ts);
}
static bool OSCompareAndSwapPtr(void* a, void* b, void* volatile *c){ void* x = a; return __atomic_compare_exchange_n((void*volatile*)c, &x, b, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST); }
#define ALOG(...) do {} while(0)
static uint64_t gSurfLateAbs; static unsigned gSurfLateId; static SInt64 gCntXeLateCleared;
static int gSurfGpuOn=1;
struct NVSurfOwner { uint64_t generation, first; bool closed; };
static uint64_t gSurfPendSeqNow, gSurfMarkLastAbs;
static bool nvSurfGpuEnabled(void) { return gSurfGpuOn != 0; }
static NVSurfOwner fMarks;
@@KERNEL@@
static void nvSurfLayoutSet(unsigned int id, int tile4) { (void)id; (void)tile4; }

// ---- selector boundary: same wire semantics as nvrm-accel.cpp selectors 2/13 ----
static int g_fail_inject;
extern "C" uint32_t nvmtl_vk_surface_gpu_mark2(uint32_t surfaceID, int pending, int tile4) {
    if (surfaceID && pending != 2) {
        IOReturn rc = nvSurfMark(&fMarks, surfaceID, !!pending, 0, true, nullptr);
        if (rc != kIOReturnSuccess) return 1;
    }
    return 0;
}
extern "C" int nvmtl_vk_surface_gpu_mark3(uint32_t surfaceID, int op, int tile4, uint32_t seq, uint32_t *seq_out) {
    if (seq_out) *seq_out = 0;
    if (!surfaceID) return 0;
    unsigned reply = 0;
    if (op == 1 && g_fail_inject) return 0;
    IOReturn rc = nvSurfMark(&fMarks, surfaceID, op, seq, false, &reply);
    if (rc != kIOReturnSuccess) return 0;
    if (seq_out) *seq_out = reply;
    return 1;
}
extern "C" void nvmtl_vk_surface_mark_failed(uint32_t sid, uint32_t seq) {
    nvSurfMark(&fMarks, sid, 3, seq, false, nullptr);
}
extern "C" int nvmtl_vk_tile4_note_dim(uint32_t a, uint32_t b, uint32_t c, uint32_t d) { return 0; }
extern "C" int nvmtl_vk_surface_dirty(uint32_t sid, uint32_t plane) { return 0; }
extern "C" int nvmtl_vk_accel_surface_wait(void) { return 1; }
extern "C" void nvlog(const char *fmt, ...) { (void)fmt; }
static BOOL nvmtl_ws_kernel_waits(void) { return YES; }

@interface XeMTLTexture : NSObject { @public void *_surf; XeMTLTexture *_parent; BOOL _tile4; BOOL _vramOn; unsigned _plane; }
@end
@implementation XeMTLTexture
- (BOOL)nvmtlSurfaceOut { return YES; }
- (BOOL)nvmtlSurfaceOutDirtied:(BOOL)b { (void)b; return YES; }
- (BOOL)nvmtlTryPoCurrent { return YES; }
@end
@interface XeMTLSubmissionPart : NSObject { @public NSMutableArray *surfaces; id waitEvent; uint64_t value; BOOL inflight; }
@end
@implementation XeMTLSubmissionPart @end
@interface XeMTLCommandBuffer : NSObject { @public NSMutableArray *_parts; BOOL _submissionFailed; }
@end
@implementation XeMTLCommandBuffer @end
extern "C" uint32_t IOSurfaceGetID(void *surf) { return (uint32_t)(uintptr_t)surf; }
extern "C" unsigned IOSurfaceGetPlaneCount(void *surf) { (void)surf; return 2; }
extern "C" unsigned IOSurfaceGetWidth(void *s){ (void)s; return 0;}
extern "C" unsigned IOSurfaceGetHeight(void *s){ (void)s; return 0;}
extern "C" unsigned IOSurfaceGetBytesPerRow(void *s){ (void)s; return 0;}

// ---- plugin frames ----
static const void *const nvmtl_ws_marks_key = &nvmtl_ws_marks_key;
static void nvmtl_ws_mark(uint32_t sid, BOOL pending, BOOL tile4) { (void)nvmtl_vk_surface_gpu_mark2(sid, pending ? 1 : 0, tile4); }
static BOOL nvmtl_ws_surface_wait(void) { return YES; }
@interface XeMTLSurfaceHolds : NSObject { @public NSMutableSet *ids; NSSet *dirtied; BOOL early; uint64_t t0, tSched, tDone; unsigned nparts, nwaits; NSMutableDictionary *seqs; } @end
@implementation XeMTLSurfaceHolds @end
@interface XeMTLDeferredPublication : NSObject { @public XeMTLTexture *texture; BOOL dirtied; __weak XeMTLCommandBuffer *owner; } @end
@implementation XeMTLDeferredPublication @end
static NSCountedSet *nvmtl_ws_pending_holds;
@@LEGACY_DECL@@
static NSMutableDictionary<NSNumber *, NSMutableArray<XeMTLDeferredPublication *> *> *nvmtl_ws_deferred;
static NSObject *nvmtl_ws_lock(void) {
    static NSObject *lock; static dispatch_once_t once;
    dispatch_once(&once, ^{ lock = [NSObject new]; });
    return lock;
}
static void nvmtl_ws_late_note(XeMTLSurfaceHolds *h, uint32_t sid, BOOL last) { (void)h; (void)sid; (void)last; }
static BOOL nvmtl_ws_publish_settled(NSArray *settled, XeMTLCommandBuffer *cb) { (void)settled; (void)cb; return YES; }
static void nvmtl_ws_defer(XeMTLCommandBuffer *owner, XeMTLTexture *t, BOOL dirtied, uint32_t sid) {
    @synchronized (nvmtl_ws_lock()) {
        if (!nvmtl_ws_deferred) nvmtl_ws_deferred = [NSMutableDictionary new];
        NSMutableArray *waiting = nvmtl_ws_deferred[@(sid)];
        if (!waiting) nvmtl_ws_deferred[@(sid)] = waiting = [NSMutableArray new];
        XeMTLDeferredPublication *d = [XeMTLDeferredPublication new];
        d->texture = t; d->dirtied = dirtied; d->owner = owner;
        [waiting addObject:d];
    }
}
@@PLUGIN@@

static XeMTLCommandBuffer *commit(unsigned sid, BOOL legacy) {
    XeMTLCommandBuffer *cb = [XeMTLCommandBuffer new];
    XeMTLSubmissionPart *part = [XeMTLSubmissionPart new];
    XeMTLTexture *t = [XeMTLTexture new];
    t->_surf = (void *)(uintptr_t)sid; t->_vramOn = YES;
    part->surfaces = [NSMutableArray arrayWithObject:t];
    cb->_parts = [NSMutableArray arrayWithObject:part];
    g_fail_inject = legacy ? 1 : 0;
    nvmtl_ws_mark_pending(cb);
    g_fail_inject = 0;
    return cb;
}
static int pending_count(unsigned sid) {
    IOLock *l = gSurfPendLock; int n = 0;
    IOLockLock(l);
    for (unsigned i = 0; i < NV_SURF_PEND; i++) if (gSurfPend[i].id == sid) n++;
    IOLockUnlock(l);
    return n;
}
static int fails = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s\n", msg); fails++; } else printf("ok: %s\n", msg); } while(0)

int main() { @autoreleasepool {
    nvSurfLock();
    {
        unsigned sid = 1;
        XeMTLCommandBuffer *cbL = commit(sid, YES);
        XeMTLCommandBuffer *cbN = commit(sid, NO);
        CHECK(pending_count(sid) == 2, "s1: kernel keeps both legacy and numbered holds");
        uint64_t cutoff=gSurfPendSeqNow;
        nvmtl_ws_mark_ready(cbL);
        CHECK(pending_count(sid)==2, "s1: surface held until the last writer");
        CHECK(nvSurfWaitReadyEx(sid, 1500, true, cutoff)==kSurfTimeout, "s1: reader cannot publish while a writer remains");
        nvmtl_ws_mark_ready(cbN);
        CHECK(pending_count(sid) == 0, "s1: numbered release retires the deferred legacy bit, no leak");
        CHECK(nvSurfWaitReadyEx(1, 1500, true, cutoff)==kSurfReady, "s1: reader proceeds after both callbacks");
    }
    {
        unsigned sid = 2;
        XeMTLCommandBuffer *cbL = commit(sid, YES);
        XeMTLCommandBuffer *cbN = commit(sid, NO);
        nvmtl_ws_mark_ready(cbN);
        nvmtl_ws_mark_ready(cbL);
        CHECK(pending_count(sid) == 0, "s2: numbered-first release leaves nothing behind");
    }
    {
        unsigned sid = 3;
        XeMTLCommandBuffer *a = commit(sid, YES);
        XeMTLCommandBuffer *b = commit(sid, YES);
        nvmtl_ws_mark_ready(a);
        nvmtl_ws_mark_ready(b);
        CHECK(pending_count(sid) == 0, "s3: two legacy holds both drain");
    }
    {
        unsigned sid = 4;
        XeMTLCommandBuffer *cbL = commit(sid, YES);
        XeMTLCommandBuffer *cbN = commit(sid, NO);
        cbN->_submissionFailed = YES;
        nvmtl_ws_mark_ready(cbN);
        nvmtl_ws_mark_ready(cbL);
        CHECK(pending_count(sid) == 0, "s4: numbered failure leaves no residue");
    }
    {
        XeMTLCommandBuffer *a = commit(5, YES);
        XeMTLCommandBuffer *b = commit(6, NO);
        nvmtl_ws_mark_ready(a);
        CHECK(pending_count(5) == 0 && pending_count(6) == 1, "s5: distinct SIDs stay independent");
        nvmtl_ws_mark_ready(b);
        CHECK(pending_count(6) == 0, "s5b: the other SID releases");
    }
    {
        unsigned sid = 7;
        XeMTLCommandBuffer *cbN = commit(sid, NO);
        nvmtl_ws_mark_ready(cbN);
        CHECK(pending_count(sid) == 0, "s6: a single numbered hold drains cleanly");
    }
    // Per-part completion must drain deferred publications before CB cleanup.
    {
        const unsigned sid = 26;
        XeMTLCommandBuffer *numbered = commit(sid, NO), *legacy = commit(sid, YES);
        NSMutableArray *settled = [NSMutableArray new];
        nvmtl_ws_part_landed(legacy, 0, settled);
        CHECK(pending_count(sid) == 2 && settled.count == 0, "s7: legacy landing retains both holds");
        nvmtl_ws_part_landed(numbered, 0, settled);
        CHECK(pending_count(sid) == 0 && settled.count == 2, "s7: final landing drains both publications");
        nvmtl_ws_mark_ready(legacy);
        nvmtl_ws_mark_ready(numbered);
        CHECK(nvSurfWaitReadyEx(sid, 1500, true, gSurfPendSeqNow) == kSurfReady,
              "s7: per-part landing unblocks reader");
    }
    {
        unsigned sid=41;
        XeMTLCommandBuffer *n=commit(sid,NO),*l=commit(sid,YES);
        nvmtl_ws_mark_ready(l);n->_submissionFailed=YES;nvmtl_ws_mark_ready(n);
        CHECK(pending_count(sid)==0 && nvSurfWaitReadyEx(sid,1500,true,gSurfPendSeqNow)==kSurfFailed,
            "s8: a failed last writer stays failed after legacy retirement");
    }
    {
        unsigned sid=21;
        XeMTLCommandBuffer *old=commit(sid,NO), *newer=commit(sid,NO);
        nvmtl_ws_mark_ready(newer);
        CHECK(nvSurfWaitReadyEx(sid,1500,true,gSurfPendSeqNow)==kSurfTimeout,"s9: no bypass of a live older writer");
        nvmtl_ws_mark_ready(old);
        CHECK(nvSurfWaitReadyEx(sid,1500,true,gSurfPendSeqNow)==kSurfReady,"s9: two numbered holds drain normally");
    }
    printf(fails ? "MIXED FAIL (%d)\n" : "MIXED PASS\n", fails);
    return fails ? 1 : 0;
}
}
"""


class Slice24MixedMarks(unittest.TestCase):
    def test_kernel_core_verbatim(self) -> None:
        core = kernel_core()
        assert core.count("static IOReturn nvSurfMark(") == 1
        assert core.count("static NVSurfResult nvSurfWaitReadyEx(") == 1

    def test_release_fix_ordering(self) -> None:
        """The legacy bit must retire under token protection, before the verdict."""
        s24 = _post("24-xemtl-mixed-hold-release.patch", "plugin/NVMTLEventSync.m")
        anchor = s24.index("[nvmtl_ws_pending_holds removeObject:n];")
        seq = s24.index("const uint32_t seq =", anchor)
        retire = s24.index("[nvmtl_ws_legacy_holds containsObject:n]")
        failed = s24.index("if (failed) {", anchor)
        assert seq < retire < failed
        assert s24.index("[nvmtl_ws_legacy_holds addObject:n];") > s24.index("if (more) {")
        yes = s24.index("nvmtl_ws_late_note(holds, sid, YES);")
        assert s24.index("[nvmtl_ws_legacy_holds removeObject:n];", yes) > yes

    def test_mixed_hold_release(self) -> None:
        pin_helpers()
        src = (HARNESS
               .replace("@@KERNEL@@", kernel_core())
               .replace("@@LEGACY_DECL@@", legacy_decl())
               .replace("@@PLUGIN@@", "\n".join((plugin_release(), MARK_PENDING,
                                                  PART_LANDED, MARK_READY))))
        out = run_native("slice24_mixed", src, "cpp", [*ARC, "-x", "objective-c++", "-O2", "-Wall",
                                                       "-Wno-unused-function", "-Wno-unused-variable",
                                                       "-Wno-unused-const-variable",
                                                       "-Wno-deprecated-declarations",
                                                       "-Wno-c23-extensions"])
        assert "MIXED PASS" in out, out
        assert out.count("ok:") == 17
        for case in range(1, 10):
            self.assertIn(f"ok: s{case}:", out)


if __name__ == "__main__":
    unittest.main()
