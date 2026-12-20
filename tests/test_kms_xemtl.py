#!/usr/bin/env python3
"""Compile and run KMS and XeMTL regressions directly from active slices."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
import unittest

from _native import run_native, headers, WARN, ARC
from _paths import REPO, ordered, postimage

def test_kms_xemtl_fcwarm() -> str:
    """Issue #21: extracted <fcwarm21> ObjC ARC ASan/UBSan behavioral regression."""
    fn14 = (SLICES / "06-xemtl-buffer-pool.patch").read_text()
    assert "NVMTL_FCWARM_JOIN_SEC 60" not in fn14, "Issue #21: 60s blocking join still present in slice 06"
    assert "NVMTL_FCWARM_MAX_INFLIGHT" in fn14 and "NVMTL_FCWARM_MAX_PER_KICK" in fn14, "Issue #21: missing bounded scheduling caps"
    assert "dispatch_group_enter(task->group);" in fn14, "Issue #21: missing enter-before-publish"
    assert "nvmtl_fcwarm_take_or_join" in fn14, "Issue #21: missing foreground claim/join helper"
    library = "plugin/NVMTLLibraryLoad.m"
    added = postimage(fn14, library, "+")
    fc_code, end, _ = added.split("// <fcwarm21>", 1)[1].partition("// </fcwarm21>")
    assert fc_code.strip() and end
    post = postimage(fn14, library)
    cached_body, end, _ = post.split("NSData *nvmtl_translate_with_fc_cached(", 1)[1].partition("return result;")
    assert end
    idx_memo = cached_body.index("[nvmtl_memo() objectForKey:memoKey]")
    idx_ret_memo = cached_body.index("return hit;", idx_memo)
    idx_kick = cached_body.index("nvmtl_fcwarm_kick(")
    assert idx_memo < idx_ret_memo < idx_kick, "Issue #21: memo hit must return before any nvmtl_fcwarm_kick()"

    assert "nvmtl_fc_translate_once(memoKey, ll, stage, idx, sizes, payloads, n, err, &reused)" in cached_body
    assert "nvmtl_fc_translate_once(path, llCopy, stage, idx, sz, pay, n, &e, &reused)" in fc_code
    assert re.search(r"@finally\s*{\s*if \(owner\)\s*{\s*@synchronized \(flights\)\s*"
                     r"{\s*\[flights removeObjectForKey:memoKey\];\s*}\s*dispatch_group_leave\(owner\);", fc_code)
    assert "if (flights.count < NVMTL_FC_MAX_TRANSLATIONS)" in fc_code

    src_21 = f"""
#import <Foundation/Foundation.h>
#include <pthread.h>
#import <CommonCrypto/CommonDigest.h>
#import <os/lock.h>
""" + headers("assert.h errno.h fcntl.h stdatomic.h stdint.h stdio.h stdlib.h string.h"
              " time.h unistd.h") + f"""
@interface XeMTLAirDigest : NSObject {{
@public
    CC_SHA256_CTX _ctx;
}}
@end
@implementation XeMTLAirDigest
@end
static NSString *gTestDir = nil; static NSString *gSharedRoDir = nil;
static _Atomic unsigned long gFcStored = 0, gFcHit = 0, gFcMiss = 0; static _Atomic int gKickCalls = 0;
static _Atomic int gBgXlate = 0; static _Atomic int gFgXlate = 0; static _Atomic int gHoldBg = 0;
static _Atomic int gJoin = 0; static BOOL gThrow, throwWorker, recurse;
static int recursiveCalls, timedWaits, timeouts, heapAllocs, heapFrees; static void *workerHeap;
static dispatch_group_t observedFlight; static void recursiveLookup(void); static int slotDepth, groupsCreated;
static void occupyNextSlot(void); static dispatch_semaphore_t gBgEntered = nil, gBgRelease = nil;
static NSCache<NSString *, NSData *> *gMemo = nil;
static void nvlog(const char *fmt, ...) {{ (void)fmt; }}
static NSString *nvmtl_spvcache_dir(void) {{ return gTestDir; }}
static NSCache *nvmtl_memo(void) {{
    static dispatch_once_t once; dispatch_once(&once, ^{{ gMemo = [[NSCache alloc] init]; }});
    return gMemo;
}}
static BOOL nvmtl_is_spirv(NSData *d) {{
    if (d.length < 20 || (d.length % 4) != 0) return NO;
    uint32_t m = 0; memcpy(&m, d.bytes, 4); return m == 0x07230203u;
}}
static void nvmtl_cache_io(dispatch_block_t blk) {{ if (blk) blk(); }}
static void nvmtl_cache_touch(NSString *p) {{ (void)p; }}
static BOOL nvmtl_spvcache_exists(NSString *path) {{
    if (!path) return NO;
    if ([[NSFileManager defaultManager] fileExistsAtPath:path]) return YES;
    NSString *ro = [gSharedRoDir stringByAppendingPathComponent:path.lastPathComponent];
    return [[NSFileManager defaultManager] fileExistsAtPath:ro];
}}
static NSData *nvmtl_spvcache_read(NSString *path, BOOL *fromShared) {{
    if (fromShared) *fromShared = NO;
    NSData *d = path ? [NSData dataWithContentsOfFile:path] : nil;
    if (d) return d;
    if (path && gSharedRoDir) {{
        NSString *ro = [gSharedRoDir stringByAppendingPathComponent:path.lastPathComponent];
        d = [NSData dataWithContentsOfFile:ro];
        if (d && fromShared) *fromShared = YES;
    }}
    return d;
}}
static NSString *nvmtl_spvcache_path_air(XeMTLAirDigest *ad, NSData *key, NSString *tag) {{
    CC_SHA256_CTX c = ad->_ctx; CC_SHA256_Update(&c, key.bytes, (CC_LONG)key.length);
    unsigned char h[CC_SHA256_DIGEST_LENGTH]; CC_SHA256_Final(h, &c); char hex[2 * CC_SHA256_DIGEST_LENGTH + 1];
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) snprintf(hex + 2 * i, 3, "%02x", h[i]);
    return [gTestDir stringByAppendingPathComponent:[NSString stringWithFormat:@"%s.%@.spv", hex, tag]];
}}
static NSData *nvmtl_translate_with_fc(NSString *ll, NSString *stage,
                                       const uint32_t *idx, const uint32_t *sizes,
                                       const uint8_t *const *payloads, size_t n, NSString **err) {{
    (void)ll; (void)stage; (void)idx; (void)sizes; (void)payloads; (void)err;
    assert(n > 0);
    if (slotDepth) occupyNextSlot();
    if (recurse) {{
        recurse = NO; recursiveLookup();
    }}
    if (gThrow) @throw [NSException exceptionWithName:@"translation" reason:nil userInfo:nil];
    BOOL isBg = ![NSThread isMainThread];
    if (isBg) {{
        if (atomic_load(&gHoldBg)) {{
            dispatch_semaphore_signal(gBgEntered);
            dispatch_semaphore_wait(gBgRelease, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC));
        }}
        if (throwWorker) {{
            assert(n == 65 && payloads == workerHeap);
            @throw [NSException exceptionWithName:@"worker" reason:nil userInfo:nil];
        }}
        atomic_fetch_add(&gBgXlate, 1);
    }} else {{ atomic_fetch_add(&gFgXlate, 1); }}
    uint32_t words[6] = {{ 0x07230203u, 0x00010500u, 0u, (uint32_t)n, (uint32_t)(isBg ? 1u : 2u), 0xCAFEBABEu }};
    return [NSData dataWithBytes:words length:sizeof words];
}}
/* Release the worker only once the foreground has found the active group. */
static long observe_wait(dispatch_group_t group, dispatch_time_t deadline) {{
    if (deadline == DISPATCH_TIME_NOW || ![NSThread isMainThread])
        return dispatch_group_wait(group, deadline);
    ++timedWaits; observedFlight = group;
    if (atomic_exchange(&gJoin, 0)) {{
        assert(dispatch_group_wait(group, DISPATCH_TIME_NOW) != 0); dispatch_semaphore_signal(gBgRelease);
    }}
    long result = dispatch_group_wait(group, deadline);
    if (result) ++timeouts;
    return result;
}}
static void *track_alloc(size_t size) {{
    assert(size == 65 * sizeof(void *) && !workerHeap); ++heapAllocs; return workerHeap = malloc(size);
}}
static void track_free(void *ptr) {{
    if (!ptr) return;
    assert(ptr == workerHeap); ++heapFrees; workerHeap = NULL;
    free(ptr);
}}
static dispatch_group_t observe_create(void) {{
    if (slotDepth) ++groupsCreated;
    return dispatch_group_create();
}}
#define dispatch_group_create observe_create
#define dispatch_group_wait observe_wait
#define malloc track_alloc
#define free track_free
{fc_code}
#undef malloc
#undef free
#undef dispatch_group_wait
#undef dispatch_group_create
_Static_assert(NVMTL_FC_MAX_TRANSLATIONS == 16, "active translation cap");
_Static_assert(NVMTL_FCWARM_JOIN_MS == 15, "foreground join budget");
static void recursiveLookup(void) {{
    BOOL reused = NO; ++recursiveCalls;
    NSData *result = nvmtl_fc_translate_once(@"recursive", @"ll", @"fragment",
                                            NULL, NULL, NULL, 1, NULL, &reused);
    assert(nvmtl_is_spirv(result) && !reused);
}}
/* Keep earlier owners active by nesting distinct translations. The 17th
 * must still compile, without claiming a slot or evicting an owner. */
static void occupyNextSlot(void) {{
    if (slotDepth == 18) return;
    NSString *key = [NSString stringWithFormat:@"slot-%d", slotDepth++]; BOOL reused = NO;
    NSData *result = nvmtl_fc_translate_once(key, @"ll", @"fragment", NULL, NULL, NULL, 1, NULL, &reused);
    assert(!reused && nvmtl_is_spirv(result)); --slotDepth;
}}
static NSData *make_key(uint8_t salt) {{
    NSDictionary *obj = @{{ @"stage": @"fragment", @"constants": @{{ @"1": @[@(salt), @(1), @(2), @(3)] }} }};
    return [NSJSONSerialization dataWithJSONObject:obj options:0 error:NULL];
}}
/* Exact interactive call flow from nvmtl_translate_with_fc_cached */
static NSData *interactive_lookup(NSString *ll, XeMTLAirDigest *ad, NSData *json, BOOL *sharedHit) {{
    NSString *path = nvmtl_spvcache_path_air(ad, json, @"fc1"); NSData *hit = [nvmtl_memo() objectForKey:path];
    if (hit) {{ gFcHit++; nvmtl_cache_touch(path); return hit; }}
    BOOL fromRo = NO; hit = nvmtl_spvcache_read(path, &fromRo);
    if (!hit) {{
        hit = nvmtl_fcwarm_take_or_join(path);
        if (!hit) hit = nvmtl_spvcache_read(path, &fromRo);
    }}
    if (nvmtl_is_spirv(hit)) {{
        if (sharedHit) *sharedHit = fromRo;
        gFcHit++; [nvmtl_memo() setObject:hit forKey:path cost:hit.length]; atomic_fetch_add(&gKickCalls, 1);
        nvmtl_fcwarm_kick(ll, ad, path); return hit;
    }}
    uint32_t idx = 1, sz = 4; const uint8_t p[4] = {{1, 2, 3, 4}}; const uint8_t *pay = p;
    NSString *err = nil; BOOL reused = NO;
    NSData *res = nvmtl_fc_translate_once(path, ll, @"fragment", &idx, &sz, &pay, 1, &err, &reused);
    assert(res && nvmtl_is_spirv(res));
    if (reused) {{ gFcHit++; return res; }}
    gFcMiss++; atomic_fetch_add(&gKickCalls, 1); nvmtl_fcwarm_kick(ll, ad, path);
    return res;
}}
int main(void) {{
    @autoreleasepool {{
        unsetenv("XEMTL_FCWARM_OFF"); unsetenv("NVMTL_FCWARM_OFF");
        char tmpl1[] = "/tmp/xemtl-21-rw.XXXXXX", tmpl2[] = "/tmp/xemtl-21-ro.XXXXXX";
        gTestDir = @(mkdtemp(tmpl1)); gSharedRoDir = @(mkdtemp(tmpl2));
        XeMTLAirDigest *ad = [XeMTLAirDigest new]; CC_SHA256_Init(&ad->_ctx);
        const char *air = "air-issue21-main"; CC_SHA256_Update(&ad->_ctx, air, (CC_LONG)strlen(air));
        /* 1. Memo hit MUST return before any speculative kick (0 kick calls). */
        NSData *kMemo = make_key(1); NSString *pMemo = nvmtl_spvcache_path_air(ad, kMemo, @"fc1");
        uint32_t spv0[5] = {{ 0x07230203u, 1u, 2u, 3u, 4u }};
        NSData *d0 = [NSData dataWithBytes:spv0 length:sizeof spv0];
        [nvmtl_memo() setObject:d0 forKey:pMemo cost:d0.length];
        assert([[interactive_lookup(@(air), ad, kMemo, NULL) description] isEqualToString:[d0 description]]);
        assert(atomic_load(&gKickCalls) == 0); assert(atomic_load(&gFgXlate) == 0);
        /* 2. Shared RO cache hit still works cleanly and populates memo. */
        NSData *kRo = make_key(2); NSString *pRo = nvmtl_spvcache_path_air(ad, kRo, @"fc1");
        assert(nvmtl_fcwarm_write_atomic(d0, [gSharedRoDir stringByAppendingPathComponent:pRo.lastPathComponent]));
        BOOL fromRo = NO; assert(nvmtl_is_spirv(interactive_lookup(@(air), ad, kRo, &fromRo)) && fromRo == YES);
        assert(atomic_load(&gFgXlate) == 0);
        /* 3. Saturated workers: 2 speculative workers blocked, 3rd variant QUEUED.
         * Foreground request for a queued variant MUST claim immediately (< 50 ms) without waiting behind workers,
         * and background worker MUST skip the claimed variant once slots free up! */
        XeMTLAirDigest *adSat = [XeMTLAirDigest new]; CC_SHA256_Init(&adSat->_ctx);
        const char *airSat = "air-issue21-saturated";
        CC_SHA256_Update(&adSat->_ctx, airSat, (CC_LONG)strlen(airSat));
        NSMutableArray<NSData *> *satKeys = [NSMutableArray array];
        NSMutableArray<NSString *> *satPaths = [NSMutableArray array];
        for (uint8_t i = 0; i < 12; i++) {{
            NSData *k = make_key((uint8_t)(20 + i)); nvmtl_fcwarm_record(adSat, k); [satKeys addObject:k];
            [satPaths addObject:nvmtl_spvcache_path_air(adSat, k, @"fc1")];
        }}
        gBgEntered = dispatch_semaphore_create(0); gBgRelease = dispatch_semaphore_create(0);
        atomic_store(&gHoldBg, 1); atomic_store(&gBgXlate, 0); nvmtl_fcwarm_kick(@(airSat), adSat, nil);
        /* Wait until both background worker slots are saturated */
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        /* Bounded in-flight cap enforced (12 recorded -> capped at NVMTL_FCWARM_MAX_INFLIGHT == 8) */
        os_unfair_lock_lock(&gFcWarmLock); NSUInteger inflightCount = gFcWarmInFlight.count;
        NSString *queuedPath = nil; NSData *queuedKey = nil;
        for (NSUInteger i = 0; i < satPaths.count; i++) {{
            XeMTLFcWarmTask *t = gFcWarmInFlight[satPaths[i]];
            if (t && t->state == NVMTL_FCWARM_QUEUED) {{ queuedPath = satPaths[i]; queuedKey = satKeys[i]; break; }}
        }}
        os_unfair_lock_unlock(&gFcWarmLock);
        assert(inflightCount <= NVMTL_FCWARM_MAX_INFLIGHT && inflightCount >= 3);
        assert(queuedPath != nil && queuedKey != nil);
        /* Foreground request for queuedPath MUST NOT block behind the 2 held speculative workers */
        uint64_t tStart = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
        NSData *fgRes = interactive_lookup(@(airSat), adSat, queuedKey, NULL);
        uint64_t elapsedMs = (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - tStart) / 1000000ull;
        assert(nvmtl_is_spirv(fgRes)); assert(elapsedMs < 50); assert(atomic_load(&gFgXlate) == 1);
        /* Release all blocked background workers and drain */
        atomic_store(&gHoldBg, 0);
        for (int i = 0; i < 16; i++) dispatch_semaphore_signal(gBgRelease);
        for (int w = 0; w < 200; w++) {{
            os_unfair_lock_lock(&gFcWarmLock); NSUInteger rem = gFcWarmInFlight.count;
            os_unfair_lock_unlock(&gFcWarmLock);
            if (rem == 0) break;
            usleep(5000);
        }}
        /* Background ran the remaining (inflightCount - 1) variants; claimed one was NOT re-translated */
        assert(atomic_load(&gBgXlate) == (int)(inflightCount - 1));
        /* 4. Active translation joins by memo key. Queued claims above stay immediate. */
        XeMTLAirDigest *adSlow = [XeMTLAirDigest new]; CC_SHA256_Init(&adSlow->_ctx);
        const char *airSlow = "air-issue21-slow-running";
        CC_SHA256_Update(&adSlow->_ctx, airSlow, (CC_LONG)strlen(airSlow)); NSData *kSlow = make_key(99);
        nvmtl_fcwarm_record(adSlow, kSlow); gBgEntered = dispatch_semaphore_create(0);
        gBgRelease = dispatch_semaphore_create(0); atomic_store(&gHoldBg, 1); atomic_store(&gJoin, 1);
        int bgBefore = gBgXlate, fgBefore = gFgXlate; nvmtl_fcwarm_kick(@(airSlow), adSlow, nil);
        assert(dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC)) == 0);
        NSString *path = nvmtl_spvcache_path_air(adSlow, kSlow, @"fc1"); os_unfair_lock_lock(&gFcWarmLock);
        dispatch_group_t worker = gFcWarmInFlight[path]->group; os_unfair_lock_unlock(&gFcWarmLock);
        NSData *fgSlow = interactive_lookup(@(airSlow), adSlow, kSlow, NULL);
        assert(!gJoin && gBgXlate == bgBefore + 1 && gFgXlate == fgBefore);
        assert(fgSlow == [nvmtl_memo() objectForKey:path] && nvmtl_is_spirv(fgSlow));
        assert(!dispatch_group_wait(worker, dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC)));
        /* A slow owner forces the 15 ms timeout. A throwing owner must instead
         * wake the waiter, which takes over the key without waiting for timeout. */
        for (int throwing = 0; throwing <= 1; ++throwing) {{
            throwWorker = throwing; XeMTLAirDigest *digest = [XeMTLAirDigest new]; CC_SHA256_Init(&digest->_ctx);
            CC_SHA256_Update(&digest->_ctx, &throwing, sizeof throwing);
            NSMutableDictionary *constants = [NSMutableDictionary dictionary];
            for (int i = 0; i < 65; ++i) constants[@(i).stringValue] = @[@(i)];
            NSData *key = throwing ? [NSJSONSerialization dataWithJSONObject:
                @{{@"stage":@"fragment", @"constants":constants}} options:0 error:NULL] : make_key(100);
            NSString *p = nvmtl_spvcache_path_air(digest, key, @"fc1"); nvmtl_fcwarm_record(digest, key);
            gBgEntered = dispatch_semaphore_create(0); gBgRelease = dispatch_semaphore_create(0);
            gJoin = throwing; observedFlight = nil; nvmtl_fcwarm_kick(@"ll", digest, nil);
            assert(!dispatch_semaphore_wait(gBgEntered, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC)));
            os_unfair_lock_lock(&gFcWarmLock); XeMTLFcWarmTask *task = gFcWarmInFlight[p];
            assert(task && task->state == NVMTL_FCWARM_RUNNING); os_unfair_lock_unlock(&gFcWarmLock);
            if (!throwing) {{
                dispatch_semaphore_t release = gBgRelease;
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 120*NSEC_PER_MSEC),
                    dispatch_get_global_queue(0, 0), ^{{ dispatch_semaphore_signal(release); }});
            }}
            int waits = timedWaits, expired = timeouts, fg = gFgXlate;
            uint64_t tSlow = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
            NSData *result = interactive_lookup(@"ll", digest, key, NULL);
            uint64_t slowMs = (clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) - tSlow) / 1000000ull;
            assert(slowMs < 80); assert(nvmtl_is_spirv(result) && gFgXlate == fg+1 && timedWaits == waits+1);
            assert(observedFlight && !gJoin && timeouts == expired + !throwing);
            if (!throwing) {{
                assert(slowMs >= NVMTL_FCWARM_JOIN_MS - 1);
                assert(dispatch_group_wait(task->group, DISPATCH_TIME_NOW) != 0);
            }}
            assert(!dispatch_group_wait(task->group, dispatch_time(DISPATCH_TIME_NOW, 400*NSEC_PER_MSEC)));
            assert(!dispatch_group_wait(observedFlight, DISPATCH_TIME_NOW)); os_unfair_lock_lock(&gFcWarmLock);
            assert(!gFcWarmInFlight[p] && task->state == NVMTL_FCWARM_DONE); os_unfair_lock_unlock(&gFcWarmLock);
            if (throwing) {{
                assert(!task->result && !nvmtl_spvcache_exists(p));
                assert(heapAllocs == 1 && heapFrees == 1 && !workerHeap);
            }}
            dispatch_semaphore_t slots = nvmtl_fcwarm_slots();
            assert(!dispatch_semaphore_wait(slots, DISPATCH_TIME_NOW));
            assert(!dispatch_semaphore_wait(slots, DISPATCH_TIME_NOW));
            assert(dispatch_semaphore_wait(slots, DISPATCH_TIME_NOW) != 0);
            dispatch_semaphore_signal(slots); dispatch_semaphore_signal(slots);
        }}
        throwWorker = NO; int waits = timedWaits; fgBefore = gFgXlate;
        recurse = YES; recursiveLookup();
        assert(recursiveCalls == 2 && timedWaits == waits && gFgXlate == fgBefore + 2); fgBefore = gFgXlate;
        /* A throwing owner must leave the same key available for a fresh compile. */
        BOOL reused = NO; gThrow = YES;
        @try {{
            nvmtl_fc_translate_once(@"retry", @"ll", @"fragment", NULL, NULL, NULL, 1, NULL, &reused); abort();
        }} @catch (NSException *e) {{ assert([e.name isEqualToString:@"translation"]); }}
        gThrow = NO;
        assert(nvmtl_is_spirv(nvmtl_fc_translate_once(@"retry", @"ll", @"fragment",
                                                      NULL, NULL, NULL, 1, NULL, &reused)));
        assert(!reused && gFgXlate == fgBefore + 1); slotDepth = 1; occupyNextSlot();
        slotDepth = 0; assert(groupsCreated == 16 && gFgXlate == fgBefore + 18);
        [[NSFileManager defaultManager] removeItemAtPath:gTestDir error:NULL];
        [[NSFileManager defaultManager] removeItemAtPath:gSharedRoDir error:NULL];
        puts("PASS: KMS Issue #21 XeMTL memo-before-kick + bounded enter-before-publish + saturated-worker foreground priority");
    }}
    return 0;
}}
"""
    return run_native("kms_21_fcwarm", src_21, "m", [
        *ARC, "-O2", *WARN, "-Wno-unused-function", "-fsanitize=address,undefined"])

