#!/usr/bin/env python3
"""Check topic order, routed paths and kernel contracts without upstream checkouts."""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

if __package__:
    from ._paths import REPO
    from ._native import run_native
else:
    from _paths import REPO
    from _native import run_native

import stack_build as stack
import upstream_canary as canary

SLICES = Path("subsystems/display-kms/patches/slices")
ROUTES = {
    "kms_core": (stack.CORE_INCLUDES, [1, 2, 3, 4, 5, 14, 15, 16]),
    "kms_drm": (stack.DRM_INCLUDES, [3]),
    "kms_plugin": (stack.PLUGIN_INCLUDES, [1, 6, 7, 8, 9, 10, 11, 12, 13, 17, 18, 19]),
}


def additions(name, directory=SLICES):
    text = (REPO / directory / name).read_text()
    return "\n".join(line[1:] for line in text.splitlines()
                     if line.startswith("+") and not line.startswith("+++ "))


def patched(name):
    return "\n".join(line[1:] for line in (REPO / SLICES / name).read_text().splitlines()
                     if line.startswith((" ", "+")) and not line.startswith("+++ "))


def section(code, start, end):
    i = code.index(start)
    return code[i:code.index(end, i)]


class PatchSlices(unittest.TestCase):
    def test_late_frame_floor_expires(self):
        code = patched("14-kernel-flip-timeout.patch")
        self.assertIn("if (status == kSurfTimeout) { OSAddAtomic64(1, &gCntXeLate); nvXeBoostLate(); }", code)
        # Fill only the unchanged gaps between slice 14 hunks from nvrm-accel.cpp.
        # Both timer registration and callbacks run through the driver functions.
        state = section(code, "static int gXeBoostFloor;", "static volatile unsigned int gSurfLateId")
        expire = section(code, "        int now = 0;", "    uint64_t hold = 0;")
        late = section(code, "    uint64_t hold = 0;", "static bool nvAccelXeFlipArm(")
        log_end = late.index("\n", late.index('ALOG("iop: late frame')) + 1
        src = r"""
#include <stdint.h>
#include <assert.h>
using IOLock = bool;
using thread_call_t = void (*)(void *, void *);
using SInt64 = int64_t;
static IOLock locked;
static uint64_t tick, armed;
static int mhz = 350, raises, restores;
static SInt64 gCntXeBoosts;
enum { kIOReturnSuccess = 0, gIopXeBoostUs = 5800 };
#define ALOG(...) ((void)0)
#define OSAddAtomic64(n,p) (*(p) += (n))
static IOLock *IOLockAlloc() { return &locked; }
static void IOLockFree(IOLock *) { assert(false); }
static bool OSCompareAndSwapPtr(void *old, void *value, void *volatile *slot) {
    if (*slot != old) return false;
    *slot = value;
    return true;
}
static void IOLockLock(IOLock *l) { assert(l && !*l); *l = true; }
static void IOLockUnlock(IOLock *l) { assert(l && *l); *l = false; }
static thread_call_t thread_call_allocate(thread_call_t fn, void *) { return fn; }
static void thread_call_enter_delayed(thread_call_t fn, uint64_t deadline) {
    assert(locked && fn && !armed && deadline > tick);
    armed = deadline;
}
static uint64_t mach_absolute_time() { assert(locked); return tick; }
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *out) { *out = ns / 1000000; }
static int nvAccelResidentCall(const char *, void *want, int *actual, int *max, void *) {
    assert(locked);
    if (want) {
        mhz = (intptr_t)want;
        if (mhz == 2200) ++raises;
        else { assert(mhz == 350); ++restores; }
    }
    if (max) *max = 2200;
    *actual = mhz;
    return 0;
}
""" + state + section(code, "static int gIopXeBoostHoldMs", "static int gIopXeMarkMs") + r"""
static void nvXeBoostExpire(void *, void *)
{
    if (!gXeBoostLock) return;
    IOLockLock(gXeBoostLock);
    if (gXeBoostFloor && mach_absolute_time() < gXeBoostUntil) {
        thread_call_enter_delayed(gXeBoostCall, gXeBoostUntil);
        IOLockUnlock(gXeBoostLock);
        return;
    }
    if (gXeBoostFloor) {
""" + expire + r"""
static void nvXeBoostLate(void)
{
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
    }
""" + late[log_end:] + r"""
static void fire(uint64_t when) {
    assert(!locked && armed && armed <= when && tick <= when);
    tick = when;
    armed = 0;
    assert(gXeBoostCall == nvXeBoostExpire);
    gXeBoostCall(nullptr, nullptr);
    assert(!locked);
}
static void advance(uint64_t ms) {
    assert(!locked && ms >= tick);
    while (armed && armed <= ms) fire(armed);
    tick = ms;
}
static void capped_run(uint64_t start, uint64_t delay, int hold) {
    const int before = raises;
    const uint64_t cap = start + 2000, restored = cap + delay;
    const uint64_t previousCooldown = gXeBoostCooldownTil;
    gIopXeBoostHoldMs = hold;
    for (uint64_t t = start; t < cap; t += 10) {
        advance(t);
        nvXeBoostLate();
        assert(!locked && raises == before+1 && mhz == 2200);
        assert(gXeBoostSince == start && gXeBoostUntil == (t+hold < cap ? t+hold : cap));
        assert(gXeBoostCapped == (t+hold >= cap));
        assert(gXeBoostCooldownTil == previousCooldown);
    }
    advance(cap-1);
    assert(armed == cap && gXeBoostCapped && mhz == 2200);
    // Hold the due callback in the queue, including a late frame immediately
    // before dispatch. Even a delay longer than the cooldown cannot renew it.
    for (tick = cap; tick < restored; ++tick) {
        nvXeBoostLate();
        assert(!locked && armed == cap && gXeBoostUntil == cap && gXeBoostCapped);
        assert(mhz == 2200 && raises == before+1 && restores == before);
        assert(gXeBoostCooldownTil == previousCooldown);
    }
    fire(restored);
    assert(mhz == 350 && !gXeBoostFloor && !gXeBoostCapped && restores == before+1);
    assert(gXeBoostCooldownTil == restored+500);
    for (uint64_t t = restored; t < restored+500; ++t) {
        advance(t); nvXeBoostLate();
        assert(!locked && !armed && mhz == 350 && raises == before+1);
    }
    gIopXeBoostHoldMs = 150;
    advance(restored+500); nvXeBoostLate();
    assert(mhz == 2200 && raises == before+2 && armed == restored+650);
    advance(restored+650);
    assert(mhz == 350 && restores == raises && gXeBoostCooldownTil == restored+500);
}
int main() {
    capped_run(10000, 0, 150);
    capped_run(14000, 50, 150);
    capped_run(18000, 650, 150);
    capped_run(22000, 650, 60000);
    for (uint64_t start = 26000; start < 36000; start += 1000) {
        advance(start); nvXeBoostLate();
        assert(mhz == 2200 && gXeBoostSince == start && !gXeBoostCapped);
        advance(start + 149); assert(mhz == 2200);
        advance(start + 150); assert(mhz == 350 && !gXeBoostFloor);
    }
}
"""
        run_native("late_floor", src, "cpp", ["-std=c++17", "-Wall", "-Werror"])

    def test_submit_epoch_retry_and_tail(self):
        code = patched("12-xemtl-submit-tickets.patch")
        self.assertRegex(code, r"_surfOverwrites = nil;\s*nvmtl_res2_cb_done\(self\);\s*"
                               r"\[self nvmtlReleaseCapacity\];\s*return YES;")
        done = section(code, "_surfOverwrites = nil;", "[self nvmtlReleaseCapacity];")
        enter = section(code, "static uint64_t nvmtl_ep_enter(void)", "static _Atomic unsigned gGraveN")
        tail = section(code, "gRes2InPass = 1;", "os_unfair_lock_unlock(&gRes2PassLock);")
        src = r"""
#include <assert.h>
#include <stdint.h>
#include <stdatomic.h>
#include <os/lock.h>
#include <stdlib.h>
#define NVMTL_EPN 256
#define nil NULL
#define nvlog(...) ((void)0)
typedef int BOOL;
typedef struct { uint64_t _rep; } NVMTLCommandBuffer;
typedef struct { uint64_t alloc; int sysmem; } nvk_image;
static _Atomic uint64_t gRes2Epoch = 255, gRes2Drained = 254;
static _Atomic int gRes2EpLive[NVMTL_EPN], gRes2Scan;
static int moves = 2, kicks, freed, gRes2InPass;
static void nvmtl_res2_kick(int scan) { assert(!scan); ++kicks; }
static void nvmtl_vk_image_free_backing(nvk_image *img) {
    assert(gRes2InPass && img->alloc == 4096);
    ++freed;
}
// Force two concurrent epoch changes between reservation and validation, across wrap.
static void reserve(_Atomic int *slot, int n) {
    assert(n == 1);
    atomic_fetch_add(slot, n);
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
    nvmtl_ep_drain();
    const uint64_t d = atomic_load(&gRes2Drained);
    os_unfair_lock_lock(&gGraveLock);
    unsigned n = atomic_load(&gGraveN), k = 0;
    for (unsigned j = 0; j < n; j++) {
        if (gGrave[j].ep <= d) {
            gGraveBytes -= gGrave[j].img.alloc; if (!gGrave[j].img.sysmem) gGraveVram -= gGrave[j].img.alloc;
            nvmtl_vk_image_free_backing(&gGrave[j].img); gGraveFreed++;
        } else gGrave[k++] = gGrave[j];
    }
    atomic_store(&gGraveN, k);
    os_unfair_lock_unlock(&gGraveLock);
}
static void nvmtl_grave_put(const nvk_image *old) {
    os_unfair_lock_lock(&gGraveLock);
    unsigned n = atomic_load(&gGraveN);
    if (n == gGraveCap) { unsigned c = gGraveCap ? gGraveCap * 2 : 64; nvmtl_grave *g = realloc(gGrave, c * sizeof *g); if (g) { gGrave = g; gGraveCap = c; } }
    if (n < gGraveCap) {
        gGrave[n].img = *old; gGrave[n].ep = atomic_load(&gRes2Epoch);
        gGraveBytes += old->alloc; if (!old->sysmem) gGraveVram += old->alloc;
        atomic_store(&gGraveN, n + 1);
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
    os_unfair_lock_unlock(&gRes2PassLock);
    assert(!gRes2InPass);
}
int main(void) {
    NVMTLCommandBuffer cb = { nvmtl_ep_enter() };
    assert(cb._rep == 257 && !moves);
    for (int i = 0; i < NVMTL_EPN; ++i) assert(gRes2EpLive[i] == (i == 1));
    guarded(); assert(gRes2Epoch == 257 && gRes2Drained == 256);
    nvk_image old = {4096, 0};
    nvmtl_grave_put(&old);
    complete(&cb, 1);
    assert(!cb._rep && !gRes2EpLive[1] && kicks == 1);
    nvmtl_res2_cb_done(&cb); // dealloc after failed completion
    for (int i = 0; i < NVMTL_EPN; ++i) assert(!gRes2EpLive[i]);
    assert(kicks == 1 && gGraveN == 1 && gGraveBytes == 4096 && !freed);
    guarded();
    assert(gRes2Epoch == 258 && gRes2Drained == 257 && !gGraveN);
    assert(!gGraveBytes && !gGraveVram && gGraveFreed == 1 && freed == 1);
    cb._rep = nvmtl_ep_enter();
    nvmtl_grave_put(&old);
    gRes2Scan = 1;
    guarded(); assert(gRes2Epoch == 259 && gGraveN == 1 && freed == 1);
    for (int i = 0; i < 252; ++i) guarded();
    assert(gRes2Epoch == 511 && gRes2Drained == 257 && !nvmtl_ep_room());
    guarded(); assert(gRes2Epoch == 511 && gGraveN == 1 && freed == 1);
    complete(&cb, 1); guarded();
    assert(!gGraveN && freed == 2 && gGraveFreed == 2 && gRes2Epoch == 511);
    free(gGrave);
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
    NSMapTable *_mipUploads;
    NSMutableArray *_scratch;
    NSError *failure;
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
    nvk_buffer _b;
    int _storage, accesses;
    BOOL deferredZero;
    uint8_t *external;
}
- (void *)contents;
- (instancetype)device;
- (instancetype)newBufferWithLength:(NSUInteger)n options:(NSUInteger)options;
@end
@interface XeMTLTexture : NSObject {
@public
    XeMTLBuffer *_mipSource, *_backBuf;
    NSUInteger _mipOffset, _mipPitch, _mipRow, _backBPR, _backOff;
    XeMTLTexture *_parent, *_viewParent;
    struct { size_t h; } _i;
    int _surf, _plane, _vramOn, _surfSynced;
    uint32_t _surfSeed;
}
@end
@implementation XeMTLTexture
@end
""" + snapshot + r"""
@implementation XeMTLBuffer
- (void *)contents {
    ++accesses;
    assert(_storage != MTLStorageModePrivate);
    if (deferredZero) { memset(_b.map, 0, _b.size); deferredZero = NO; }
    return external ?: _b.map;
}
- (void)dealloc { free(_b.map); }
- (instancetype)device { return self; }
- (instancetype)newBufferWithLength:(NSUInteger)n options:(NSUInteger)options {
    assert(options == 0);
    XeMTLBuffer *b = [XeMTLBuffer new];
    b->_b.size = n;
    b->_b.map = malloc(n);
    memset(b->_b.map, 0xa5, n);
    return b;
}
- (XeMTLTexture *)view:(size_t)w height:(size_t)h offset:(size_t)offset pitch:(size_t)bpr {
    BOOL roMipView = YES;
    size_t bpp = 4;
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
    assert(!so && !off && size == src->size && size == dst->size);
    assert(imports == 2); imports = 0;
    if (failCopy) return -1;
    memcpy(dst->map, src->map, size); ++transfers;
    return 0;
}
""" + encode + prepare + r"""
    return 0;
}
static int reads, tag, g_surfin_skip, copies;
static uint32_t second;
static uint32_t IOSurfaceGetSeed(int surf) {
    assert(surf == 1 && reads < 2);
    return reads++ ? second : 17;
}
static int nvmtl_vram_tag_current(int surf, int plane, uint32_t now) {
    assert(reads == 1 && surf == 1 && plane == 2 && now == 17);
    return tag;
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
    assert(t->_backBuf->_b.size == stride*w);
    uint8_t *dst = t->_backBuf->_b.map;
    for (size_t y = 0; y < w; ++y) {
        for (size_t x = 0; x < stride; ++x) {
            size_t i = y*pitch+x;
            assert(dst[y*stride+x] == (x < row && i < avail ? 1+i%251 : 0));
        }
    }
    if (avail <= pitch) return;
    XeMTLTexture *view = [XeMTLTexture new];
    view->_viewParent = t;
    XeMTLCommandBuffer *a = [XeMTLCommandBuffer new], *b = [XeMTLCommandBuffer new];
    Part first = {0}, other = {0}, again = {0};
    uint8_t original = dst[stride];
    src->_b.map[7+pitch] = 253;
    nvmtl_record_texture(a, view); [a seal:&first];
    XeMTLBuffer *stageA = [a->_mipUploads objectForKey:t];
    assert(stageA->_b.map[stride] == 253 && dst[stride] == original);
    src->_b.map[7+pitch] = 254;
    nvmtl_record_texture(b, t); [b seal:&other];
    XeMTLBuffer *stageB = [b->_mipUploads objectForKey:t];
    assert(stageB != stageA && stageB->_b.map[stride] == 254 && stageA->_b.map[stride] == 253);
    src->_b.map[7+pitch] = 255;
    nvmtl_record_texture(a, t); [a seal:&again];
    assert([a->_mipUploads objectForKey:t] == stageA && src->accesses == 3);
    assert(dst[stride] == original && a->_scratch.count == 2 && b->_scratch.count == 1);
    [a->_mipUploads removeAllObjects]; [b->_mipUploads removeAllObjects];
    nvmtl_prologue pre = {0};
    transfers = 0;
    first.commands.encoding_error = 1;
    assert(nvmtl_prepare_layouts(&first.commands, &pre) == -1 && !pre.begun);
    first.commands.encoding_error = 0;
    failCopy = 1;
    assert(nvmtl_prepare_layouts(&first.commands, &pre) == -1 && !transfers);
    failCopy = 0;
    assert(!nvmtl_prepare_layouts(&first.commands, &pre) && pre.begun && dst[stride] == 253);
    assert(!nvmtl_prepare_layouts(&other.commands, &pre) && dst[stride] == 254);
    assert(!nvmtl_prepare_layouts(&again.commands, &pre) && dst[stride] == 253);
    assert(transfers == 3 && !dst[row] && !dst[stride+row]);
    if (avail == pitch+13) assert(!dst[stride+13]);
}
int main(void) {
    @autoreleasepool {
        verify(500, 2000, 1000000);
        verify(300, 1200, 360000);
        verify(140, 560, 78400);
        verify(140, 565, 565+13);
        verify(140, 576, 559);
        verify(140, 560, 0);
        XeMTLBuffer *src = [[XeMTLBuffer new] newBufferWithLength:64 options:0];
        XeMTLTexture *alias = [src view:8 height:2 offset:0 pitch:32];
        assert(alias->_backBuf == src && !alias->_mipSource);
        assert(![src view:SIZE_MAX/4 height:1 offset:0 pitch:SIZE_MAX]);
        assert(![src view:UINT32_MAX height:UINT32_MAX offset:0 pitch:SIZE_MAX]);
        assert(!nvmtl_mip_snapshot(src, 0, 4, 4, 0, 1) && !src->accesses);
        src->_storage = MTLStorageModePrivate;
        assert(![src view:3 height:2 offset:0 pitch:12] && !src->accesses);
        src->_storage = MTLStorageModeManaged; src->deferredZero = YES;
        XeMTLTexture *managed = [src view:3 height:2 offset:0 pitch:12];
        assert(!src->deferredZero && src->accesses == 1);
        for (int i = 0; i < 64; ++i) assert(!managed->_backBuf->_b.map[i]);
        uint8_t bytes[64] = { [0]=73, [12]=84 };
        src->_storage = 0; src->external = bytes;
        XeMTLTexture *external = [src view:3 height:2 offset:0 pitch:12];
        assert(external->_backBuf->_b.map[0] == 73 && external->_backBuf->_b.map[32] == 84);
        XeMTLTexture *r = [XeMTLTexture new];
        r->_surf = r->_vramOn = 1; r->_plane = 2;
        second = 17; surface(r);
        assert(copies == 1 && reads == 1 && !r->_surfSynced && !g_surfin_skip);
        reads = 0; tag = 1; second = 18; surface(r);
        assert(copies == 2 && reads == 2 && !r->_surfSynced && !r->_surfSeed && !g_surfin_skip);
        reads = 0; second = 17; surface(r);
        assert(copies == 2 && reads == 2 && r->_surfSynced && r->_surfSeed == 17 && g_surfin_skip == 1);
    }
}
"""
        run_native("mip_seed", src, "m", ["-fobjc-arc", "-framework", "Foundation",
                                          "-fsanitize=address,undefined", "-Wall", "-Werror"])

    def test_order_and_routing(self):
        manifest = stack.load_manifest()
        files = sorted(p.relative_to(REPO) for p in (REPO / SLICES).glob("*.patch"))
        self.assertEqual([int(p.name[:2]) for p in files], list(range(1, 20)))
        docs = (REPO / SLICES.parent / "README.md").read_text()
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

    def test_suspend_failure_reopens_gate(self):
        power = additions("04-s0ix-power.patch")
        before, after = power.split("int rc = xg_i915_pm_suspend(&gPmLastTrace);", 1)
        restore = r"\s*\{\s*xg_sleep_gate_open\(\);\s*gPmState = 1;"
        self.assertRegex(before, r"if \(gPmLastActiveRem > 0\)" + restore +
                         r"[^{}]*return kIOPMAckImplied;\s*\}")
        self.assertRegex(after, r"^\s*if \(rc != 0\)" + restore)

    def test_sleep_gate_provider(self):
        power = additions("04-s0ix-power.patch")
        enter = power.split("xg_sleep_gate_enter(void)", 1)[1].split("\n}", 1)[0]
        leave = power.split("xg_sleep_gate_leave(void)", 1)[1].split("\n}", 1)[0]
        bypass = r"if \(!gPmEnabled \|\| gSleepGateLock == nullptr\)\s*"
        self.assertRegex(enter, bypass + r"return true;")
        self.assertRegex(leave, bypass + r"return;")
        self.assertRegex(enter, r"while \(\(s & kSleepGateClosedBit\) == 0\) \{\s*"
                         r"if \(__atomic_compare_exchange_n\(&gSleepGateState, &s, s \+ 1,[^\n]+\)\)\s*"
                         r"return true;\s*\}\s*return false;")
        self.assertIn("prev = __atomic_fetch_sub(&gSleepGateState, 1,", leave)
        self.assertIn("if ((prev & kSleepGateClosedBit) != 0 && ((prev - 1) & kSleepGateCountMask) == 0)", leave)
        self.assertIn("IOLockWakeup(gSleepGateLock, (void *)&gSleepGateState, false);", leave)

        patch = (REPO / SLICES / "04-s0ix-power.patch").read_text()
        dispatch = " ".join(line[1:].strip() for hunk in patch.split("\n@@ ")
                            if "XeGfxResident::callPlatformFunction" in hunk.splitlines()[0]
                            for line in hunk.splitlines() if line.startswith("+"))
        self.assertIn('if (name && name->isEqualTo("xgSleepGateEnter")) '
                      'return xg_sleep_gate_enter() ? kIOReturnSuccess : kIOReturnNotReady;', dispatch)
        self.assertIn('if (name && name->isEqualTo("xgSleepGateLeave")) { '
                      'xg_sleep_gate_leave(); return kIOReturnSuccess; }', dispatch)

    def test_agdc_drain_keeps_lock_and_calls(self):
        handoff = additions("03-boot-display-handoff.patch")
        self.assertIn("nvdaAgdcDrain();", handoff)
        drain = handoff.split("static void nvdaAgdcDrain(void)", 1)[1].split("IOLockUnlock(gAgdcLock);", 1)[0]
        for call in ("gAgdcCall", "gAgdcAutoCall"):
            self.assertRegex(handoff, rf"if \(!{call}\)\s*{call} = thread_call_allocate")
            self.assertIn(f"thread_call_cancel({call})", drain)
            self.assertNotRegex(handoff, rf"thread_call_free\s*\(\s*{call}\s*\)|{call}\s*=\s*(?:nullptr|NULL|0);")
        self.assertRegex(drain, r"while \(gAgdcRunning \|\| gAgdcTimerArmed\)\s*"
                         r"IOLockSleep\(gAgdcLock, &gAgdcRunning, THREAD_UNINT\);")
        self.assertNotRegex(handoff, r"IOLockFree\s*\(\s*gAgdcLock\s*\)")

    def test_flip_arm_holds_sleep_gate(self):
        patch = (REPO / SLICES / "14-kernel-flip-timeout.patch").read_text()
        hunk = patch.split(" static bool nvAccelXeFlipArm(", 1)[1].split("\n@@", 1)[0]
        arm = " ".join(line[1:].strip() for line in hunk.splitlines() if line.startswith("+"))
        self.assertNotIn("xgSleepGateStatus", arm)
        admission, guard = arm.split("struct SleepGateGuard {", 1)
        self.assertIn('leave = OSSymbol::withCStringNoCopy("xgSleepGateLeave"); '
                      'if (!resident || !leave || nvAccelResidentCall("xgSleepGateEnter", '
                      'nullptr, nullptr, nullptr, nullptr) != kIOReturnSuccess) { '
                      'if (leave) leave->release(); if (kept) *kept = true; return false; }', admission)
        self.assertIn('~SleepGateGuard() { service->callPlatformFunction(symbol, false, '
                      'nullptr, nullptr, nullptr, nullptr); symbol->release(); } '
                      '} sleepGate = { resident, leave }; if (kept) *kept = false;', guard)
        # A nested scope would release the gate before the rest of the flip.
        self.assertEqual(admission.count("{"), 1)  # Only the rejection branch.
        self.assertTrue(admission.endswith("return false; } "))
        self.assertEqual(arm.count('"xgSleepGateEnter"'), 1)
        self.assertEqual(arm.count("callPlatformFunction(symbol,"), 1)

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

    def test_flip_claim_precedes_colour(self):
        flip = additions("14-kernel-flip-timeout.patch")
        claim = flip[flip.index("struct ArmGuard"):flip.index("nvIopColourApply();")]
        self.assertRegex(claim, r"(?s)~ArmGuard.*?gXeFlipArmingEpoch == owner.*?gXeFlipArmingEpoch = 0;")
        self.assertRegex(claim, r"(?s)if \(epoch\).*?IOLockLock\(gXeFlipLock\).*?"
                               r"!gXeFlipArmingEpoch && epoch == __atomic_load_n\(&gXeFlipEpoch.*?"
                               r"armGuard.owner = gXeFlipArmingEpoch = epoch;.*?IOLockUnlock\(gXeFlipLock\).*?"
                               r"if \(!armGuard.owner\).*?return false;")
        for counter in ("failed_keeps", "timeout_keeps"):
            self.assertIn("xegfxaccel_iop_xe_" + counter, flip)

    def test_fence_failure_before_publication(self):
        rw = additions("15-kernel-rw-fence.patch")
        self.assertIn("return !known || (flags & (EXEC_OBJECT_WRITE | EXEC_OBJECT_ASYNC));", rw)
        self.assertIn("unsigned int surf_flags = flags;", rw)
        self.assertIn("surf_flags |= ev->exec->flags & EXEC_OBJECT_ASYNC;", rw)
        self.assertIn("xg_surf_write(ev->exec != NULL, surf_flags)", rw)
        self.assertIn("kvmalloc(count * size, GFP_NOWAIT", rw)
        self.assertRegex(rw, r"(?s)err = xg_gate\(rq, d.v\[i\]\);\s*if \(err\)\s*goto unlock;.*?"
                            r"xg_rr_account\(t, n, &d, sig, candidates\);.*?"
                            r"s->writer = t\[i\].write \? dma_fence_get\(sig\) : NULL;.*?"
                            r"s->readers = t\[i\].fresh;.*?unlock:\s*mutex_unlock\(&xg_surf_exec_lock\)")

    def test_request_stats(self):
        stats = additions("16-kernel-rq-stats.patch")
        self.assertIn("xg_rq_guc_active(rq, priority, rq->guc_prio);", stats)
        self.assertIn("xegfx_rq_totals, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED", stats)
        self.assertIn('"throttle_wait", "throttle_poll", "fence_setup"', stats)


if __name__ == "__main__":
    unittest.main()