def test_kms_xemtl_encoder_defaults() -> str:
    source = patch_source("08-xemtl-safety-video-qos.patch", "plugin/XeMTLDevice.m")
    register = source.split("static void xemtl_intelxe_enc_register(void)", 1)[1].split("\n}", 1)[0]
    ordered(register,
            'if (!me || !strcmp(me, "WindowServer") || !strcmp(me, "VTDecoderXPCService")) return;',
            'if (getenv("XEMTL_NO_VIDEOENC"))',
            'setenv("INTELXEVENC_CODECS", "hevc,h264", 0);',
            'int ok = reg_all();')
    assert register.count('"INTELXEVENC_CODECS"') == 1
    return "PASS: XeMTL defaults to HEVC and H.264, preserves overrides and skips WindowServer/VTDecoderXPCService"

def test_kms_xemtl_ws_name() -> str:
    """Compile the patched -name and its guard so each raw-name mode is explicit."""
    guard_source = patch_source("08-xemtl-safety-video-qos.patch", "plugin/XeMTLDevice.m")
    metadata_source = patch_source("55-xemtl-gpu-metadata.patch", "plugin/XeMTLDevice.m")
    guard = re.search(r"static bool xemtl_ws_neutral_name\(void\)\s*\{.*?\n\}", guard_source, re.S)
    raw = re.search(r"static bool xemtl_raw_device_name\(void\)\s*\{.*?\n\}", metadata_source, re.S)
    env_en = re.search(r"static bool xemtl_env_enabled\(const char \*name\)\s*\{.*?\n\}", metadata_source, re.S)
    helper = re.search(r"static NSString \*xemtl_clean_device_name\(NSString \*full\).*?\n\}", metadata_source, re.S)
    assert guard and raw and env_en and helper, "missing XeMTLDevice name helpers"
    assert 'getprogname()' in guard[0] and '"WindowServer"' in guard[0]
    assert 'getenv("XEMTL_WS_RAW_NAME")' in guard[0]
    neutral = re.search(r'if \(xemtl_ws_neutral_name\(\)\) return @"([^"]+)";', guard_source)
    assert neutral and "intel" not in neutral[1].lower(), "SkyLight checks the entire name"

    src = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
static int logs;
static void nvlog(const char *message) { assert(*message); logs++; }
static void nvmtl_vk_init(void) {}
static const char *nvmtl_vk_device_name(void) { return "Intel(R) Arc(tm) Graphics (NVMTL over full)"; }
""" + env_en[0] + raw[0] + helper[0] + guard[0] + r"""
@interface Device : NSObject
@end
@implementation Device
- (NSString *)name {
    if (xemtl_ws_neutral_name()) return @"Xe Graphics (XeMTL)";
    NSString *full = [NSString stringWithUTF8String:(nvmtl_vk_device_name() ?: "NVIDIA GPU")];
    if (xemtl_raw_device_name()) return full;
    return xemtl_clean_device_name(full);
}
@end
int main(void) {
    @autoreleasepool {
        Device *device = [Device new];
        NSString *clean = @"Intel Arc Graphics";
        NSString *original = @"Intel(R) Arc(tm) Graphics (NVMTL over full)";
        unsetenv("XEMTL_WS_RAW_NAME"); unsetenv("XEMTL_RAW_DEVICE_NAME");
        setprogname("QuickTime Player");
        assert([device.name isEqualToString:clean] && logs == 0);
        setenv("XEMTL_RAW_DEVICE_NAME", "1", 1);
        assert([device.name isEqualToString:original] && logs == 0);
        setenv("XEMTL_RAW_DEVICE_NAME", "yes", 1);
        assert([device.name isEqualToString:original] && logs == 0);
        unsetenv("XEMTL_RAW_DEVICE_NAME"); setprogname("WindowServer");
        assert([device.name isEqualToString:@"Xe Graphics (XeMTL)"] && logs == 1);
        setenv("XEMTL_WS_RAW_NAME", "1", 1);
        assert([device.name isEqualToString:original] && logs == 1);
        setenv("XEMTL_WS_RAW_NAME", "yes", 1);
        assert([device.name isEqualToString:original] && logs == 1);
        setenv("XEMTL_WS_RAW_NAME", "", 1);
        assert([device.name isEqualToString:@"Xe Graphics (XeMTL)"] && logs == 1);
        setenv("XEMTL_WS_RAW_NAME", "0", 1);
        assert([device.name isEqualToString:@"Xe Graphics (XeMTL)"] && logs == 1);
        unsetenv("XEMTL_WS_RAW_NAME"); setprogname("WindowServerHelper");
        assert([device.name isEqualToString:clean] && logs == 1);
    }
    puts("PASS: XeMTL raw and clean device names for WindowServer and ordinary processes"); return 0;
}
"""
    return run_native("kms_ws_name", src, "m", [*ARC, "-Werror"])

def test_kms_xemtl_alloc_cas_saturates() -> str:
    """Exercise the exact allocation-ledger CAS helper, including the error underflow path."""
    source = patch_source("55-xemtl-gpu-metadata.patch", "plugin/nvmtl_vk.c")
    add = re.search(r"^static void nvmtl_alloc_add\(uint64_t bytes\)[^\n]*$", source, re.M)
    sub = re.search(r"^static void nvmtl_alloc_sub\(uint64_t bytes\).*?^\}", source, re.S | re.M)
    assert add and sub and "atomic_compare_exchange_weak_explicit" in sub[0]
    src = headers("assert.h stdatomic.h stdint.h stdio.h") + r"""
static _Atomic uint64_t g_alloc_bytes;
""" + add[0] + sub[0] + r"""
int main(void) {
    nvmtl_alloc_add(4096); assert(atomic_load(&g_alloc_bytes) == 4096);
    nvmtl_alloc_sub(1024); assert(atomic_load(&g_alloc_bytes) == 3072);
    nvmtl_alloc_sub(4096); assert(atomic_load(&g_alloc_bytes) == 0);
    nvmtl_alloc_sub(UINT64_MAX); assert(atomic_load(&g_alloc_bytes) == 0);
    puts("PASS: currentAllocatedSize CAS release/error paths saturate at zero"); return 0;
}
"""
    return run_native("kms_alloc_cas", src, "c", ["-std=gnu11", "-Werror"])

SLICES = REPO / "subsystems/display-kms/patches/slices"

def patch_source(patch: str, path: str) -> str:
    return postimage((SLICES / patch).read_text(), path)

def test_sleep_gate() -> str:
    """Run the actual XNU gate with pthread equivalents for IOLock and its sleep event."""
    source = patch_source("04-s0ix-power.patch", "gpu/xegfx/shim/src/xnu/xg_kext.cpp")
    assert "gSleepGateClosed" not in source and "gSleepActiveExec" not in source
    state = source[source.index("static IOLock *gSleepGateLock"):source.index("static bool gPmJoined")]
    gate = source[source.index("static inline bool\nxg_sleep_gate_closed"):source.index("static void\nxg_pm_try_join")]
    # Only adapt C++ linkage and declaration syntax for the C harness.
    gate = gate.replace('extern "C" ', '').replace("nullptr", "NULL")
    src = headers("assert.h errno.h pthread.h sched.h stdatomic.h stdbool.h stdint.h stdio.h time.h "
                      "unistd.h") + r"""
typedef int32_t SInt32; typedef pthread_mutex_t IOLock; static IOLock mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t event = PTHREAD_COND_INITIALIZER; static uint64_t gPmBlockedIoctls;
static atomic_int locks, drains, parked, inside, admitted; static atomic_bool stop;
enum { THREAD_UNINT, THREAD_INTERRUPTIBLE, THREAD_AWAKENED, THREAD_TIMED_OUT, THREAD_INTERRUPTED };
enum { workers = 6, cycles = 200, NSEC_PER_SEC = 1000000000, NSEC_PER_MSEC = 1000000 };
static int interrupt_wait, expect_timeout;
""" + state.replace("constexpr", "const") + r"""
static void IOLockLock(IOLock *l) {
    assert(!pthread_mutex_lock(l)); locks++;
}
static void IOLockUnlock(IOLock *l) { assert(!pthread_mutex_unlock(l)); }
static void IOLockWakeup(IOLock *l, void *key, bool one) {
    assert(l == &mutex && key == (void *)&gSleepGateState && !one); assert(!pthread_cond_broadcast(&event));
}
static void clock_interval_to_deadline(unsigned n, uint64_t unit, uint64_t *out) {
    if (unit == NSEC_PER_SEC) assert(n == 120);
    *out = clock_gettime_nsec_np(CLOCK_REALTIME) + n * unit;
}
static int IOLockSleepDeadline(IOLock *l, void *key, uint64_t end, int mode) {
    assert(l == &mutex && key == (void *)&gSleepGateState);
    if (interrupt_wait) return THREAD_INTERRUPTED;
    if (mode == THREAD_UNINT) drains++;
    else parked++;
    struct timespec ts = {end / NSEC_PER_SEC, end % NSEC_PER_SEC};
    int rc = pthread_cond_timedwait(&event, l, &ts); assert(rc == 0 || rc == ETIMEDOUT);
    if (rc == ETIMEDOUT) assert(mode == THREAD_UNINT && expect_timeout);
    return rc == 0 ? THREAD_AWAKENED : THREAD_TIMED_OUT;
}
""" + gate + r"""
static int state(void) {
    int s = __atomic_load_n(&gSleepGateState, __ATOMIC_ACQUIRE);
    assert(s >= 0 && (s & kSleepGateCountMask) <= workers + 1); return s;
}
static void *ioctls(void *stress) {
    for (int i = 0; stress ? !stop : i < 10000; ++i) {
        assert(!xg_sleep_wait_gate(0)); assert(!xg_sleep_exec_enter(0)); inside++;
        assert((state() & kSleepGateCountMask) > 0);
        if (stress) { admitted++; sched_yield(); }
        inside--; xg_sleep_exec_exit(); state();
    }
    return NULL;
}
static void *closer(void *unused) {
    (void)unused; assert(!xg_sleep_gate_close(3000)); assert(state() == kSleepGateClosedBit && inside == 0);
    return NULL;
}
int main(void) {
    alarm(20); gSleepGateLock = &mutex; gPmEnabled = true;
    pthread_t t[workers], pm;
    for (int i = 0; i < workers; ++i) assert(!pthread_create(&t[i], NULL, ioctls, NULL));
    for (int i = 0; i < workers; ++i) assert(!pthread_join(t[i], NULL));
    assert(!locks && !state() && !inside); assert(!xg_sleep_exec_enter(0)); expect_timeout = 1;
    assert(xg_sleep_gate_close(1) == 1); expect_timeout = 0; interrupt_wait = 1;
    assert(xg_sleep_wait_gate(0) == EAGAIN && xg_sleep_exec_enter(0) == EAGAIN); interrupt_wait = 0;
    assert(state() == (kSleepGateClosedBit | 1)); xg_sleep_exec_exit(); xg_sleep_gate_open();
    for (int i = 0; i < workers; ++i) assert(!pthread_create(&t[i], NULL, ioctls, &mutex));
    for (int i = 0; i < cycles; ++i) {
        // Hold a counted ioctl until the closer has committed to sleeping.
        assert(!xg_sleep_exec_enter(0)); int before = drains, waits = parked;
        assert(!pthread_create(&pm, NULL, closer, NULL));
        while (drains == before || parked == waits) sched_yield();
        xg_sleep_exec_exit(); assert(!pthread_join(pm, NULL)); assert(state() == kSleepGateClosedBit && !inside);
        int old = admitted; xg_sleep_gate_open();
        while (admitted == old) sched_yield();
    }
    stop = true;
    for (int i = 0; i < workers; ++i) assert(!pthread_join(t[i], NULL));
    assert(!state() && !inside && gPmBlockedIoctls >= cycles);
    puts("PASS: sleep gate, 60000 lock-free ioctls, 200 forced drains, timeout and interrupt"); return 0;
}
"""
    return run_native("kms_sleep_gate", src, "c", ["-std=c11", "-pthread", "-O2", *WARN])

def test_runtime_qos() -> str:
    # Replay the QoS files through the current slice, including the queue priority gate.
    with tempfile.TemporaryDirectory() as tmp:
        patches = [next(SLICES.glob(f"{n:02d}-*.patch")) for n in (8, 38, 45, 48)]
        subprocess.run(["git", "apply", "--include=plugin/NVMTLQoS.*", *patches], cwd=tmp, check=True)
        files = {name: (Path(tmp) / "plugin" / name).read_text() for name in ("NVMTLQoS.h", "NVMTLQoS.m")}
    src = headers("assert.h stdio.h stdlib.h sys/resource.h pthread/qos.h time.h") + r"""
#include "NVMTLQoS.h"
static uint64_t now = 1; static int queries, bg; static qos_class_t test_qos = QOS_CLASS_DEFAULT;
static int fake_priority(int which, id_t who) {
    assert(which == PRIO_DARWIN_PROCESS && !who); ++queries; return bg ? PRIO_DARWIN_BG : 0;
}
static uint64_t uptime(clockid_t id) { assert(id == CLOCK_UPTIME_RAW); return now; }
#define getpriority fake_priority
#define clock_gettime_nsec_np uptime
#define qos_class_self() test_qos
#include <unistd.h>
static unsigned sleeps;
static int delay(useconds_t us) { ++sleeps; now += us * 1000ull; return 0; }
#define usleep delay
#import "NVMTLQoS.m"
int main(void) {
    assert(nvmtl_qos_classify_runtime("WindowServer", QOS_CLASS_BACKGROUND, 1) == NVMTL_QOS_WS);
    assert(nvmtl_qos_classify_runtime("WindowServer", QOS_CLASS_BACKGROUND, 0) == NVMTL_QOS_WS);
    assert(nvmtl_qos_classify_runtime("WindowServer", QOS_CLASS_DEFAULT, 1) == NVMTL_QOS_WS);
    assert(nvmtl_qos_classify_runtime("mediaanalysisd", QOS_CLASS_USER_INTERACTIVE, 0) == NVMTL_QOS_BACKGROUND);
    const char *apps[] = {"Safari", "Preview"};
    for (int i = 0; i < 2; ++i) {
        const char *app = apps[i];
        assert(nvmtl_qos_classify_runtime(app, QOS_CLASS_USER_INTERACTIVE, 0) == NVMTL_QOS_FOREGROUND);
        assert(nvmtl_qos_classify_runtime(app, QOS_CLASS_DEFAULT, 1) == NVMTL_QOS_BACKGROUND);
        assert(nvmtl_qos_classify_runtime(app, QOS_CLASS_BACKGROUND, 0) == NVMTL_QOS_BACKGROUND);
        assert(nvmtl_qos_classify_runtime(app, QOS_CLASS_DEFAULT, 0) == NVMTL_QOS_FOREGROUND);
    }
    setprogname("Safari"); nvmtl_qos_bucket *b = &g_background; nvmtl_qos_commit_gate();
    bg = 1; now += 249999999; nvmtl_qos_commit_gate();
    assert(queries == 1 && !b->last_ns); now++; nvmtl_qos_commit_gate();
    assert(queries == 2 && b->last_ns == now); bg = 0; now += 250000000;
    nvmtl_qos_commit_gate(); assert(queries == 3 && b->last_ns < now); test_qos = QOS_CLASS_BACKGROUND;
    nvmtl_qos_commit_gate(); assert(queries == 3 && b->last_ns == now); test_qos = QOS_CLASS_USER_INTERACTIVE;
    ++now; nvmtl_qos_commit_gate(); assert(queries == 3 && b->last_ns < now);
    assert(nvmtl_qos_classify("app", 0) == NVMTL_QOS_FOREGROUND);
    assert(nvmtl_qos_classify("WindowServer", 0) == NVMTL_QOS_WS);
    assert(nvmtl_qos_classify("photoanalysisd", 0) == NVMTL_QOS_BACKGROUND);
    test_qos = QOS_CLASS_UTILITY;
    for (int i = 0; i < 16; ++i) nvmtl_qos_commit_gate();
    assert(!sleeps);
    uint64_t start = now;
    nvmtl_qos_commit_gate();
    assert(sleeps == 1 && now - start >= 4166666 && now - start < 5000000);
    test_qos = QOS_CLASS_DEFAULT;
    nvmtl_qos_commit_gate();
    assert(sleeps == 1);
    puts("PASS: Darwin QoS classes, process cache, commit throttling and recovery"); return 0;
}
"""
    return run_native("kms_runtime_qos", src, "m", ["-fblocks", *WARN], files)

def test_surface_options() -> str:
    source = patch_source("06-xemtl-buffer-pool.patch", "plugin/NVMTLEventSync.m")
    start = source.index("static BOOL nvmtl_rohost_on")
    ro = source[start:source.index("\n}", start) + 2]
    surf = source[source.index("static int flushOn"):source.index("if (wantFlush || wantSync)")]
    for banned in ("access(", "/private/tmp/", "clock_gettime"):
        assert banned not in ro + surf
    src = headers("assert.h dispatch/dispatch.h stdbool.h stdio.h stdlib.h") + r"""
typedef bool BOOL;
""" + ro + """
static int options(void) {
    """ + surf + """
    return nvmtl_rohost_on() | (wantFlush << 1) | (wantSync << 2);
}
int main(void) {
    unsetenv("XEMTL_NO_ROHOST"); unsetenv("XEMTL_FLUSH_APP_SURFACE"); unsetenv("XEMTL_SYNC_APP_SURFACE");
    if (!OVERRIDE) assert(options() == 3);
    setenv("XEMTL_NO_ROHOST", "1", 1); setenv("XEMTL_FLUSH_APP_SURFACE", "0", 1);
    setenv("XEMTL_SYNC_APP_SURFACE", "1", 1); assert(options() == (OVERRIDE ? 4 : 3));
    puts("PASS: RO host and app surface options are cached without polling"); return 0;
}
"""
    flags = ["-fblocks", *WARN]
    run_native("kms_surface_options", src, "c", flags + ["-DOVERRIDE=1"])
    return run_native("kms_surface_options", src, "c", flags + ["-DOVERRIDE=0"])

def test_failed_mark_protocol() -> str:
    vk = patch_source("13-xemtl-surface-lifetime.patch", "plugin/nvmtl_vk.c")
    start = vk.index("void nvmtl_vk_surface_mark_failed(")
    function = vk[start:vk.index("\n}", start) + 2]
    src = headers("assert.h stdint.h stdio.h") + r"""
typedef int kern_return_t; enum { KERN_SUCCESS, kIOReturnUnsupported, kIOReturnBadArgument, g_mark_conn = 7 };
static int calls, mode;
static int nvmtl_mark_conn(void) { return 1; }
#define nvlog(...) ((void)0)
static int IOConnectCallScalarMethod(int conn, int sel, const uint64_t *in, int n,
                                     uint64_t *out, uint32_t *count) {
    assert(conn == 7 && sel == 13 && n == 4 && *count == 2 && !in[2]);
    if (++calls == 1) {
        assert(!in[0] && in[1] == 3 && !in[3]);
        if (mode == 1) return 0;  // legacy successful no-op
        if (mode == 2) return 99; // ambiguous error
        out[1] = 1; return 0;
    }
    assert(calls == 2 && in[0] == 17 && in[1] == (mode == 1 ? 0u : 3u) && in[3] == 42);
    out[1] = mode == 3 ? 43 : 42; // rejected echo must not retry as success
    return 0;
}
""" + function + r"""
int main(void) {
    nvmtl_vk_surface_mark_failed(0, 42); nvmtl_vk_surface_mark_failed(17, 0); assert(!calls);
    for (mode = 0; mode < 4; ++mode) {
        calls = 0; nvmtl_vk_surface_mark_failed(17, 42); assert(calls == (mode == 2 ? 1 : 2));
    }
    puts("PASS: selector 13 numbered failure, legacy release, ambiguous probe and rejected ACK");
}
"""
    return run_native("kms_failed_mark", src, "c", WARN)

SNOW_PATCH = "17-xemtl-snow-empty-asm.patch"

def test_snow_cache_key() -> str:
    air = patch_source(SNOW_PATCH, "plugin/NVMTLLibraryLoad.m")
    normalize = air[air.index("static const void *NVMTL_CALLS_KEY"):air.index("static NSString *nvmtl_air_text_made")]
    assert "nvmtl_normalize_air_calls(nvmtl_normalize_air_samplers(s))" in air
    assert air.count("nvmtl_call_cache_stage(stage, ad->_callsNormalized)") == 2
    assert "nvmtl_spvcache_path(air, keyStage)" in air
    src = r"""
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <assert.h>
""" + normalize + r"""
static NSString *key(NSString *s) {
    return nvmtl_call_cache_stage(@"fc1", objc_getAssociatedObject(s, NVMTL_CALLS_KEY) != nil);
}
int main(void) { @autoreleasepool {
    NSString *call = @"  %65 = tail call i1 @air.is_function_constant_defined(ptr addrspace(2) %p) #21\n";
    NSString *ws = [@"define void @fixed_frag_lph_cph() {\n" stringByAppendingString:call];
    assert(nvmtl_normalize_air_calls(ws) == ws && [key(ws) isEqual:@"fc1"]);
    NSString *prefix = [@"%struct.ANGLE_X = type {}\ndefine void @main0() {\n" stringByAppendingString:call];
    NSString *suffix = @"\n}\nattributes #5 = { convergent nounwind }\n!air.fragment = !{}\n";
    NSString *marker = @"  tail call void asm sideeffect \"\", \"\"() #5, !srcloc !37";
    NSString *source = [[prefix stringByAppendingString:marker] stringByAppendingString:suffix];
    NSString *clean = nvmtl_normalize_air_calls(source);
    assert([clean isEqual:[prefix stringByAppendingString:suffix]] && [key(clean) isEqual:@"fc1-call1"]);
    assert(nvmtl_normalize_air_calls(clean) == clean);
    for (NSString *other in @[@"call", @"notail call", @"musttail call"]) {
        NSString *s = [source stringByReplacingOccurrencesOfString:@"tail call void" withString:[other stringByAppendingString:@" void"]];
        assert(nvmtl_normalize_air_calls(s) == s && [key(s) isEqual:@"fc1"]);
    }
    puts("PASS: fixed_frag_lph_cph keeps its key, only the empty ANGLE marker changes it");
} }
"""
    return run_native("kms_snow_cache", src, "m", [*ARC, "-Werror"])

def test_fetch_layout_oom() -> str:
    vk = patch_source(SNOW_PATCH, "plugin/nvmtl_vk.c")
    assert re.search(r"if \(fl\) \{[^}]*goto pipeline_failed;", vk)
    create = vk[vk.index("VkDescriptorSetLayout fetch, empty;"):vk.index("static void nvmtl_fetch_barrier")]
    src = r"""
#include <assert.h>
#include <stdio.h>
typedef int VkDescriptorSetLayout; enum { VK_SUCCESS, g_dev }; static int fli, eli;
static int g_emptyLayout, g_fetchLayout, fail, calls, live;
static int pvkCreateDescriptorSetLayout(int d, const int *info, void *a, int *out) {
    assert(!g_emptyLayout && !g_fetchLayout); *out = -1;
    if (++calls == fail) return -1;
    *out = calls; live++; return VK_SUCCESS;
}
static void pvkDestroyDescriptorSetLayout(int d, int layout, void *a) { assert(layout == 1 && live == 1); live--; }
static int create(void) {
""" + create + r"""
int main(void) {
    for (fail = 1; fail <= 2; fail++) {
        calls = 0; assert(create() == -1 && !live && !g_fetchLayout && !g_emptyLayout);
    }
    calls = 0; assert(create() == 0 && live == 2 && g_fetchLayout == 1 && g_emptyLayout == 2);
    puts("PASS: fetch layout failures leave no published or leaked handles");
}
"""
    return run_native("kms_fetch_oom", src, "c", ["-Wall", "-Werror"])

def test_heap_oom() -> str:
    vk = patch_source(SNOW_PATCH, "plugin/nvmtl_vk.c")
    start = vk.index("if (hr == VK_SUCCESS || hnb == 1")
    stop = vk[start:vk.index("break;", start) + len("break;")]
    start = vk.index("static int nvmtl_spirv_missing_heap(")
    check = vk[start:vk.index("\n}", start) + 2]
    for shader in ("vs", "fs", "cs"):
        assert f"nvmtl_spirv_missing_heap({shader}," in vk
    src = headers("assert.h stdint.h stdio.h") + r"""
enum { VK_SUCCESS, VK_ERROR_OUT_OF_POOL_MEMORY, VK_ERROR_FRAGMENTED_POOL,
       VK_ERROR_OUT_OF_HOST_MEMORY, VK_ERROR_OUT_OF_DEVICE_MEMORY, VK_ERROR_FEATURE_NOT_PRESENT };
static int fallback(int hr, int hnb) {
    do {
""" + stop + r"""
        return 1;
    } while (0); return 0;
}
static int g_heapSet, g_heap_sampler_binding;
""" + check + r"""
#define DEC(id, kind, value) (4u << 16) | 71, id, kind, value
#define MISSING(...) nvmtl_spirv_missing_heap((uint32_t[]){0x07230203,0,0,16,0,__VA_ARGS__}, \
    5 + sizeof((uint32_t[]){__VA_ARGS__}) / sizeof(uint32_t))
int main(void) {
    for (int r = VK_SUCCESS; r <= VK_ERROR_OUT_OF_DEVICE_MEMORY; r++) assert(!fallback(r, 2));
    assert(fallback(VK_ERROR_FEATURE_NOT_PRESENT, 2) && !fallback(VK_ERROR_FEATURE_NOT_PRESENT, 1));
    assert(MISSING(DEC(5,34,2), DEC(5,33,0))); g_heapSet = 1;
    assert(!MISSING(DEC(5,34,2), DEC(6,33,1), DEC(6,34,0), DEC(5,33,0)));
    assert(MISSING(DEC(5,34,2), DEC(5,33,1))); assert(MISSING(DEC(5,33,1), DEC(5,34,2)));
    g_heap_sampler_binding = 1; assert(!MISSING(DEC(5,34,2), DEC(5,33,1)));
    puts("PASS: heap OOM prevents fallback, set and binding must match the same SPIR-V ID");
}
"""
    return run_native("kms_heap_oom", src, "c", ["-Wall", "-Werror"])

def test_selfsnap_reuse() -> str:
    """Compile slice 18's eligibility checks. Only a fresh, isolated target may skip a copy."""
    patch = "18-xemtl-selfsnap-opt.patch"
    files = re.findall(r"^\+\+\+ b/(.+)$", (SLICES / patch).read_text(), re.M)
    assert files == ["plugin/" + name for name in (
        "NVMTLEmbedded.m", "NVMTLEventSync.m", "NVMTLObjects.h", "NVMTLObjects.m",
        "nvmtl_vk.c", "nvmtl_vk.h")]
    obj = patch_source(patch, "plugin/NVMTLObjects.m")
    tracked = obj[obj.index("static BOOL nvmtl_snap_tracked"):obj.index("static BOOL nvmtl_snap_current")]
    start = obj.index("const BOOL tracked = nvmtl_snap_tracked(root);")
    decision = obj[start:obj.index("const BOOL restart = _begun;", start)]
    # Access the Objective-C property through the fixture's plain C struct.
    decision = decision.replace("root.storageMode", "root->storageMode")
    assert "beforeStages:(MTLRenderStages)st { [self nvmtlBarrierRefreshSnap:NO]; }" in obj
    assert "nvmtlBarrierRefreshSnap:!(scope & ~textures)" in obj
    assert "nvmtlBarrierRefreshSnap:n == 1" in obj
    assert obj.index("if (restart && ![self nvmtlResumePass]) return NO;") < obj.index("_snap->_snapValid = epoch + 1;")
    src = headers("assert.h stdatomic.h stdint.h stdio.h") + r"""
typedef int BOOL;
enum { NO, YES, PARTIAL, NVMTL_NCOL = 8, MTLStorageModePrivate = 2, MTLTextureUsageShaderWrite = 2 };
#define NVMTL_SNAP_COUNT(k) ((void)0)
typedef struct {
    int _surf, _backBuf, _subHeap, _heap, _shareable, _stex, _usage, storageMode; _Atomic int _bindlessBound;
    struct { int host_dirty, up_token; } _i;
} XeMTLTexture; static XeMTLTexture tex, *root = &tex;
static struct { struct { unsigned count; } _parts; } cb, *_cb = &cb;
static struct { void *_snapOwner; unsigned _snapPart; uint64_t _snapValid; } snap, *_snap = &snap;
static struct { int ds, col[NVMTL_NCOL]; } _pass; static unsigned _snapPend, _snapFresh, _snapDraws, _scUInit;
""" + tracked + r"""
static int refresh_kind(BOOL refresh, BOOL allowSkip, uint64_t epoch) {
""" + decision + r"""
    return partial ? PARTIAL : NO;
}
int main(void) {
    tex.storageMode = MTLStorageModePrivate; snap._snapOwner = _cb; snap._snapValid = 5;
    _snapFresh = 1; assert(refresh_kind(1, 1, 4) == YES);
    assert(refresh_kind(0, 1, 4) == NO && refresh_kind(1, 0, 4) == NO); assert(refresh_kind(1, 1, 5) == NO);
#define BLOCK(field) do { field = 1; assert(refresh_kind(1, 1, 4 + _snapDraws) == NO); field = 0; } while (0)
    for (int drawn = 0; drawn <= 1; ++drawn) {
        _snapDraws = _scUInit = drawn; assert(refresh_kind(1, 1, 4 + drawn) == (drawn ? PARTIAL : YES));
        BLOCK(_pass.ds); BLOCK(_pass.col[1]); BLOCK(_snapPend); BLOCK(snap._snapPart);
        BLOCK(tex._surf); BLOCK(tex._heap); BLOCK(tex._bindlessBound);
        BLOCK(tex._i.host_dirty); BLOCK(tex._i.up_token); tex._usage = MTLTextureUsageShaderWrite;
        assert(refresh_kind(1, 1, 4 + drawn) == NO); tex._usage = 0;
    }
    _scUInit = 0; assert(refresh_kind(1, 1, 5) == NO); _snapDraws = _snapFresh = 0;
    assert(refresh_kind(1, 1, 4) == NO);
    puts("PASS: selfsnap redundant barrier, scissor refresh and full-copy guards");
}
"""
    return run_native("kms_selfsnap_reuse", src, "c", ["-std=c11", "-Wall", "-Werror"])

def test_stencil_emu_detect() -> str:
    """Run slice 19's detector on SPIR-V declarations, without Vulkan or a translator."""
    patch = "19-xemtl-stencil-emu-detect.patch"
    vk = patch_source(patch, "plugin/nvmtl_vk.c")
    detector = vk[vk.index("#define NVMTL_STENCIL_EMU_OFFSET"):]
    src = headers("assert.h stddef.h stdint.h stdio.h") + r"""
""" + detector + r"""
#define HEADER 0x07230203u, 0x00010400u, 0, 256, 0
#define OP(words, opcode) (((words) << 16) | (opcode))
#define DETECT(module) nvmtl_spirv_stencil_emu(module, sizeof(module))
enum { TypeInt = 21, TypeStruct = 30, TypePointer = 32, Variable = 59,
       Decorate = 71, MemberDecorate = 72, DecorationGroup = 73, GroupDecorate = 74, GroupMemberDecorate = 75,
       PushConstant = 9, StorageBuffer = 12, Block = 2, Offset = 35 };
static uint32_t direct_export(uint32_t storage) {
    // Relevant declarations from the translated stencil export shader (%17 -> %14 -> %13).
    const uint32_t direct[] = {
        HEADER, OP(3, Decorate), 13, Block, OP(5, MemberDecorate), 13, 0, Offset, 160,
        OP(4, TypeInt), 1, 32, 0, OP(3, TypeStruct), 13, 1,
        OP(4, TypePointer), 14, storage, 13, OP(4, Variable), 14, 17, storage,
    }; assert(nvmtl_spirv_stencil_emu(direct, sizeof(direct) - sizeof(uint32_t)) == 0); return DETECT(direct);
}
int main(void) {
    // Graphite SVG: member 12 at byte 160 in a StorageBuffer, plus an unrelated push constant.
    const uint32_t graphite[] = {
        HEADER, OP(3, Decorate), 31, Block, OP(5, MemberDecorate), 31, 12, Offset, 160,
        OP(3, Decorate), 30, Block, OP(5, MemberDecorate), 30, 0, Offset, 0, OP(4, TypeInt), 1, 32, 0,
        OP(15, TypeStruct), 31, 1,1,1,1,1,1,1,1,1,1,1,1,1,
        OP(4, TypePointer), 191, StorageBuffer, 31, OP(4, Variable), 191, 192, StorageBuffer,
        OP(3, TypeStruct), 30, 1,
        OP(4, TypePointer), 32, PushConstant, 30, OP(4, Variable), 32, 33, PushConstant,
    }; assert(DETECT(graphite) == 0); assert(direct_export(PushConstant) == 1);
    assert(direct_export(StorageBuffer) == 0);
    // The matching block follows another ID and another (ID, member) pair.
    // An unused push constant can appear before or after the real one.
    const uint32_t grouped[] = {
        HEADER, OP(2, DecorationGroup), 28, OP(3, Decorate), 28, Block, OP(4, GroupDecorate), 28, 30, 13,
        OP(2, DecorationGroup), 29, OP(4, Decorate), 29, Offset, 160,
        OP(6, GroupMemberDecorate), 29, 20, 0, 13, 0, OP(5, MemberDecorate), 30, 0, Offset, 0,
        OP(4, TypeInt), 1, 32, 0, OP(3, TypeStruct), 13, 1, OP(3, TypeStruct), 20, 1, OP(3, TypeStruct), 30, 1,
        OP(4, TypePointer), 14, PushConstant, 13, OP(4, TypePointer), 31, PushConstant, 30,
        OP(4, Variable), 31, 33, PushConstant, OP(4, Variable), 14, 17, PushConstant,
        OP(4, Variable), 31, 32, PushConstant,
    }; assert(DETECT(grouped) == 1);
    puts("PASS: Graphite StorageBuffer, stencil export, multiple push constants and decoration groups");
}
"""
    return run_native("kms_stencil_emu", src, "c", ["-std=c11", "-Wall", "-Werror"])

def test_readonly_views() -> str:
    patch = "06-xemtl-buffer-pool.patch"
    vk = patch_source(patch, "plugin/nvmtl_vk.c")
    obj = patch_source(patch, "plugin/NVMTLObjects.m")
    start = vk.index("int nvmtl_range_is_readonly")
    readonly = vk[start:vk.index("\n}", start) + 2]
    start = obj.index("static XeMTLBuffer *nvmtl_mip_snapshot")
    snapshot = obj[start:obj.index("\n}", start) + 2]
    policy = obj[obj.index("const BOOL roMipView", start):obj.index("if (!roMipView", start)]
    setup = obj[obj.index("XeMTLBuffer *srcBuf", start):obj.index("XeMTLTexture *t =", start)]
    binding = obj[obj.index("t->_backBuf", start):obj.index("t->_bparkable", start)]
    # Supply CPU storage only. Run the real snapshot and binding around the Vulkan alias call.
    src = r"""
#import <Metal/Metal.h>
""" + headers("mach/mach_vm.h sys/mman.h unistd.h assert.h") + r"""
""" + readonly + r"""
@interface XeMTLBuffer : NSObject {
@public
    struct { size_t size; void *map; } _b;
    MTLStorageMode _storage;
}
@end
@implementation XeMTLBuffer
- (void *)contents { return _b.map; }
- (XeMTLBuffer *)device { return self; }
- (XeMTLBuffer *)newBufferWithLength:(NSUInteger)n options:(MTLResourceOptions)opts {
    XeMTLBuffer *buf = [XeMTLBuffer new]; buf->_b.size = n; buf->_b.map = calloc(1, n);
    assert(buf->_b.map); return buf;
}
- (void)dealloc { free(_b.map); }
@end
""" + snapshot + r"""
static id check(size_t w, size_t h, NSUInteger bpr, MTLTextureUsage usage, NSUInteger expected) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:
        MTLPixelFormatRGBA8Unorm width:w height:h mipmapped:NO];
    d.usage = usage; uint32_t bpp = 4; NSUInteger offset = 32, pitch = bpr;
    XeMTLBuffer *self = [[XeMTLBuffer new] newBufferWithLength:offset + h * bpr options:0];
    __auto_type _b = self->_b; ((uint8_t *)_b.map)[offset + (h-1)*pitch] = 73;
    struct {
        XeMTLBuffer *_backBuf, *_mipSource; NSUInteger _backOff, _backBPR, _mipOffset, _mipPitch, _mipRow;
    } view = {}, *t = &view;
""" + policy + setup + binding + r"""
    assert(paddedStandin == (expected != 0));
    if (expected) {
        assert(t->_mipSource == self && t->_mipOffset == offset);
        assert(t->_mipPitch == pitch && t->_mipRow == w * bpp);
        assert(t->_backBuf != self && !t->_backOff && t->_backBPR == expected);
        assert(((uint8_t *)t->_backBuf->_b.map)[(h-1)*expected] == 73);
    } else { assert(!t->_mipSource && t->_backBuf == self && t->_backBPR == pitch); }
    return self;
}
int main(void) {
    size_t n = getpagesize(); char *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(p != MAP_FAILED); *p = 1; assert(nvmtl_range_is_readonly(p, n) == 0);
    assert(mprotect(p, n, PROT_READ) == 0); assert(nvmtl_range_is_readonly(p, n) == 1); munmap(p, n);
    FILE *file = tmpfile(); assert(file && ftruncate(fileno(file), n) == 0);
    char *writer = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_SHARED, fileno(file), 0);
    const volatile char *reader = mmap(NULL, n, PROT_READ, MAP_SHARED, fileno(file), 0);
    assert(writer != MAP_FAILED && reader != MAP_FAILED); *writer = 1;
    assert(*reader == 1 && nvmtl_range_is_readonly((const void *)reader, n) == 0); *writer = 2;
    assert(*reader == 2); munmap((void *)reader, n); munmap(writer, n);
    fclose(file);
    @autoreleasepool {
        assert(check(60, 60, 240, MTLTextureUsageShaderRead, 256));
        assert(check(3641, 2048, 14576, MTLTextureUsageShaderRead, 14592));
        assert(check(64, 64, 256, MTLTextureUsageShaderRead, 0));
        assert(check(60, 60, 240, MTLTextureUsageShaderWrite, 0));
        assert(check(60, 60, 240, MTLTextureUsageRenderTarget, 0));
    }
    puts("PASS: private vs shared RO mappings and single-level texture source binding");
}
"""
    return run_native("kms_readonly_views", src, "m",
                      [*ARC, "-framework", "Metal", "-Werror"])

CASES = [fn for name, fn in globals().items() if name.startswith("test_")]

def load_tests(loader, tests, pattern):
    tests.addTests(unittest.FunctionTestCase(case) for case in CASES)
    return tests

if __name__ == "__main__":
    for case in CASES:
        print(case())
